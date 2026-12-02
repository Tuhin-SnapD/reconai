import logging
import os
import time

from reconai.db import SessionLocal
from reconai.payments.service import process_next_event


logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("reconai.payment_worker")


def run() -> None:
    debit_account_code = os.getenv("RECONAI_CAPTURE_DEBIT_ACCOUNT_CODE", "").strip()
    credit_account_code = os.getenv("RECONAI_CAPTURE_CREDIT_ACCOUNT_CODE", "").strip()
    logger.info("Payment outbox worker started")
    while True:
        try:
            with SessionLocal() as session:
                worked = process_next_event(
                    session,
                    debit_account_code=debit_account_code,
                    credit_account_code=credit_account_code,
                )
            if not worked:
                time.sleep(1)
        except Exception:
            logger.exception("Payment outbox worker iteration failed")
            time.sleep(1)


if __name__ == "__main__":
    run()
