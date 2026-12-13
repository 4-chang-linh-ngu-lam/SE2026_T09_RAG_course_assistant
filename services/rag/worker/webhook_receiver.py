"""Local alert delivery sink used to verify Alertmanager webhooks arrive."""

from __future__ import annotations

import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_ALERT_PAYLOAD_BYTES = 1024 * 1024
logger = logging.getLogger("services.rag.worker.alerts")


def extract_alert_names(payload: object) -> list[str]:
    """Return sorted, bounded alert names without logging secrets or PII."""
    if isinstance(payload, list):
        alerts = payload
    elif isinstance(payload, dict):
        raw_alerts = payload.get("alerts")
        alerts = raw_alerts if isinstance(raw_alerts, list) else [payload]
    else:
        raise TypeError("alert payload must be a JSON object or list")

    names = set()
    for alert in alerts:
        if not isinstance(alert, dict):
            raise TypeError("each alert entry must be a JSON object")
        labels = alert.get("labels")
        name = labels.get("alertname", "unknown") if isinstance(labels, dict) else "unknown"
        names.add(str(name)[:128])
    return sorted(names)


class AlertHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path != "/health":
            self.send_error(404)
            return
        self._json(200, {"status": "ok"})

    def do_POST(self) -> None:
        if self.path != "/alerts":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_ALERT_PAYLOAD_BYTES:
                raise ValueError("invalid alert payload size")
            payload = json.loads(self.rfile.read(length))
            names = extract_alert_names(payload)
            count = (
                len(payload)
                if isinstance(payload, list)
                else len(payload.get("alerts", [payload]))
                if isinstance(payload, dict)
                else 0
            )
            logger.info(
                "alert_delivered count=%s alerts=%s",
                count,
                ",".join(names)[:256],
            )
            self._json(200, {"received": count, "alerts": names})
        except (TypeError, ValueError, json.JSONDecodeError):
            self._json(400, {"error": "invalid alert payload"})

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    ThreadingHTTPServer(("0.0.0.0", 8099), AlertHandler).serve_forever()


if __name__ == "__main__":
    main()
