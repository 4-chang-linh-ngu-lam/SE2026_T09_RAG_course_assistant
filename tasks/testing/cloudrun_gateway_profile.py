"""Render a public HTTP/2 Gateway + Next.js sidecar Cloud Run manifest.

The output is declarative only. It pins images by digest and contains configuration,
not secret values. Cloud Run deployment and IAM provisioning are separate gated steps.
"""

from __future__ import annotations

import argparse
import re
import shlex
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from tasks.testing.cloudrun_migration_jobs import _IMAGE, _REGION, PROJECT
from tasks.testing.gcloud_cli import run_gcloud

_ALLOWED_ENV = {
    "CORE_API_URL", "DOCUMENT_API_URL", "LEARNING_API_URL", "NOTIFICATION_API_URL",
    "AI_API_URL", "WEB_ORIGIN", "CLOUD_RUN_IAM_AUTH_ENABLED", "NEXT_PUBLIC_DATA_MODE",
    "NEXT_PUBLIC_LEARNING_AI_SHORT_ESSAY_ENABLED",
}
_SECRET_NAME = re.compile(r"(?:SECRET|PASSWORD|TOKEN|PRIVATE|DATABASE|API_KEY|CREDENTIAL)", re.IGNORECASE)


def render_gateway_service(
    *, project_number: str, region: str, gateway_image: str, web_image: str,
    config_file: Path,
) -> dict:
    if not re.fullmatch(r"[0-9]{6,20}", project_number):
        raise ValueError("A numeric GCP project number is required for the service namespace")
    if not _REGION.fullmatch(region):
        raise ValueError("Invalid Cloud Run region")
    if not _IMAGE.fullmatch(gateway_image) or not _IMAGE.fullmatch(web_image):
        raise ValueError("Both Gateway and Web images must use immutable Artifact Registry digests")
    raw = yaml.safe_load(Path(config_file).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or any(not isinstance(k, str) or not isinstance(v, (str, int, float, bool)) for k, v in raw.items()):
        raise ValueError("Gateway config must be a flat mapping of scalar environment values")
    if set(raw) - _ALLOWED_ENV or any(_SECRET_NAME.search(key) for key in raw):
        raise ValueError("Gateway config contains unknown or secret-like variable names")
    required = {"CORE_API_URL", "DOCUMENT_API_URL", "LEARNING_API_URL", "NOTIFICATION_API_URL", "AI_API_URL", "WEB_ORIGIN"}
    if not required <= set(raw):
        raise ValueError("Gateway config is missing service origins or web origin")
    if raw.get("CLOUD_RUN_IAM_AUTH_ENABLED") != "true" or raw.get("NEXT_PUBLIC_DATA_MODE") != "live":
        raise ValueError("Gateway must use Cloud Run IAM and live data mode")
    web_origin = urlsplit(str(raw["WEB_ORIGIN"]))
    if (
        web_origin.scheme != "https" or not web_origin.hostname or web_origin.username
        or web_origin.password or web_origin.path not in {"", "/"} or web_origin.query or web_origin.fragment
    ):
        raise ValueError("WEB_ORIGIN must be a credential-free HTTPS origin")
    for key in ("CORE_API_URL", "DOCUMENT_API_URL", "LEARNING_API_URL", "NOTIFICATION_API_URL", "AI_API_URL"):
        origin = urlsplit(str(raw[key]))
        if (
            origin.scheme != "https" or not origin.hostname or not origin.hostname.endswith(".run.app")
            or origin.username or origin.password or origin.path not in {"", "/"}
            or origin.query or origin.fragment
        ):
            raise ValueError(f"{key} must be a private Cloud Run HTTPS origin")
    web_env = [{"name": key, "value": str(value)} for key, value in sorted(raw.items())]
    web_env.extend([
        {"name": "HOSTNAME", "value": "0.0.0.0"},
        {"name": "NODE_ENV", "value": "production"},
        {"name": "PORT", "value": "3000"},
    ])
    return {
        "apiVersion": "serving.knative.dev/v1",
        "kind": "Service",
        "metadata": {
            "name": "lumi-mvp-gateway",
            "namespace": project_number,
            "annotations": {"run.googleapis.com/ingress": "all", "run.googleapis.com/invoker-iam-disabled": "true"},
        },
        "spec": {
            "template": {
                "metadata": {
                    "annotations": {
                        "autoscaling.knative.dev/minScale": "0",
                        "autoscaling.knative.dev/maxScale": "1",
                        "run.googleapis.com/cpu-throttling": "true",
                        "run.googleapis.com/container-dependencies": '{"gateway":["web"]}',
                    }
                },
                "spec": {
                    "serviceAccountName": f"lumi-mvp-gateway@{PROJECT}.iam.gserviceaccount.com",
                    "containerConcurrency": 10,
                    "timeoutSeconds": 300,
                    "containers": [
                        {
                            "name": "gateway",
                            "image": gateway_image,
                            "ports": [{"name": "h2c", "containerPort": 8080}],
                            "resources": {"limits": {"cpu": "1", "memory": "512Mi"}},
                            "startupProbe": {"httpGet": {"path": "/healthz", "port": 8080}, "periodSeconds": 1, "timeoutSeconds": 1, "failureThreshold": 30},
                        },
                        {
                            "name": "web",
                            "image": web_image,
                            "env": web_env,
                            "startupProbe": {"tcpSocket": {"port": 3000}, "periodSeconds": 1, "timeoutSeconds": 1, "failureThreshold": 30},
                            "resources": {"limits": {"cpu": "1", "memory": "1Gi"}},
                        },
                    ],
                },
            }
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--region", required=True)
    parser.add_argument("--project-number", required=True)
    parser.add_argument("--gateway-image", required=True)
    parser.add_argument("--web-image", required=True)
    parser.add_argument("--config-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--billing-quota-and-isolation-verified", action="store_true")
    parser.add_argument("--backend-invoker-bindings-verified", action="store_true")
    args = parser.parse_args()
    document = render_gateway_service(
        project_number=args.project_number,
        region=args.region,
        gateway_image=args.gateway_image,
        web_image=args.web_image,
        config_file=args.config_file,
    )
    args.output.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    command = [
        "gcloud", "run", "services", "replace", str(args.output),
        "--project", PROJECT, "--region", args.region, "--quiet",
    ]
    if args.apply:
        if not args.billing_quota_and_isolation_verified or not args.backend_invoker_bindings_verified:
            parser.error("Gateway apply requires verified billing/isolation and backend invoker bindings")
        run_gcloud(command, check=True, timeout=300)
    else:
        print(f"Rendered {args.output}.")
        print(shlex.join(command))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
