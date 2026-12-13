from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _settings() -> Settings:
    return Settings(
        ai_environment="local_dev",
        ai_database_url=None,
        ai_internal_service_secret="test-ai-internal-secret",
        ai_ocr_backend="external",
        ai_ocr_external_endpoint="https://openrouter.ai/api/v1/chat/completions",
        ai_ocr_external_api_key="test-provider-key",
        ai_ocr_external_model="mistralai/mistral-small-3.2-24b-instruct",
        ai_ocr_external_provider="openrouter",
        ai_external_provider_approved=True,
        ai_openrouter_billing_safety_confirmed=True,
        ai_openrouter_local_rate_limits_enforced=True,
        ai_openrouter_provider_rpm_limit=1,
        ai_openrouter_provider_tpm_limit=25_000,
    )


def test_idp_ocr_route_requires_service_auth_and_returns_bounded_backend_result():
    settings = _settings()
    captured = {}

    class Backend:
        def read_tesseract(self, image, language, psm, *, output_format, timeout):
            captured.update(
                image_bytes=image.read_bytes(),
                language=language,
                psm=psm,
                output_format=output_format,
                timeout=timeout,
            )
            return b"<html>hocr</html>"

    app = create_app(settings)
    app.state.settings = settings
    app.state.runtime = SimpleNamespace(
        settings=settings, external_ocr_backend=lambda: Backend()
    )
    client = TestClient(app)

    denied = client.post(
        "/internal/v1/idp-ocr/page?language=vie&psm=6&output_format=hocr",
        content=b"png-bytes",
        headers={"Content-Type": "image/png"},
    )
    assert denied.status_code == 401

    response = client.post(
        "/internal/v1/idp-ocr/page?language=vie%2Beng&psm=6&output_format=hocr",
        content=b"png-bytes",
        headers={
            "Content-Type": "image/png",
            "X-Service-Key": "test-ai-internal-secret",
        },
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.content == b"<html>hocr</html>"
    assert captured == {
        "image_bytes": b"png-bytes",
        "language": "vie+eng",
        "psm": 6,
        "output_format": "hocr",
        "timeout": 60.0,
    }


def test_idp_ocr_route_rejects_unsupported_media_type():
    settings = _settings()
    app = create_app(settings)
    app.state.settings = settings
    app.state.runtime = SimpleNamespace(settings=settings)
    response = TestClient(app).post(
        "/internal/v1/idp-ocr/page?language=vie",
        content=b"not-image",
        headers={"Content-Type": "text/plain", "X-Service-Key": "test-ai-internal-secret"},
    )
    assert response.status_code == 422


def test_runtime_builds_mistral_ocr_with_shared_budget_and_pinned_provider():
    from app.runtime.rag_runtime import RagRuntime

    runtime = RagRuntime(_settings(), external_budget=object())
    backend = runtime.external_ocr_backend()
    from idp.backends.openrouter_mistral_ocr import OpenRouterMistralOCRBackend

    try:
        assert isinstance(backend, OpenRouterMistralOCRBackend)
        assert backend.model == "mistralai/mistral-small-3.2-24b-instruct"
        assert backend.openrouter_provider == "DeepInfra"
        assert backend.budget is runtime.external_budget
    finally:
        backend.close()


def test_ocr_only_mode_creates_the_shared_budget_ledger(tmp_path):
    from app.runtime.openrouter_budget import OpenRouterBudget, create_openrouter_budget

    settings = _settings().model_copy(
        update={
            "ai_budget_ledger_backend": "sqlite",
            "lumi_environment": "local_dev",
            "ai_index_root": tmp_path,
            "ai_openrouter_budget_path": tmp_path / "ocr-budget.sqlite3",
        }
    )
    budget = create_openrouter_budget(settings)

    assert isinstance(budget, OpenRouterBudget)
    assert budget.snapshot()["budget_usd"] == "2.500000000000"
