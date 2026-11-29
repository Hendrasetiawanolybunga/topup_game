from decimal import Decimal
from functools import wraps

from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.views import redirect_to_login
from django.core.paginator import Paginator
from django.db.models import Count, ProtectedError, Q, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .forms import DenominationForm, GameForm, PanelLoginForm, PaymentSimulationForm
from .fulfillment_service import (
    FulfillmentOrderNotFoundError,
    FulfillmentOutcome,
    InvalidFulfillmentStateError,
    fulfill_order,
)
from .models import Denomination, Game, Order, TransactionLog
from .services import InvalidTransitionError, OrderNotFoundError, process_payment_event


def _is_panel_admin(user):
    """Return True if the user is authenticated, active, and staff or superuser."""
    return bool(
        user
        and user.is_authenticated
        and user.is_active
        and (user.is_staff or user.is_superuser)
    )


def _get_safe_redirect_url(request, fallback_name="panel:dashboard"):
    """Validate next URL against current host to prevent open redirects."""
    next_url = request.POST.get("next") or request.GET.get("next") or ""
    if next_url and url_has_allowed_host_and_scheme(
        url=next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return next_url
    return reverse(fallback_name)


def panel_admin_required(view_func):
    """Protect custom admin views from anonymous and non-staff users."""

    @wraps(view_func)
    @never_cache
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(
                request.get_full_path(),
                login_url=reverse("panel:login"),
            )
        if not _is_panel_admin(request.user):
            return render(request, "panel/403.html", status=403)
        return view_func(request, *args, **kwargs)

    return _wrapped


@never_cache
def panel_login(request):
    """Custom login view strictly for staff/superuser accounts."""
    if _is_panel_admin(request.user):
        return redirect(_get_safe_redirect_url(request, "panel:dashboard"))

    if request.user.is_authenticated and not _is_panel_admin(request.user):
        return render(request, "panel/403.html", status=403)

    form = PanelLoginForm(request, data=request.POST or None)
    next_url = request.POST.get("next") or request.GET.get("next") or ""

    if request.method == "POST" and form.is_valid():
        user = form.get_user()
        if not (user.is_staff or user.is_superuser):
            form.add_error(
                None,
                "Akses ditolak: akun ini tidak memiliki hak akses staf atau administrator.",
            )
            return render(
                request,
                "panel/login.html",
                {"form": form, "next": next_url},
                status=403,
            )

        login(request, user)
        messages.success(request, f"Selamat datang kembali, {user.get_username()}.")
        return redirect(_get_safe_redirect_url(request, "panel:dashboard"))

    return render(
        request,
        "panel/login.html",
        {"form": form, "next": next_url},
    )


@require_POST
def panel_logout(request):
    """Log out current user and redirect to custom panel login."""
    if request.user.is_authenticated:
        logout(request)
        messages.info(request, "Anda telah keluar dari panel admin.")
    return redirect("panel:login")


@panel_admin_required
def dashboard(request):
    """Display real-time database metrics, recent orders, and transaction logs."""
    game_stats = Game.objects.aggregate(
        total=Count("id"),
        active=Count("id", filter=Q(is_active=True)),
        inactive=Count("id", filter=Q(is_active=False)),
    )
    denomination_stats = Denomination.objects.aggregate(
        total=Count("id"),
        active=Count("id", filter=Q(is_active=True)),
        inactive=Count("id", filter=Q(is_active=False)),
    )
    order_stats = Order.objects.aggregate(
        total=Count("id"),
        paid=Count("id", filter=Q(payment_status="PAID")),
        pending=Count("id", filter=Q(payment_status="PENDING")),
        failed=Count("id", filter=Q(payment_status__in=["FAILED", "EXPIRED"])),
        fulfillment_success=Count("id", filter=Q(fulfillment_status="SUCCESS")),
        fulfillment_processing=Count("id", filter=Q(fulfillment_status="PROCESSING")),
        fulfillment_failed=Count("id", filter=Q(fulfillment_status="FAILED")),
        paid_revenue=Coalesce(
            Sum("amount", filter=Q(payment_status="PAID")),
            Decimal("0.00"),
        ),
    )

    recent_orders = (
        Order.objects.select_related("game", "denomination")
        .order_by("-created_at")[:8]
    )
    recent_logs = (
        TransactionLog.objects.select_related("order", "order__game")
        .order_by("-created_at")[:8]
    )

    context = {
        "active_nav": "dashboard",
        "game_stats": game_stats,
        "denomination_stats": denomination_stats,
        "order_stats": order_stats,
        "recent_orders": recent_orders,
        "recent_logs": recent_logs,
    }
    return render(request, "panel/dashboard.html", context)


@panel_admin_required
def game_list(request):
    """List games with search, status filtering, and aggregated counts."""
    query = (request.GET.get("q") or "").strip()
    status = (request.GET.get("status") or "all").strip()

    games_qs = Game.objects.annotate(
        denomination_count=Count("denominations", distinct=True),
        active_denomination_count=Count(
            "denominations",
            filter=Q(denominations__is_active=True),
            distinct=True,
        ),
        order_count=Count("order", distinct=True),
    )

    if query:
        games_qs = games_qs.filter(
            Q(name__icontains=query)
            | Q(slug__icontains=query)
            | Q(publisher__icontains=query)
        )

    if status == "active":
        games_qs = games_qs.filter(is_active=True)
    elif status == "inactive":
        games_qs = games_qs.filter(is_active=False)
    else:
        status = "all"

    games_qs = games_qs.order_by("name")
    paginator = Paginator(games_qs, 15)
    page_obj = paginator.get_page(request.GET.get("page"))

    context = {
        "active_nav": "games",
        "page_obj": page_obj,
        "query": query,
        "status": status,
    }
    return render(request, "panel/games/list.html", context)


@panel_admin_required
def game_create(request):
    """Create a new Game record."""
    form = GameForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        game = form.save()
        messages.success(request, f'Game "{game.name}" berhasil ditambahkan.')
        return redirect("panel:game_list")

    return render(
        request,
        "panel/games/form.html",
        {
            "active_nav": "games",
            "form": form,
            "is_edit": False,
            "page_title": "Tambah Game Baru",
        },
    )


@panel_admin_required
def game_edit(request, pk):
    """Edit an existing Game record."""
    game = get_object_or_404(Game, pk=pk)
    form = GameForm(request.POST or None, instance=game)
    if request.method == "POST" and form.is_valid():
        updated_game = form.save()
        messages.success(request, f'Game "{updated_game.name}" berhasil diperbarui.')
        return redirect("panel:game_list")

    return render(
        request,
        "panel/games/form.html",
        {
            "active_nav": "games",
            "form": form,
            "game": game,
            "is_edit": True,
            "page_title": f"Edit Game: {game.name}",
        },
    )


@panel_admin_required
@require_POST
def game_toggle_active(request, pk):
    """Toggle Game.is_active safely via POST."""
    game = get_object_or_404(Game, pk=pk)
    game.is_active = not game.is_active
    game.save(update_fields=["is_active"])
    status_label = "diaktifkan" if game.is_active else "dinonaktifkan"
    messages.success(request, f'Game "{game.name}" berhasil {status_label}.')
    return redirect(_get_safe_redirect_url(request, "panel:game_list"))


@panel_admin_required
@require_POST
def game_delete(request, pk):
    """Delete a Game or handle ProtectedError gracefully when Orders reference it."""
    game = get_object_or_404(Game, pk=pk)
    game_name = game.name
    try:
        game.delete()
    except ProtectedError:
        messages.error(
            request,
            f'Game "{game_name}" tidak dapat dihapus karena masih terhubung dengan data order. '
            "Silakan nonaktifkan status aktif (is_active) sebagai gantinya.",
        )
    else:
        messages.success(request, f'Game "{game_name}" berhasil dihapus.')

    return redirect(_get_safe_redirect_url(request, "panel:game_list"))


@panel_admin_required
def denomination_list(request):
    """List denominations with select_related('game'), game filter, status, and search."""
    query = (request.GET.get("q") or "").strip()
    game_id = (request.GET.get("game") or "").strip()
    status = (request.GET.get("status") or "all").strip()

    denominations_qs = Denomination.objects.select_related("game").annotate(
        order_count=Count("order", distinct=True)
    )

    selected_game = None
    if game_id.isdigit():
        selected_game = Game.objects.filter(pk=int(game_id)).first()
        if selected_game:
            denominations_qs = denominations_qs.filter(game_id=selected_game.pk)

    if query:
        denominations_qs = denominations_qs.filter(
            Q(name__icontains=query)
            | Q(provider_sku__icontains=query)
            | Q(game__name__icontains=query)
        )

    if status == "active":
        denominations_qs = denominations_qs.filter(is_active=True)
    elif status == "inactive":
        denominations_qs = denominations_qs.filter(is_active=False)
    else:
        status = "all"

    denominations_qs = denominations_qs.order_by("game__name", "price", "name")
    paginator = Paginator(denominations_qs, 20)
    page_obj = paginator.get_page(request.GET.get("page"))

    context = {
        "active_nav": "denominations",
        "page_obj": page_obj,
        "games": Game.objects.order_by("name"),
        "selected_game": selected_game,
        "game_id": str(selected_game.pk) if selected_game else "",
        "query": query,
        "status": status,
    }
    return render(request, "panel/denominations/list.html", context)


@panel_admin_required
def denomination_create(request):
    """Create a new Denomination record, optionally pre-selecting a game."""
    initial = {}
    preselect_game_id = (request.GET.get("game") or "").strip()
    if preselect_game_id.isdigit():
        game_obj = Game.objects.filter(pk=int(preselect_game_id)).first()
        if game_obj:
            initial["game"] = game_obj

    form = DenominationForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        denom = form.save()
        messages.success(
            request,
            f'Nominal "{denom.name}" untuk {denom.game.name} berhasil ditambahkan.',
        )
        return redirect(_get_safe_redirect_url(request, "panel:denomination_list"))

    return render(
        request,
        "panel/denominations/form.html",
        {
            "active_nav": "denominations",
            "form": form,
            "is_edit": False,
            "next": request.POST.get("next") or request.GET.get("next") or "",
            "page_title": "Tambah Nominal Baru",
        },
    )


@panel_admin_required
def denomination_edit(request, pk):
    """Edit an existing Denomination record."""
    denom = get_object_or_404(Denomination.objects.select_related("game"), pk=pk)
    form = DenominationForm(request.POST or None, instance=denom)
    if request.method == "POST" and form.is_valid():
        updated_denom = form.save()
        messages.success(
            request,
            f'Nominal "{updated_denom.name}" ({updated_denom.game.name}) berhasil diperbarui.',
        )
        return redirect(_get_safe_redirect_url(request, "panel:denomination_list"))

    return render(
        request,
        "panel/denominations/form.html",
        {
            "active_nav": "denominations",
            "form": form,
            "denomination": denom,
            "is_edit": True,
            "next": request.POST.get("next") or request.GET.get("next") or "",
            "page_title": f"Edit Nominal: {denom.name}",
        },
    )


@panel_admin_required
@require_POST
def denomination_toggle_active(request, pk):
    """Toggle Denomination.is_active safely via POST."""
    denom = get_object_or_404(Denomination.objects.select_related("game"), pk=pk)
    denom.is_active = not denom.is_active
    denom.save(update_fields=["is_active"])
    status_label = "diaktifkan" if denom.is_active else "dinonaktifkan"
    messages.success(
        request,
        f'Nominal "{denom.name}" ({denom.game.name}) berhasil {status_label}.',
    )
    return redirect(_get_safe_redirect_url(request, "panel:denomination_list"))


@panel_admin_required
@require_POST
def denomination_delete(request, pk):
    """Delete a Denomination or handle ProtectedError gracefully when Orders reference it."""
    denom = get_object_or_404(Denomination.objects.select_related("game"), pk=pk)
    denom_label = f"{denom.name} ({denom.game.name})"
    try:
        denom.delete()
    except ProtectedError:
        messages.error(
            request,
            f'Nominal "{denom_label}" tidak dapat dihapus karena sudah direferensikan oleh order. '
            "Silakan nonaktifkan status aktif (is_active) sebagai gantinya.",
        )
    else:
        messages.success(request, f'Nominal "{denom_label}" berhasil dihapus.')

    return redirect(_get_safe_redirect_url(request, "panel:denomination_list"))


@panel_admin_required
def order_list(request):
    """Read-only monitoring list for Orders."""
    query = (request.GET.get("q") or "").strip()
    payment_status = (request.GET.get("payment_status") or "").strip()
    fulfillment_status = (request.GET.get("fulfillment_status") or "").strip()

    orders_qs = Order.objects.select_related("game", "denomination").order_by("-created_at")

    if query:
        orders_qs = orders_qs.filter(
            Q(invoice_code__icontains=query)
            | Q(game_user_id__icontains=query)
            | Q(provider_ref__icontains=query)
            | Q(game__name__icontains=query)
        )

    valid_payment_statuses = {choice[0] for choice in Order.PAYMENT_STATUS_CHOICES}
    if payment_status in valid_payment_statuses:
        orders_qs = orders_qs.filter(payment_status=payment_status)
    else:
        payment_status = ""

    valid_fulfillment_statuses = {choice[0] for choice in Order.FULFILLMENT_STATUS_CHOICES}
    if fulfillment_status in valid_fulfillment_statuses:
        orders_qs = orders_qs.filter(fulfillment_status=fulfillment_status)
    else:
        fulfillment_status = ""

    paginator = Paginator(orders_qs, 20)
    page_obj = paginator.get_page(request.GET.get("page"))

    context = {
        "active_nav": "orders",
        "page_obj": page_obj,
        "query": query,
        "payment_status": payment_status,
        "fulfillment_status": fulfillment_status,
        "payment_choices": Order.PAYMENT_STATUS_CHOICES,
        "fulfillment_choices": Order.FULFILLMENT_STATUS_CHOICES,
    }
    return render(request, "panel/orders/list.html", context)


@panel_admin_required
def order_detail(request, pk):
    """Order detail view including TransactionLog entries and simulation controls."""
    order = get_object_or_404(
        Order.objects.select_related("game", "denomination"),
        pk=pk,
    )
    logs = order.logs.order_by("-created_at")
    return render(
        request,
        "panel/orders/detail.html",
        {
            "active_nav": "orders",
            "order": order,
            "logs": logs,
        },
    )


@panel_admin_required
@require_POST
def order_simulate_payment(request, pk):
    """Allow authorized staff/superusers to trigger payment state simulation on an Order."""
    order = get_object_or_404(Order, pk=pk)
    form = PaymentSimulationForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Status simulasi yang dikirim tidak valid.")
        return redirect("panel:order_detail", pk=order.pk)

    try:
        result = process_payment_event(
            order.invoice_code,
            form.cleaned_data["status"],
            source=f"panel_admin:{request.user.get_username()}",
            provider_ref=form.cleaned_data["provider_ref"],
            simulate_fulfillment=True,
        )
    except (OrderNotFoundError, InvalidTransitionError) as exc:
        messages.error(request, str(exc))
        return redirect("panel:order_detail", pk=order.pk)

    if result.idempotent:
        messages.info(request, result.message)
    else:
        messages.success(request, result.message)
    return redirect("panel:order_detail", pk=order.pk)


@panel_admin_required
@require_POST
def order_retry_fulfillment(request, pk):
    """Trigger or retry top-up fulfillment for a PAID order via fulfillment_service."""
    order = get_object_or_404(Order, pk=pk)

    try:
        result = fulfill_order(
            order.invoice_code,
            source=f"panel_retry:{request.user.get_username()}",
            allow_retry=True,
        )
    except (FulfillmentOrderNotFoundError, InvalidFulfillmentStateError) as exc:
        messages.error(request, str(exc))
        return redirect("panel:order_detail", pk=order.pk)

    if result.idempotent:
        messages.info(request, result.message)
    elif result.outcome == FulfillmentOutcome.SUCCESS:
        messages.success(request, result.message)
    elif result.outcome == FulfillmentOutcome.PENDING:
        messages.info(request, result.message)
    else:
        messages.error(request, result.message)

    return redirect("panel:order_detail", pk=order.pk)

