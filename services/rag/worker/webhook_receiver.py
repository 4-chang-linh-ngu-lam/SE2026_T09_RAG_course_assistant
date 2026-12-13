"""Local alert delivery sink used to prove Alertmanager webhooks arrive."""

from __future__ import annotations

import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .logging import configure_worker_logging


class AlertHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/health":
            self.send_error(404)
            return
        self._json(200, {"status": "ok"})

    def do_POST(self):
        if self.path != "/alerts":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1024 * 1024:
                raise ValueError("invalid alert payload size")
            payload = json.loads(self.rfile.read(length))
            alerts = (
                payload
                if isinstance(payload, list)
                else payload.get("alerts", [payload])
            )
            names = sorted(
                {
                    str(alert.get("labels", {}).get("alertname", "unknown"))[:128]
                    for alert in alerts
                }
            )
            logging.getLogger("services.rag.worker").info(
                "alert_delivered",
                extra={
                    "event": f"alert_delivered:{','.join(names)}"[:256],
                    "count": len(alerts),
                },
            )
            self._json(200, {"received": len(alerts), "alerts": names})
        except (ValueError, json.JSONDecodeError):
            self._json(400, {"error": "invalid alert payload"})

    def _json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        return


def main() -> None:
    configure_worker_logging()
    ThreadingHTTPServer(("0.0.0.0", 8099), AlertHandler).serve_forever()


if __name__ == "__main__":
    main()
