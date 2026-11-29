import json
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Min, Q
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .forms import CheckoutForm, InvoiceLookupForm, PaymentSimulationForm
from .models import Denomination, Game, Order, TransactionLog
from .services import (
    AmountMismatchError,
    InvalidTransitionError,
    OrderNotFoundError,
    process_payment_event,
    verify_webhook_signature,
)

_SENSITIVE_KEYS = {
    "token",
    "secret",
    "api_key",
    "apikey",
    "password",
    "signature",
    "authorization",
    "auth",
    "private_key",
    "headers",
}
_SAFE_PUBLIC_LOG_KEYS = {
    "message",
    "status",
    "payment_status",
    "fulfillment_status",
    "amount",
    "provider_ref",
    "note",
}


def _sanitize_log_payload(payload_raw):
    """Return a safe, human-readable public summary from TransactionLog.payload."""
    if not payload_raw:
        return ""
    stripped = payload_raw.strip()
    try:
        parsed = json.loads(stripped)
    except (ValueError, TypeError):
        lowered = stripped.lower()
        if any(sensitive in lowered for sensitive in _SENSITIVE_KEYS):
            return "Pembaruan status transaksi tercatat."
        return stripped[:240]

    if isinstance(parsed, dict):
        if "message" in parsed and isinstance(parsed["message"], str):
            return parsed["message"]
        safe_parts = []
        for key, value in parsed.items():
            key_lower = str(key).lower()
            if key_lower in _SAFE_PUBLIC_LOG_KEYS and not any(
                sensitive in key_lower for sensitive in _SENSITIVE_KEYS
            ):
                safe_parts.append(f"{key}: {value}")
        if safe_parts:
            return " | ".join(safe_parts)
        return "Pembaruan status transaksi tercatat."

    return "Pembaruan status transaksi tercatat."


def game_catalog(request):
    """Public catalog showing active games with search and starting price."""
    query = (request.GET.get("q") or "").strip()

    games_qs = Game.objects.filter(is_active=True).annotate(
        active_denomination_count=Count(
            "denominations",
            filter=Q(denominations__is_active=True),
        ),
        min_price=Min(
            "denominations__price",
            filter=Q(denominations__is_active=True),
        ),
    )

    if query:
        games_qs = games_qs.filter(
            Q(name__icontains=query) | Q(publisher__icontains=query)
        )

    games = games_qs.order_by("name")

    return render(
        request,
        "store/catalog.html",
        {
            "active_nav": "catalog",
            "games": games,
            "query": query,
        },
    )


def game_checkout(request, slug):
    """Display active game denominations and process server-validated order checkout."""
    game = get_object_or_404(Game, slug=slug, is_active=True)
    denominations = list(
        Denomination.objects.filter(game=game, is_active=True).order_by("price", "name")
    )

    form = CheckoutForm(request.POST or None, game=game)

    if request.method == "POST" and form.is_valid():
        selected_denom = form.cleaned_data["denomination"]

        with transaction.atomic():
            active_game = Game.objects.filter(pk=game.pk, is_active=True).first()
            active_denom = Denomination.objects.filter(
                pk=selected_denom.pk,
                game_id=game.pk,
                is_active=True,
            ).first()

            if not active_game or not active_denom:
                form.add_error(
                    None,
                    "Game atau nominal yang dipilih sudah tidak tersedia. Silakan muat ulang halaman.",
                )
            else:
                # amount and invoice_code are derived server-side in Order.save()
                order = Order.objects.create(
                    game=active_game,
                    denomination=active_denom,
                    game_user_id=form.cleaned_data["game_user_id"],
                    game_zone_id=form.cleaned_data["game_zone_id"],
                    buyer_contact=form.cleaned_data["buyer_contact"],
                )
                TransactionLog.objects.create(
                    order=order,
                    event="ORDER_CREATED",
                    payload=json.dumps(
                        {
                            "message": "Pesanan berhasil dibuat dan menunggu pembayaran.",
                            "payment_status": order.payment_status,
                            "fulfillment_status": order.fulfillment_status,
                            "amount": str(order.amount),
                        }
                    ),
                )
                return redirect("store:invoice_detail", invoice_code=order.invoice_code)

    selected_denom_id = None
    if form.is_bound:
        selected_denom_id = str(form.data.get("denomination") or "")

    return render(
        request,
        "store/checkout.html",
        {
            "active_nav": "catalog",
            "game": game,
            "denominations": denominations,
            "form": form,
            "selected_denom_id": selected_denom_id,
        },
    )


def invoice_lookup(request):
    """Search page for looking up an invoice by invoice_code."""
    if request.method == "POST":
        form = InvoiceLookupForm(request.POST)
        if form.is_valid():
            return redirect(
                "store:invoice_detail",
                invoice_code=form.cleaned_data["invoice_code"],
            )
    elif "invoice_code" in request.GET:
        form = InvoiceLookupForm(request.GET)
        if form.is_valid():
            return redirect(
                "store:invoice_detail",
                invoice_code=form.cleaned_data["invoice_code"],
            )
    else:
        form = InvoiceLookupForm()

    return render(
        request,
        "store/invoice_lookup.html",
        {
            "active_nav": "invoice",
            "form": form,
        },
    )


def invoice_detail(request, invoice_code):
    """Display order summary and sanitized TransactionLog history for an invoice_code."""
    normalized_code = (invoice_code or "").strip().upper()
    lookup_form = InvoiceLookupForm(initial={"invoice_code": normalized_code})

    if not normalized_code:
        return render(
            request,
            "store/invoice_detail.html",
            {
                "active_nav": "invoice",
                "not_found": True,
                "searched_code": "",
                "lookup_form": InvoiceLookupForm(),
            },
            status=404,
        )

    order = (
        Order.objects.select_related("game", "denomination")
        .filter(invoice_code=normalized_code)
        .first()
    )
    if not order:
        return render(
            request,
            "store/invoice_detail.html",
            {
                "active_nav": "invoice",
                "not_found": True,
                "searched_code": normalized_code,
                "lookup_form": lookup_form,
            },
            status=404,
        )

    public_logs = [
        {
            "event": log.event,
            "created_at": log.created_at,
            "summary": _sanitize_log_payload(log.payload),
        }
        for log in order.logs.order_by("-created_at")
    ]

    return render(
        request,
        "store/invoice_detail.html",
        {
            "active_nav": "invoice",
            "not_found": False,
            "order": order,
            "public_logs": public_logs,
            "lookup_form": lookup_form,
            "allow_simulation": getattr(settings, "ALLOW_PAYMENT_SIMULATION", False),
        },
    )


@require_POST
def simulate_invoice_payment(request, invoice_code):
    """CSRF-protected endpoint to simulate payment outcome (PAID/FAILED/EXPIRED) in demo/test mode."""
    if not getattr(settings, "ALLOW_PAYMENT_SIMULATION", False):
        return HttpResponseForbidden("Simulasi pembayaran dinonaktifkan.")

    normalized_code = (invoice_code or "").strip().upper()
    form = PaymentSimulationForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Permintaan simulasi pembayaran tidak valid.")
        return redirect("store:invoice_detail", invoice_code=normalized_code)

    try:
        result = process_payment_event(
            normalized_code,
            form.cleaned_data["status"],
            source="storefront_simulation",
            provider_ref=form.cleaned_data["provider_ref"],
            simulate_fulfillment=True,
        )
    except OrderNotFoundError:
        return render(
            request,
            "store/invoice_detail.html",
            {
                "active_nav": "invoice",
                "not_found": True,
                "searched_code": normalized_code,
                "lookup_form": InvoiceLookupForm(initial={"invoice_code": normalized_code}),
            },
            status=404,
        )
    except InvalidTransitionError as exc:
        messages.error(request, str(exc))
        return redirect("store:invoice_detail", invoice_code=normalized_code)

    if result.idempotent:
        messages.info(request, result.message)
    else:
        messages.success(request, result.message)
    return redirect("store:invoice_detail", invoice_code=result.order.invoice_code)


@csrf_exempt
@require_POST
def payment_webhook(request):
    """
    Machine-to-machine payment webhook verified via HMAC-SHA256 signature header
    (X-Webhook-Signature) using settings.PAYMENT_WEBHOOK_SECRET.
    """
    secret = getattr(settings, "PAYMENT_WEBHOOK_SECRET", "")
    provided_signature = request.headers.get("X-Webhook-Signature", "")

    if not verify_webhook_signature(request.body, provided_signature, secret):
        return JsonResponse(
            {"ok": False, "error": "Invalid or missing webhook signature."},
            status=401,
        )

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return JsonResponse({"ok": False, "error": "Invalid JSON payload."}, status=400)

    if not isinstance(payload, dict):
        return JsonResponse({"ok": False, "error": "Payload must be a JSON object."}, status=400)

    invoice_code = str(payload.get("invoice_code") or "").strip().upper()
    status_value = str(payload.get("status") or "").strip().upper()
    provider_ref = str(payload.get("provider_ref") or "").strip()

    if not invoice_code or not status_value:
        return JsonResponse(
            {"ok": False, "error": "Fields 'invoice_code' and 'status' are required."},
            status=400,
        )

    expected_amount = None
    if "amount" in payload and payload["amount"] is not None:
        try:
            expected_amount = Decimal(str(payload["amount"]))
        except (InvalidOperation, ValueError):
            return JsonResponse({"ok": False, "error": "Invalid 'amount' format."}, status=400)

    try:
        result = process_payment_event(
            invoice_code,
            status_value,
            source="payment_webhook",
            provider_ref=provider_ref,
            expected_amount=expected_amount,
            simulate_fulfillment=True,
        )
    except OrderNotFoundError:
        return JsonResponse({"ok": False, "error": "Order not found."}, status=404)
    except AmountMismatchError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    except InvalidTransitionError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=409)

    return JsonResponse(
        {
            "ok": True,
            "invoice_code": result.order.invoice_code,
            "payment_status": result.order.payment_status,
            "fulfillment_status": result.order.fulfillment_status,
            "provider_ref": result.order.provider_ref,
            "idempotent": result.idempotent,
            "message": result.message,
        },
        status=200,
    )
