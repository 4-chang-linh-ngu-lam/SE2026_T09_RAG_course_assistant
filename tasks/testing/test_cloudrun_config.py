import pytest
import yaml

from tasks.testing.cloudrun_config import read_cloudrun_config


def test_cloudrun_config_rejects_secret_token_variables(tmp_path):
    path = tmp_path / "service.yaml"
    path.write_text(yaml.safe_dump({"SERVICE_ACCESS_TOKEN": "should-not-be-inline"}), encoding="utf-8")

    with pytest.raises(ValueError, match="secret payload"):
        read_cloudrun_config(path, require_iam=False)


def test_cloudrun_config_allows_nonsecret_token_limits_and_tokenizer_settings(tmp_path):
    path = tmp_path / "service.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "AI_EMBEDDING_EXTERNAL_MAX_REQUEST_TOKENS": 8192,
                "AI_EMBEDDING_TOKENIZER_ENCODING": "cl100k_base",
                "LLM_CONTEXT_TOKENS": 8192,
            }
        ),
        encoding="utf-8",
    )

    values = read_cloudrun_config(path, require_iam=False)
    assert values["AI_EMBEDDING_EXTERNAL_MAX_REQUEST_TOKENS"] == 8192
    assert values["AI_EMBEDDING_TOKENIZER_ENCODING"] == "cl100k_base"
