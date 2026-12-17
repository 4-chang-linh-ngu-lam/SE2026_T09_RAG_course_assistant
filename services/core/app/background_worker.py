"""Core one-shot/polling runner for independent background module workers."""

import argparse
import logging
import signal
from threading import Event, Thread

from app.modules.identity.delivery_worker import drain_pending_deliveries
from app.modules.notification.worker import drain_outbox

logger = logging.getLogger(__name__)


def run_batch(batch_size: int) -> dict[str, int]:
    published = drain_outbox(batch_size=batch_size)
    credentials = drain_pending_deliveries(batch_size=batch_size)
    return {
        "notification_events": published,
        **{f"credential_{key}": value for key, value in credentials.items()},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Xử lý thông báo và email tài khoản trong nền")
    parser.add_argument("--once", action="store_true", help="Xử lý một lượt rồi dừng")
    parser.add_argument("--batch-size", type=int, default=100, help="Số mục xử lý mỗi lượt")
    parser.add_argument("--poll-seconds", type=float, default=2, help="Số giây chờ giữa các lượt")
    args = parser.parse_args(argv)
    if not 1 <= args.batch_size <= 1000 or args.poll_seconds <= 0:
        parser.error("Số mục mỗi lượt cần từ 1 đến 1000 và thời gian chờ phải lớn hơn 0.")
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    if args.once:
        result = run_batch(args.batch_size)
        if result["notification_events"] or result["credential_attempted"]:
            logger.info(
                "Đã xử lý một lượt thông báo và email: %s thông báo; thử gửi %s email, "
                "gửi thành công %s, đang chờ %s, đã hủy %s, cần cấp lại %s.",
                result["notification_events"],
                result["credential_attempted"],
                result["credential_delivered"],
                result["credential_pending"],
                result["credential_cancelled"],
                result["credential_needs_reissue"],
            )
        return 0

    def _delivery_loop() -> None:
        while not stop.is_set():
            try:
                credentials = drain_pending_deliveries(batch_size=args.batch_size)
                if credentials.get("attempted"):
                    logger.info(
                        "Đã xử lý lượt email tài khoản: thử gửi %s, thành công %s, đang chờ %s, "
                        "đã hủy %s, cần cấp lại %s.",
                        credentials["attempted"],
                        credentials["delivered"],
                        credentials["pending"],
                        credentials["cancelled"],
                        credentials["needs_reissue"],
                    )
            except Exception as exc:  # noqa: BLE001 - isolate SMTP worker loop from notification outbox
                logger.error("Lỗi vòng lặp gửi email tài khoản (%s)", type(exc).__name__)
            stop.wait(args.poll_seconds)

    delivery_thread = Thread(target=_delivery_loop, name="core-credential-delivery", daemon=True)
    delivery_thread.start()
    try:
        while not stop.is_set():
            published = drain_outbox(batch_size=args.batch_size)
            if published:
                logger.info("Đã xử lý %s sự kiện thông báo trong nền.", published)
            stop.wait(args.poll_seconds)
    finally:
        stop.set()
        delivery_thread.join(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
