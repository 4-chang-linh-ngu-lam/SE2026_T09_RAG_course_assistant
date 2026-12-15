"""Teacher visual-block builder API: catalog + deterministic build (Dual-Target Visual Blocks v1)."""

import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from rag.visual import CHEM_DICTIONARY, validate_visual_block

from app.config import Settings
from app.integrations.core_client import ClassAction, CoreClient
from app.main import create_app

JWT_SECRET = "visual-builder-test-jwt-secret-0001"
BLOCK_KEYS = {
    "id",
    "kind",
    "schema_version",
    "origin",
    "placement",
    "spec",
    "computed",
    "engine",
    "spec_hash",
    "caption",
    "alt",
}
requires_sympy = pytest.mark.skipif(
    importlib.util.find_spec("sympy") is None, reason="math visual engine needs sympy"
)


def _token(user_id, roles):
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": str(user_id),
            "roles": list(roles),
            "session_version": 1,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
        },
        JWT_SECRET,
        algorithm="HS256",
    )


@pytest.fixture
def api():
    school_id, class_id = uuid4(), uuid4()
    teacher_id, student_id = uuid4(), uuid4()
    state = {"role": "LECTURER", "teaches_class": True}

    def upstream(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/internal/v1/auth/introspect":
            uid = teacher_id if state["role"] == "LECTURER" else student_id
            return httpx.Response(
                200,
                json={
                    "active": True,
                    "user": {
                        "id": str(uid),
                        "school_id": str(school_id),
                        "roles": [state["role"]],
                        "status": "ACTIVE",
                    },
                },
            )
        if path == f"/internal/v1/classes/{class_id}/access":
            uid = request.url.params["user_id"]
            action = request.url.params["action"]
            allowed = (
                state["teaches_class"]
                and uid == str(teacher_id)
                and action == ClassAction.PARTICIPATE_CURRENT_CLASS.value
            )
            return httpx.Response(
                200,
                json={
                    "allowed": allowed,
                    "class_id": str(class_id),
                    "user_id": uid,
                    "action": action,
                    "school_id": str(school_id),
                    "class_status": "ACTIVE",
                    "teaching_role": "PRIMARY" if allowed else None,
                },
            )
        return httpx.Response(404)

    settings = Settings(
        core_service_key="core-key",
        core_api_url="http://core.test",
        document_mode="http",
        document_api_url="http://document.test",
        document_service_key="doc-key",
        learning_mode="http",
        learning_api_url="http://learning.test",
        learning_service_key="learn-key",
        learning_quiz_export_path="/internal/test/export",
        ai_inline_quiz_execution=True,
    )
    app = create_app(settings)
    http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    with TestClient(app) as client:
        # The lifespan replaces the Core client; restore the mocked upstream.
        app.state.core = CoreClient(http, settings)
        base = f"/api/v1/classes/{class_id}/quiz/visual-blocks"
        yield SimpleNamespace(
            client=client,
            state=state,
            catalog_url=f"{base}/catalog",
            build_url=f"{base}/build",
            variants_url=f"{base}/variants",
            teacher={"Authorization": f"Bearer {_token(teacher_id, ('LECTURER',))}"},
            student={"Authorization": f"Bearer {_token(student_id, ('STUDENT',))}"},
        )
        client.portal.call(http.aclose)


def _build(api, body, *, headers=None):
    return api.client.post(api.build_url, json=body, headers=headers or api.teacher)


def _math(kind, cls, expr, **extra):
    return {"kind": kind, "spec": {"function": {"class": cls, "expr": expr}}, **extra}


def _assert_422(resp, *, contains):
    assert resp.status_code == 422, resp.text
    error = resp.json()["error"]
    assert error["code"] == "INVALID_VISUAL_SPEC"
    assert contains in error["message"]
    # Engine codes, class names and stack traces never reach the teacher.
    for leaked in ("Traceback", "VisualContractError", "math_expr_", "chem_valence_exceeded"):
        assert leaked not in error["message"]


def test_students_are_forbidden_from_catalog_and_build(api):
    api.state["role"] = "STUDENT"
    assert api.client.get(api.catalog_url, headers=api.student).status_code == 403
    body = _math("variation_table", "poly3", "x^3 - 3*x + 2")
    assert _build(api, body, headers=api.student).status_code == 403


def test_teacher_not_teaching_the_class_is_forbidden(api):
    api.state["teaches_class"] = False
    assert api.client.get(api.catalog_url, headers=api.teacher).status_code == 403
    body = _math("variation_table", "poly3", "x^3 - 3*x + 2")
    assert _build(api, body).status_code == 403


def test_requests_without_credentials_are_rejected(api):
    assert api.client.get(api.catalog_url).status_code in (401, 403)
    assert api.client.post(api.build_url, json={}).status_code in (401, 403)


def test_catalog_lists_math_classes_and_chem_dictionary(api):
    resp = api.client.get(api.catalog_url, headers=api.teacher)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert set(data) == {"math_classes", "chem_compounds"}
    assert data["math_classes"] == [
        {"id": "poly3", "label": "Hàm bậc 3", "example": "x^3 - 3*x + 2"},
        {"id": "poly4_even", "label": "Hàm bậc 4 trùng phương", "example": "x^4 - 2*x^2 + 1"},
        {"id": "rat_11", "label": "Hàm phân thức bậc 1/1", "example": "(2*x + 1)/(x - 1)"},
        {"id": "rat_21", "label": "Hàm phân thức bậc 2/1", "example": "(x^2 + 1)/(x - 1)"},
    ]
    compounds = data["chem_compounds"]
    assert len(compounds) >= 34
    assert len(compounds) == len(CHEM_DICTIONARY)
    for compound in compounds:
        assert set(compound) == {"dict_id", "name", "formula", "smiles"}
        assert all(isinstance(value, str) and value for value in compound.values())
        entry = CHEM_DICTIONARY[compound["dict_id"]]
        assert (compound["name"], compound["formula"], compound["smiles"]) == (
            entry["name"],
            entry["formula"],
            entry["smiles"],
        )
    names = [compound["name"].lower() for compound in compounds]
    assert names == sorted(names)


@requires_sympy
def test_build_variation_table_for_rational_function(api):
    resp = _build(
        api,
        _math("variation_table", "rat_21", "(x^2+1)/(x-1)", caption="Bảng biến thiên của hàm số"),
    )
    assert resp.status_code == 200, resp.text
    block = resp.json()
    assert set(block) == BLOCK_KEYS
    assert block["kind"] == "variation_table"
    assert block["schema_version"] == 1
    assert block["origin"] == "teacher"
    assert block["placement"] == "stem"
    assert block["caption"] == "Bảng biến thiên của hàm số"
    assert block["id"].startswith("blk_var_")
    assert block["spec"]["function"] == {"class": "rat_21", "expr": "(x^2+1)/(x-1)"}
    assert "d" in block["computed"]["d_marks"]  # vertical asymptote at x = 1
    assert validate_visual_block(block, require_spec=True)["spec_hash"] == block["spec_hash"]


@requires_sympy
def test_build_function_plot_supports_solution_placement_and_custom_id(api):
    resp = _build(
        api,
        _math(
            "function_plot",
            "rat_11",
            "(2*x + 1)/(x - 1)",
            placement="solution",
            block_id="plot_sol.1",
            alt="Đồ thị hàm phân thức",
        ),
    )
    assert resp.status_code == 200, resp.text
    block = resp.json()
    assert block["kind"] == "function_plot"
    assert block["placement"] == "solution"
    assert block["id"] == "plot_sol.1"
    assert block["alt"] == "Đồ thị hàm phân thức"
    asymptotes = block["computed"]["asymptotes"]
    assert {"type": "v", "x": 1.0} in asymptotes
    assert {"type": "h", "y": 2.0} in asymptotes
    validate_visual_block(block, require_spec=True)


@requires_sympy
def test_blank_or_missing_block_id_is_generated_per_request(api):
    body = _math("function_plot", "poly3", "x^3 - 3*x + 2")
    first = _build(api, body).json()
    second = _build(api, {**body, "block_id": "  "}).json()
    assert first["id"].startswith("blk_fun_")
    assert second["id"].startswith("blk_fun_")
    assert first["id"] != second["id"]


@pytest.mark.parametrize(
    ("spec", "formula"),
    [
        ({"dict_id": "chem:lactic_acid"}, "C3H6O3"),
        ({"smiles": "Clc1ccccc1", "expected_formula": "C6H5Cl"}, "C6H5Cl"),
    ],
)
def test_build_chem_structure_from_dictionary_or_smiles(api, spec, formula):
    resp = _build(api, {"kind": "chem_structure", "spec": spec, "placement": "solution"})
    assert resp.status_code == 200, resp.text
    block = resp.json()
    assert set(block) == BLOCK_KEYS
    assert block["kind"] == "chem_structure"
    assert block["origin"] == "teacher"
    assert block["placement"] == "solution"
    assert block["id"].startswith("blk_che_")
    assert block["computed"]["formula"] == formula
    validate_visual_block(block, require_spec=True)


@requires_sympy
@pytest.mark.parametrize(
    ("body", "message_part"),
    [
        (_math("variation_table", "poly3", "(((x+1)^4)^4)^4"), "quá phức tạp"),
        (_math("function_plot", "poly3", "(((x+1)^4)^4)^4"), "quá phức tạp"),
        (_math("variation_table", "poly3", "x^2 + 1"), "hàm bậc 3"),
        (_math("variation_table", "poly4_even", "x^4 + x^3 + 1"), "x^3"),
        (_math("variation_table", "rat_11", "(x^2 - 1)/(x - 1)"), "bậc 1/1"),
        (_math("variation_table", "poly3", "__import__('os').system('id')"), "Biểu thức chỉ được"),
        (_math("variation_table", "poly3", "x^(1+1)"), "Số mũ"),
        (_math("variation_table", "cubic", "x^3 - x"), "Lớp hàm số"),
        ({"kind": "variation_table", "spec": {}}, "function"),
    ],
)
def test_invalid_math_specs_return_422_with_clear_message(api, body, message_part):
    _assert_422(_build(api, body), contains=message_part)


@pytest.mark.parametrize(
    ("spec", "message_part"),
    [
        ({"smiles": "CC(C)(C)(C)C"}, "hóa trị"),
        ({"smiles": "CCO", "expected_formula": "C3H8O"}, "Công thức phân tử"),
        ({"smiles": "C%10CC%10"}, "%nn"),
        ({"dict_id": "chem:unobtainium"}, "dict_id"),
        ({"smiles": "C1CC1C1CC1C1CC1"}, "nhiều vòng"),
        ({}, "dict_id hoặc SMILES"),
    ],
)
def test_invalid_chem_specs_return_422_with_clear_message(api, spec, message_part):
    _assert_422(_build(api, {"kind": "chem_structure", "spec": spec}), contains=message_part)


def test_invalid_block_id_returns_422(api):
    body = {"kind": "chem_structure", "spec": {"dict_id": "chem:ethanol"}, "block_id": "bad id!"}
    _assert_422(_build(api, body), contains="block_id")


@pytest.mark.parametrize(
    "extra",
    [
        {"unexpected": True},
        {"kind": "table"},
        {"placement": "footer"},
        {"caption": "x" * 301},
        {"alt": "x" * 401},
        {"block_id": "x" * 65},
        {"spec": "not-an-object"},
    ],
)
def test_request_schema_is_strict(api, extra):
    body = {**_math("variation_table", "poly3", "x^3 - 3*x + 2"), **extra}
    resp = _build(api, body)
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_missing_math_engine_maps_to_503(api, monkeypatch):
    import rag.visual

    # `rag.visual` resolves SymPy-backed builders lazily; simulate a lean image without sympy.
    monkeypatch.delattr(rag.visual, "math_engine", raising=False)
    monkeypatch.setitem(sys.modules, "rag.visual.math_engine", None)
    resp = _build(api, _math("variation_table", "poly3", "x^3 - 3*x + 2"))
    assert resp.status_code == 503, resp.text
    error = resp.json()["error"]
    assert error["code"] == "VISUAL_ENGINE_UNAVAILABLE"
    assert error["message"] == "Bộ dựng hình minh họa hiện chưa sẵn sàng."
    # Chemistry does not need sympy and keeps working.
    chem = _build(api, {"kind": "chem_structure", "spec": {"dict_id": "chem:ethanol"}})
    assert chem.status_code == 200, chem.text


def test_catalog_missing_engine_maps_to_503(api, monkeypatch):
    monkeypatch.setitem(sys.modules, "rag.visual", None)
    resp = api.client.get(api.catalog_url, headers=api.teacher)
    assert resp.status_code == 503, resp.text
    error = resp.json()["error"]
    assert error["code"] == "VISUAL_ENGINE_UNAVAILABLE"
    assert error["message"] == "Bộ dựng hình minh họa hiện chưa sẵn sàng."


def test_edit_contract_error_messages_cover_blocks_and_text():
    from app.modules.quiz.service import _EDIT_CONTRACT_MESSAGES

    assert "3 khối" in _EDIT_CONTRACT_MESSAGES["edit_invalid_blocks"]
    assert "LaTeX" in _EDIT_CONTRACT_MESSAGES["edit_invalid_text"]


@requires_sympy
def test_build_function_plot_applies_view_options(api):
    body = _math("function_plot", "rat_11", "(2*x + 1)/(x - 1)")
    body["spec"]["view"] = {
        "asymptotes": False,
        "guides": True,
        "window": {"x0": -4, "x1": 6, "y0": -5, "y1": 8},
    }
    resp = _build(api, body)
    assert resp.status_code == 200, resp.text
    block = resp.json()
    assert block["spec"]["view"] == {
        "asymptotes": False,
        "window": {"x0": -4.0, "x1": 6.0, "y0": -5.0, "y1": 8.0},
    }
    assert block["computed"]["asymptotes"] == []
    assert block["computed"]["window"] == {"x0": -4.0, "x1": 6.0, "y0": -5.0, "y1": 8.0}
    validate_visual_block(block, require_spec=True)


@requires_sympy
@pytest.mark.parametrize(
    ("view", "contains"),
    [
        ({"window": {"x0": 2, "x1": 1, "y0": 0, "y1": 4}}, "Khung nhìn không hợp lệ"),
        ({"window": {"x0": -90, "x1": 0, "y0": 0, "y1": 4}}, "Khung nhìn không hợp lệ"),
        ({"zoom": 2}, "Tùy chọn hiển thị đồ thị không hợp lệ"),
    ],
)
def test_invalid_plot_view_is_a_clean_422(api, view, contains):
    body = _math("function_plot", "poly3", "x^3 - 3*x")
    body["spec"]["view"] = view
    _assert_422(_build(api, body), contains=contains)


MANUAL = {"xs": ["-inf", "-1", "1", "+inf"], "signs": ["+", "-", "+"],
          "marks": ["", "0", "0", ""], "ys": ["-inf", "3", "-1", "+inf"]}


@requires_sympy
def test_build_manual_variation_table(api):
    resp = _build(api, {"kind": "variation_table", "spec": {"manual": MANUAL, "fn": "f"}})
    assert resp.status_code == 200, resp.text
    block = resp.json()
    assert block["spec"]["manual"] == MANUAL
    assert block["computed"]["fn"] == "f"
    assert [y["pos"] for y in block["computed"]["ys"]] == ["bottom", "top", "bottom", "top"]
    validate_visual_block(block, require_spec=True)


@requires_sympy
def test_build_sign_table_only(api):
    spec = {"manual": {k: v for k, v in MANUAL.items() if k != "ys"}, "rows": ["sign"]}
    resp = _build(api, {"kind": "variation_table", "spec": spec})
    assert resp.status_code == 200, resp.text
    assert resp.json()["computed"]["rows"] == ["sign"]


@requires_sympy
@pytest.mark.parametrize(
    ("manual", "contains"),
    [
        ({**MANUAL, "ys": ["-inf", "-3", "-1", "+inf"]}, "mâu thuẫn"),
        ({**MANUAL, "xs": ["-inf", "1", "-1", "+inf"]}, "tăng dần"),
        ({**MANUAL, "marks": ["", "", "0", ""]}, "đổi dấu"),
        ({**MANUAL, "ys": ["-inf", "ba", "-1", "+inf"]}, "phân số"),
    ],
)
def test_inconsistent_manual_table_is_a_clean_422(api, manual, contains):
    _assert_422(_build(api, {"kind": "variation_table", "spec": {"manual": manual}}), contains=contains)


# --------------------------------------------------------------------------- distractor variants


def _variants(api, body, *, headers=None):
    return api.client.post(api.variants_url, json=body, headers=headers or api.teacher)


@requires_sympy
def test_variants_are_distinct_option_figures_of_the_same_class(api):
    body = {**_math("function_plot", "poly3", "x^3 - 3*x + 2"), "count": 3}
    body["spec"]["view"] = {"guides": False}
    resp = _variants(api, body)
    assert resp.status_code == 200, resp.text
    variants = resp.json()["variants"]
    assert [v["label"] for v in variants] == ["-f(x)", "f(-x)", "đổi dấu hệ số của x"]
    exprs = {v["block"]["spec"]["function"]["expr"] for v in variants}
    assert len(exprs) == 3 and "x^3 - 3*x + 2" not in exprs
    for v in variants:
        block = validate_visual_block(v["block"], require_spec=True)
        assert block["placement"] == "option" and block["origin"] == "teacher"
        assert block["spec"]["function"]["class"] == "poly3"
        assert block["spec"]["view"] == {"guides": False}  # display options carry over


@requires_sympy
def test_variation_table_variants_keep_rows_and_fn(api):
    body = _math("variation_table", "rat_11", "(2*x + 1)/(x - 1)")
    body["spec"].update(rows=["sign"], fn="f")
    resp = _variants(api, body)
    assert resp.status_code == 200, resp.text
    for v in resp.json()["variants"]:
        assert v["block"]["computed"]["rows"] == ["sign"] and v["block"]["computed"]["fn"] == "f"


@requires_sympy
def test_variants_need_a_function_spec_and_a_teacher(api):
    manual = {"kind": "variation_table", "spec": {"manual": {"xs": ["-inf", "+inf"], "signs": ["+"],
                                                             "marks": ["", ""], "ys": ["-inf", "+inf"]}}}
    _assert_422(_variants(api, manual), contains="biểu thức hàm số")
    assert _variants(api, {**_math("function_plot", "poly3", "x^3"), "count": 9}).status_code == 422
    assert _variants(api, {"kind": "chem_structure", "spec": {"dict_id": "chem:ethanol"}}).status_code == 422
    api.state["role"] = "STUDENT"
    assert _variants(api, _math("function_plot", "poly3", "x^3"), headers=api.student).status_code == 403
