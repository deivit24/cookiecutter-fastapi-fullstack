from app.core.celery_app import celery_app
from app.core.config import settings
from app.core.email import build_message, deliver


@celery_app.task(name="orders.send_order_confirmation", autoretry_for=(OSError,), max_retries=5)
def send_order_confirmation(
    email: str, username: str, order_id: str, total: str, lines: list[str]
) -> None:
    items = "\n".join(f"  - {line}" for line in lines)
    body = (
        f"Hi {username},\n\nThanks for your order {order_id}!\n\n"
        f"{items}\n\nTotal: {total}\n\n- The {settings.PROJECT_NAME} team"
    )
    deliver(build_message(email, f"Order confirmation {order_id[:8]}", body))
