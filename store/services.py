import hashlib
import hmac
import json
from dataclasses import dataclass
from decimal import Decimal

from django.db import transaction

from .fulfillment_service import (
    FulfillmentOutcome,
    FulfillmentRequest,
    build_fulfillment_request,
    execute_provider_and_record,
)
from .models import Order, TransactionLog

ALLOWED_PAYMENT_EVENT_STATUSES = {"PAID", "FAILED", "EXPIRED"}


class OrderNotFoundError(Exception):
    """Raised when an order with the given invoice code does not exist."""


class InvalidTransitionError(Exception):
    """Raised when a requested payment status transition is not permitted."""


class AmountMismatchError(Exception):
    """Raised when incoming payment amount does not match Order.amount."""


@dataclass
class PaymentUpdateResult:
    order: Order
    changed: bool
    idempotent: bool
    message: str


def verify_webhook_signature(raw_body: bytes, provided_signature: str, secret: str) -> bool:
    """Verify HMAC-SHA256 webhook signature using constant-time comparison."""
    if not secret or not provided_signature:
        return False

    normalized_sig = provided_signature.strip()
    if normalized_sig.lower().startswith("sha256="):
        normalized_sig = normalized_sig.split("=", 1)[1].strip()

    if not normalized_sig:
        return False

    expected_sig = hmac.new(
        secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(normalized_sig.lower(), expected_sig.lower())


def _log_event(order: Order, event: str, payload_dict: dict) -> TransactionLog:
    """Persist a sanitized JSON TransactionLog entry."""
    return TransactionLog.objects.create(
        order=order,
        event=event,
        payload=json.dumps(payload_dict),
    )


def process_payment_event(
    invoice_code: str,
    target_payment_status: str,
    *,
    source: str,
    provider_ref: str = "",
    expected_amount: Decimal | None = None,
    simulate_fulfillment: bool = True,
) -> PaymentUpdateResult:
    """
    Atomically transition an Order's payment status with row locking (select_for_update),
    strict idempotency, and decoupled top-up provider fulfillment execution.
    """
    normalized_code = (invoice_code or "").strip().upper()
    normalized_target = (target_payment_status or "").strip().upper()
    clean_provider_ref = (provider_ref or "").strip()[:120]

    if normalized_target not in ALLOWED_PAYMENT_EVENT_STATUSES:
        raise InvalidTransitionError(
            f"Status pembayaran '{target_payment_status}' tidak valid."
        )

    rejection_log: tuple[int, str, dict] | None = None
    rejection_exc: Exception | None = None
    dispatch_order_id: int | None = None
    dispatch_req: FulfillmentRequest | None = None
    final_paid_order: Order | None = None

    with transaction.atomic():
        order = (
            Order.objects.select_for_update()
            .select_related("game", "denomination")
            .filter(invoice_code=normalized_code)
            .first()
        )
        if not order:
            raise OrderNotFoundError(
                f"Order dengan invoice {normalized_code} tidak ditemukan."
            )

        if expected_amount is not None and Decimal(expected_amount) != order.amount:
            rejection_log = (
                order.pk,
                "PAYMENT_AMOUNT_MISMATCH",
                {
                    "message": "Nominal pembayaran tidak sesuai dengan total tagihan order.",
                    "source": source,
                    "expected_amount": str(order.amount),
                    "received_amount": str(expected_amount),
                },
            )
            rejection_exc = AmountMismatchError(
                "Nominal pembayaran tidak sesuai dengan total tagihan."
            )
        elif order.payment_status == "PAID":
            if normalized_target == "PAID":
                if order.fulfillment_status in {"PROCESSING", "SUCCESS"}:
                    _log_event(
                        order,
                        "PAYMENT_IDEMPOTENT_IGNORED",
                        {
                            "message": "Notifikasi pembayaran duplikat diabaikan (order sudah lunas).",
                            "source": source,
                            "payment_status": order.payment_status,
                            "fulfillment_status": order.fulfillment_status,
                        },
                    )
                    return PaymentUpdateResult(
                        order=order,
                        changed=False,
                        idempotent=True,
                        message="Order sudah berstatus lunas; pemrosesan ulang diabaikan secara idempotent.",
                    )

                if clean_provider_ref and not order.provider_ref:
                    order.provider_ref = clean_provider_ref
                order.fulfillment_status = "PROCESSING"
                order.save(
                    update_fields=["fulfillment_status", "provider_ref", "updated_at"]
                )
                final_paid_order = order
                if simulate_fulfillment:
                    dispatch_order_id = order.pk
                    dispatch_req = build_fulfillment_request(order)
            else:
                rejection_log = (
                    order.pk,
                    "PAYMENT_TRANSITION_REJECTED",
                    {
                        "message": f"Perubahan status dari PAID ke {normalized_target} ditolak.",
                        "source": source,
                        "current_status": order.payment_status,
                        "requested_status": normalized_target,
                    },
                )
                rejection_exc = InvalidTransitionError(
                    f"Order yang sudah lunas (PAID) tidak dapat diubah menjadi {normalized_target}."
                )
        elif order.payment_status in {"FAILED", "EXPIRED"}:
            if normalized_target == order.payment_status:
                _log_event(
                    order,
                    "PAYMENT_IDEMPOTENT_IGNORED",
                    {
                        "message": f"Notifikasi duplikat untuk status {order.payment_status} diabaikan.",
                        "source": source,
                        "payment_status": order.payment_status,
                    },
                )
                return PaymentUpdateResult(
                    order=order,
                    changed=False,
                    idempotent=True,
                    message=f"Order sudah berstatus {order.payment_status}; pemrosesan ulang diabaikan.",
                )

            rejection_log = (
                order.pk,
                "PAYMENT_TRANSITION_REJECTED",
                {
                    "message": f"Perubahan status dari {order.payment_status} ke {normalized_target} ditolak.",
                    "source": source,
                    "current_status": order.payment_status,
                    "requested_status": normalized_target,
                },
            )
            rejection_exc = InvalidTransitionError(
                f"Order berstatus {order.payment_status} tidak dapat diubah menjadi {normalized_target}."
            )
        else:
            # Current status is PENDING
            if normalized_target == "PAID":
                order.payment_status = "PAID"
                order.fulfillment_status = "PROCESSING"
                if clean_provider_ref:
                    order.provider_ref = clean_provider_ref
                order.save(
                    update_fields=[
                        "payment_status",
                        "fulfillment_status",
                        "provider_ref",
                        "updated_at",
                    ]
                )
                _log_event(
                    order,
                    "PAYMENT_CONFIRMED",
                    {
                        "message": "Pembayaran berhasil dikonfirmasi dan sedang diproses.",
                        "source": source,
                        "payment_status": order.payment_status,
                        "fulfillment_status": order.fulfillment_status,
                        "amount": str(order.amount),
                    },
                )
                final_paid_order = order
                if simulate_fulfillment:
                    dispatch_order_id = order.pk
                    dispatch_req = build_fulfillment_request(order)
            elif normalized_target == "FAILED":
                order.payment_status = "FAILED"
                order.fulfillment_status = "FAILED"
                if clean_provider_ref:
                    order.provider_ref = clean_provider_ref
                order.save(
                    update_fields=[
                        "payment_status",
                        "fulfillment_status",
                        "provider_ref",
                        "updated_at",
                    ]
                )
                _log_event(
                    order,
                    "PAYMENT_FAILED",
                    {
                        "message": "Pembayaran gagal diproses.",
                        "source": source,
                        "payment_status": order.payment_status,
                        "fulfillment_status": order.fulfillment_status,
                    },
                )
                return PaymentUpdateResult(
                    order=order,
                    changed=True,
                    idempotent=False,
                    message="Status order diperbarui menjadi pembayaran gagal.",
                )
            else:
                order.payment_status = "EXPIRED"
                order.fulfillment_status = "FAILED"
                if clean_provider_ref:
                    order.provider_ref = clean_provider_ref
                order.save(
                    update_fields=[
                        "payment_status",
                        "fulfillment_status",
                        "provider_ref",
                        "updated_at",
                    ]
                )
                _log_event(
                    order,
                    "PAYMENT_EXPIRED",
                    {
                        "message": "Batas waktu pembayaran telah kedaluwarsa.",
                        "source": source,
                        "payment_status": order.payment_status,
                        "fulfillment_status": order.fulfillment_status,
                    },
                )
                return PaymentUpdateResult(
                    order=order,
                    changed=True,
                    idempotent=False,
                    message="Status order diperbarui menjadi kedaluwarsa.",
                )

    if rejection_log is not None and rejection_exc is not None:
        order_id, event_name, payload = rejection_log
        TransactionLog.objects.create(
            order_id=order_id,
            event=event_name,
            payload=json.dumps(payload),
        )
        raise rejection_exc

    if dispatch_order_id is not None and dispatch_req is not None:
        fulfillment_result = execute_provider_and_record(
            dispatch_order_id,
            dispatch_req,
            source=source,
        )
        if fulfillment_result.outcome == FulfillmentOutcome.SUCCESS:
            summary_msg = "Pembayaran berhasil dikonfirmasi dan pesanan telah diproses."
        elif fulfillment_result.outcome == FulfillmentOutcome.PENDING:
            summary_msg = "Pembayaran berhasil dikonfirmasi; top up sedang diproses penyedia."
        else:
            summary_msg = (
                "Pembayaran berhasil dikonfirmasi, namun pengiriman top up gagal dan dapat dicoba ulang."
            )
        return PaymentUpdateResult(
            order=fulfillment_result.order,
            changed=True,
            idempotent=False,
            message=summary_msg,
        )

    if final_paid_order is not None:
        return PaymentUpdateResult(
            order=final_paid_order,
            changed=True,
            idempotent=False,
            message="Pembayaran berhasil dikonfirmasi.",
        )

    raise RuntimeError("Unexpected payment processing state.")
