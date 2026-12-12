import pytest
import yaml

from tasks.testing.cloudrun_gateway_profile import render_gateway_service

IMAGE = "asia-southeast1-docker.pkg.dev/lumi/repo/image@sha256:" + "a" * 64
CONFIG = {
    "CORE_API_URL": "https://core.example.run.app",
    "DOCUMENT_API_URL": "https://document.example.run.app",
    "LEARNING_API_URL": "https://learning.example.run.app",
    "NOTIFICATION_API_URL": "https://notification.example.run.app",
    "AI_API_URL": "https://ai.example.run.app",
    "WEB_ORIGIN": "https://school.example.edu",
    "CLOUD_RUN_IAM_AUTH_ENABLED": "true",
    "NEXT_PUBLIC_DATA_MODE": "live",
}


def test_gateway_manifest_is_public_h2c_and_orders_web_sidecar(tmp_path):
    config_file = tmp_path / "gateway.yaml"
    config_file.write_text(yaml.safe_dump(CONFIG), encoding="utf-8")
    service = render_gateway_service(
        project_number="123456789012", region="asia-southeast1", gateway_image=IMAGE,
        web_image=IMAGE, config_file=config_file
    )
    spec = service["spec"]["template"]["spec"]
    annotations = service["spec"]["template"]["metadata"]["annotations"]
    assert spec["containerConcurrency"] == 10
    assert service["metadata"]["annotations"]["run.googleapis.com/invoker-iam-disabled"] == "true"
    assert service["metadata"]["namespace"] == "123456789012"
    assert spec["containers"][0]["ports"] == [{"name": "h2c", "containerPort": 8080}]
    assert annotations["run.googleapis.com/container-dependencies"] == '{"gateway":["web"]}'
    assert spec["containers"][1]["env"][-3:] == [
        {"name": "HOSTNAME", "value": "0.0.0.0"},
        {"name": "NODE_ENV", "value": "production"},
        {"name": "PORT", "value": "3000"},
    ]


def test_gateway_profile_rejects_mutable_images_and_secret_values(tmp_path):
    config_file = tmp_path / "gateway.yaml"
    config_file.write_text(yaml.safe_dump({**CONFIG, "CORE_API_KEY": "must-not-pass"}), encoding="utf-8")
    with pytest.raises(ValueError, match="secret-like"):
        render_gateway_service(project_number="123456789012", region="asia-southeast1", gateway_image=IMAGE, web_image=IMAGE, config_file=config_file)
    config_file.write_text(yaml.safe_dump(CONFIG), encoding="utf-8")
    with pytest.raises(ValueError, match="immutable"):
        render_gateway_service(project_number="123456789012", region="asia-southeast1", gateway_image="nginx:latest", web_image=IMAGE, config_file=config_file)


def test_gateway_profile_rejects_http_or_credentialed_service_origins(tmp_path):
    config_file = tmp_path / "gateway.yaml"
    config_file.write_text(yaml.safe_dump({**CONFIG, "DOCUMENT_API_URL": "http://document:8100"}), encoding="utf-8")
    with pytest.raises(ValueError, match="private Cloud Run HTTPS origin"):
        render_gateway_service(project_number="123456789012", region="asia-southeast1", gateway_image=IMAGE, web_image=IMAGE, config_file=config_file)


def test_gateway_nginx_is_configured_for_cleartext_http2_and_local_web_sidecar():
    from pathlib import Path

    gateway_dir = Path(__file__).parents[2] / "gateway"
    config = (gateway_dir / "cloudrun.conf").read_text(encoding="utf-8")
    local_config = (gateway_dir / "nginx.conf").read_text(encoding="utf-8")
    assert "listen 8080;" in config
    assert "http2 on;" in config
    assert "proxy_pass http://127.0.0.1:3000;" in config
    assert "client_max_body_size 52m;" in config
    assert '"~*^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"' in config
    assert '"~*^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"' in local_config
