from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
import json
import uuid

from django.conf import settings
from django.db import transaction
import requests

from .models import Order, TransactionLog


class FulfillmentOutcome(str, Enum):
    SUCCESS = "SUCCESS"
    PENDING = "PENDING"
    RETRYABLE_FAILURE = "RETRYABLE_FAILURE"
    FAILED = "FAILED"


class FulfillmentOrderNotFoundError(Exception):
    """Raised when no Order matches the given invoice code."""


class InvalidFulfillmentStateError(Exception):
    """Raised when an Order is not eligible for top-up fulfillment."""


@dataclass(frozen=True)
class FulfillmentRequest:
    invoice_code: str
    provider_sku: str
    game_slug: str
    game_user_id: str
    game_zone_id: str
    amount: Decimal


@dataclass(frozen=True)
class ProviderFulfillmentResult:
    outcome: FulfillmentOutcome
    provider_ref: str = ""
    message: str = ""
    error_code: str = ""
    raw_summary: dict = field(default_factory=dict)


@dataclass
class FulfillmentExecutionResult:
    order: Order
    processed: bool
    idempotent: bool
    outcome: FulfillmentOutcome
    message: str


class BaseTopupProvider(ABC):
    """Abstract contract for game item top-up providers."""

    provider_name: str = "base"

    @abstractmethod
    def submit_topup(self, req: FulfillmentRequest) -> ProviderFulfillmentResult:
        """Submit a top-up request and return a normalized ProviderFulfillmentResult."""


class MockTopupProvider(BaseTopupProvider):
    """Configurable mock provider for safe local development and automated testing."""

    provider_name = "mock"

    def __init__(self, scenario: str = "success"):
        self.scenario = (scenario or "success").strip().lower()

    def submit_topup(self, req: FulfillmentRequest) -> ProviderFulfillmentResult:
        if self.scenario in {"pending", "processing"}:
            return ProviderFulfillmentResult(
                outcome=FulfillmentOutcome.PENDING,
                provider_ref=f"SIM-PEND-{uuid.uuid4().hex[:6].upper()}",
                message="Permintaan top up diterima penyedia dan sedang diproses (simulasi).",
                raw_summary={"mode": "mock", "scenario": self.scenario, "sku": req.provider_sku},
            )

        if self.scenario == "timeout":
            return ProviderFulfillmentResult(
                outcome=FulfillmentOutcome.RETRYABLE_FAILURE,
                message="Koneksi ke API penyedia top up melebihi batas waktu (simulasi timeout).",
                error_code="PROVIDER_TIMEOUT",
                raw_summary={"mode": "mock", "scenario": self.scenario},
            )

        if self.scenario == "failed":
            return ProviderFulfillmentResult(
                outcome=FulfillmentOutcome.FAILED,
                message="Penyedia top up menolak transaksi untuk akun/SKU tujuan (simulasi gagal).",
                error_code="PROVIDER_REJECTED",
                raw_summary={"mode": "mock", "scenario": self.scenario},
            )

        return ProviderFulfillmentResult(
            outcome=FulfillmentOutcome.SUCCESS,
            provider_ref=f"SIM-{uuid.uuid4().hex[:8].upper()}",
            message="Top up berhasil diproses ke akun tujuan (simulasi).",
            raw_summary={"mode": "mock", "scenario": "success", "sku": req.provider_sku},
        )


class HttpTopupProvider(BaseTopupProvider):
    """
    Generic HTTP adapter for real game top-up provider APIs.
    Requires explicit base_url and api_key from settings/environment; never hardcodes secrets.
    """

    provider_name = "http"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        timeout_seconds: float = 10.0,
    ):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_key = (api_key or "").strip()
        self.timeout_seconds = max(1.0, float(timeout_seconds or 10.0))

    def submit_topup(self, req: FulfillmentRequest) -> ProviderFulfillmentResult:
        if not self.base_url or not self.api_key:
            return ProviderFulfillmentResult(
                outcome=FulfillmentOutcome.FAILED,
                message="Konfigurasi API penyedia top up belum lengkap (BASE_URL atau API_KEY kosong).",
                error_code="PROVIDER_NOT_CONFIGURED",
            )

        if not self.base_url.startswith(("http://", "https://")):
            return ProviderFulfillmentResult(
                outcome=FulfillmentOutcome.FAILED,
                message="Skema URL penyedia top up tidak valid.",
                error_code="INVALID_PROVIDER_URL",
            )

        endpoint = f"{self.base_url}/topups"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        payload = {
            "reference_id": req.invoice_code,
            "sku": req.provider_sku,
            "game": req.game_slug,
            "user_id": req.game_user_id,
            "zone_id": req.game_zone_id,
            "amount": str(req.amount),
        }

        try:
            response = requests.post(
                endpoint,
                json=payload,
                headers=headers,
                timeout=self.timeout_seconds,
            )
        except requests.Timeout:
            return ProviderFulfillmentResult(
                outcome=FulfillmentOutcome.RETRYABLE_FAILURE,
                message="Permintaan ke penyedia top up timeout.",
                error_code="HTTP_TIMEOUT",
            )
        except requests.RequestException:
            # Never embed exception string directly in case transport objects contain sensitive URLs/headers
            return ProviderFulfillmentResult(
                outcome=FulfillmentOutcome.RETRYABLE_FAILURE,
                message="Gagal terhubung ke API penyedia top up.",
                error_code="HTTP_REQUEST_ERROR",
            )

        if response.status_code >= 500:
            return ProviderFulfillmentResult(
                outcome=FulfillmentOutcome.RETRYABLE_FAILURE,
                message=f"Server penyedia top up mengembalikan status {response.status_code}.",
                error_code=f"HTTP_{response.status_code}",
            )

        try:
            data = response.json()
        except ValueError:
            data = {}

        if not isinstance(data, dict):
            data = {}

        if response.status_code >= 400:
            err_msg = str(data.get("message") or "Permintaan ditolak oleh penyedia top up.")[:200]
            return ProviderFulfillmentResult(
                outcome=FulfillmentOutcome.FAILED,
                message=err_msg,
                error_code=f"HTTP_{response.status_code}",
            )

        remote_status = str(data.get("status") or "").strip().lower()
        provider_ref = str(data.get("provider_ref") or data.get("ref_id") or "").strip()[:120]
        remote_msg = str(data.get("message") or "").strip()[:200]

        if remote_status in {"success", "completed", "ok"}:
            return ProviderFulfillmentResult(
                outcome=FulfillmentOutcome.SUCCESS,
                provider_ref=provider_ref,
                message=remote_msg or "Top up berhasil diproses oleh penyedia.",
                raw_summary={"http_status": response.status_code, "remote_status": remote_status},
            )
        if remote_status in {"pending", "processing"}:
            return ProviderFulfillmentResult(
                outcome=FulfillmentOutcome.PENDING,
                provider_ref=provider_ref,
                message=remote_msg or "Top up sedang diproses oleh penyedia.",
                raw_summary={"http_status": response.status_code, "remote_status": remote_status},
            )

        return ProviderFulfillmentResult(
            outcome=FulfillmentOutcome.FAILED,
            provider_ref=provider_ref,
            message=remote_msg or "Transaksi top up gagal diproses oleh penyedia.",
            error_code=str(data.get("error_code") or "PROVIDER_FAILED")[:60],
            raw_summary={"http_status": response.status_code, "remote_status": remote_status or "unknown"},
        )


def get_topup_provider(scenario: str | None = None) -> BaseTopupProvider:
    """Resolve configured top-up provider ('mock' or 'http') from Django settings."""
    mode = getattr(settings, "TOPUP_PROVIDER_MODE", "mock").strip().lower()
    if mode == "http":
        return HttpTopupProvider(
            base_url=getattr(settings, "TOPUP_PROVIDER_BASE_URL", ""),
            api_key=getattr(settings, "TOPUP_PROVIDER_API_KEY", ""),
            timeout_seconds=getattr(settings, "TOPUP_PROVIDER_TIMEOUT_SECONDS", 10.0),
        )
    resolved_scenario = scenario or getattr(settings, "TOPUP_MOCK_SCENARIO", "success")
    return MockTopupProvider(scenario=resolved_scenario)


def _log_fulfillment_event(order: Order, event: str, payload: dict) -> TransactionLog:
    """Create a sanitized JSON TransactionLog entry."""
    return TransactionLog.objects.create(
        order=order,
        event=event,
        payload=json.dumps(payload),
    )


def build_fulfillment_request(order: Order) -> FulfillmentRequest:
    return FulfillmentRequest(
        invoice_code=order.invoice_code,
        provider_sku=order.denomination.provider_sku,
        game_slug=order.game.slug,
        game_user_id=order.game_user_id,
        game_zone_id=order.game_zone_id,
        amount=order.amount,
    )


def execute_provider_and_record(
    order_id: int,
    req: FulfillmentRequest,
    *,
    source: str,
    provider: BaseTopupProvider | None = None,
    scenario: str | None = None,
) -> FulfillmentExecutionResult:
    """
    Execute external/mock provider call outside the DB row lock, then re-lock the Order
    atomically to apply the outcome and record TransactionLog.
    """
    active_provider = provider or get_topup_provider(scenario=scenario)

    try:
        provider_result = active_provider.submit_topup(req)
    except Exception:
        provider_result = ProviderFulfillmentResult(
            outcome=FulfillmentOutcome.RETRYABLE_FAILURE,
            message="Terjadi kesalahan tak terduga saat menghubungi penyedia top up.",
            error_code="UNEXPECTED_PROVIDER_ERROR",
        )

    with transaction.atomic():
        order = (
            Order.objects.select_for_update()
            .select_related("game", "denomination")
            .filter(pk=order_id)
            .first()
        )
        if not order:
            raise FulfillmentOrderNotFoundError("Order tidak ditemukan saat mencatat hasil top up.")

        if order.fulfillment_status == "SUCCESS":
            _log_fulfillment_event(
                order,
                "FULFILLMENT_IDEMPOTENT_IGNORED",
                {
                    "message": "Hasil top up diabaikan karena order sudah berstatus SUCCESS.",
                    "source": source,
                },
            )
            return FulfillmentExecutionResult(
                order=order,
                processed=False,
                idempotent=True,
                outcome=FulfillmentOutcome.SUCCESS,
                message="Order sudah berstatus fulfillment SUCCESS.",
            )

        if provider_result.provider_ref and not order.provider_ref:
            order.provider_ref = provider_result.provider_ref

        if provider_result.outcome == FulfillmentOutcome.SUCCESS:
            order.fulfillment_status = "SUCCESS"
            order.save(update_fields=["fulfillment_status", "provider_ref", "updated_at"])
            _log_fulfillment_event(
                order,
                "FULFILLMENT_COMPLETED",
                {
                    "message": provider_result.message or "Top up berhasil diproses.",
                    "source": source,
                    "provider": active_provider.provider_name,
                    "fulfillment_status": order.fulfillment_status,
                    "provider_ref": order.provider_ref,
                },
            )
            return FulfillmentExecutionResult(
                order=order,
                processed=True,
                idempotent=False,
                outcome=FulfillmentOutcome.SUCCESS,
                message=provider_result.message or "Top up berhasil diproses.",
            )

        if provider_result.outcome == FulfillmentOutcome.PENDING:
            order.fulfillment_status = "PROCESSING"
            order.save(update_fields=["fulfillment_status", "provider_ref", "updated_at"])
            _log_fulfillment_event(
                order,
                "FULFILLMENT_PENDING",
                {
                    "message": provider_result.message or "Top up masih diproses oleh penyedia.",
                    "source": source,
                    "provider": active_provider.provider_name,
                    "fulfillment_status": order.fulfillment_status,
                    "provider_ref": order.provider_ref,
                },
            )
            return FulfillmentExecutionResult(
                order=order,
                processed=True,
                idempotent=False,
                outcome=FulfillmentOutcome.PENDING,
                message=provider_result.message or "Top up masih dalam antrean penyedia.",
            )

        # RETRYABLE_FAILURE or FAILED -> mark FAILED so admin can inspect/retry safely
        order.fulfillment_status = "FAILED"
        order.save(update_fields=["fulfillment_status", "provider_ref", "updated_at"])
        _log_fulfillment_event(
            order,
            "FULFILLMENT_FAILED",
            {
                "message": provider_result.message or "Pemrosesan top up gagal.",
                "source": source,
                "provider": active_provider.provider_name,
                "fulfillment_status": order.fulfillment_status,
                "error_code": provider_result.error_code,
                "retryable": provider_result.outcome == FulfillmentOutcome.RETRYABLE_FAILURE,
            },
        )
        return FulfillmentExecutionResult(
            order=order,
            processed=True,
            idempotent=False,
            outcome=provider_result.outcome,
            message=provider_result.message or "Pemrosesan top up gagal.",
        )


def fulfill_order(
    invoice_code: str,
    *,
    source: str,
    allow_retry: bool = False,
    provider: BaseTopupProvider | None = None,
    scenario: str | None = None,
) -> FulfillmentExecutionResult:
    """
    Safely execute or retry top-up fulfillment for a PAID order.
    Enforces payment_status == 'PAID', row-level locking, and idempotency.
    """
    normalized_code = (invoice_code or "").strip().upper()
    rejection_log: tuple[int, str, dict] | None = None
    rejection_exc: Exception | None = None
    fulfillment_req: FulfillmentRequest | None = None
    locked_order_id: int | None = None

    with transaction.atomic():
        order = (
            Order.objects.select_for_update()
            .select_related("game", "denomination")
            .filter(invoice_code=normalized_code)
            .first()
        )
        if not order:
            raise FulfillmentOrderNotFoundError(
                f"Order dengan invoice {normalized_code} tidak ditemukan."
            )

        if order.payment_status != "PAID":
            rejection_log = (
                order.pk,
                "FULFILLMENT_BLOCKED_UNPAID",
                {
                    "message": "Pemrosesan top up ditolak karena status pembayaran belum PAID.",
                    "source": source,
                    "payment_status": order.payment_status,
                },
            )
            rejection_exc = InvalidFulfillmentStateError(
                f"Top up hanya dapat diproses jika status pembayaran PAID (saat ini: {order.payment_status})."
            )
        elif order.fulfillment_status == "SUCCESS":
            _log_fulfillment_event(
                order,
                "FULFILLMENT_IDEMPOTENT_IGNORED",
                {
                    "message": "Permintaan top up duplikat diabaikan karena sudah SUCCESS.",
                    "source": source,
                    "fulfillment_status": order.fulfillment_status,
                },
            )
            return FulfillmentExecutionResult(
                order=order,
                processed=False,
                idempotent=True,
                outcome=FulfillmentOutcome.SUCCESS,
                message="Order sudah berstatus fulfillment SUCCESS; pemrosesan ulang diabaikan.",
            )
        elif order.fulfillment_status == "PROCESSING" and not allow_retry:
            _log_fulfillment_event(
                order,
                "FULFILLMENT_IDEMPOTENT_IGNORED",
                {
                    "message": "Permintaan top up ganda diabaikan karena sedang PROCESSING.",
                    "source": source,
                    "fulfillment_status": order.fulfillment_status,
                },
            )
            return FulfillmentExecutionResult(
                order=order,
                processed=False,
                idempotent=True,
                outcome=FulfillmentOutcome.PENDING,
                message="Order sedang dalam status PROCESSING; pemicuan ganda diabaikan.",
            )
        elif order.fulfillment_status == "FAILED" and not allow_retry:
            rejection_log = (
                order.pk,
                "FULFILLMENT_RETRY_REQUIRED",
                {
                    "message": "Order berstatus FAILED memerlukan aksi retry eksplisit.",
                    "source": source,
                },
            )
            rejection_exc = InvalidFulfillmentStateError(
                "Order berstatus fulfillment FAILED. Gunakan aksi retry eksplisit untuk memproses ulang."
            )
        else:
            order.fulfillment_status = "PROCESSING"
            order.save(update_fields=["fulfillment_status", "updated_at"])
            _log_fulfillment_event(
                order,
                "FULFILLMENT_STARTED",
                {
                    "message": "Memulai pengiriman top up ke penyedia.",
                    "source": source,
                    "fulfillment_status": order.fulfillment_status,
                },
            )
            locked_order_id = order.pk
            fulfillment_req = build_fulfillment_request(order)

    if rejection_log is not None and rejection_exc is not None:
        order_id, event_name, payload = rejection_log
        TransactionLog.objects.create(
            order_id=order_id,
            event=event_name,
            payload=json.dumps(payload),
        )
        raise rejection_exc

    assert locked_order_id is not None and fulfillment_req is not None
    return execute_provider_and_record(
        locked_order_id,
        fulfillment_req,
        source=source,
        provider=provider,
        scenario=scenario,
    )

