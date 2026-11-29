from django.urls import path

from . import panel_views

app_name = "panel"

urlpatterns = [
    path("login/", panel_views.panel_login, name="login"),
    path("logout/", panel_views.panel_logout, name="logout"),
    path("", panel_views.dashboard, name="dashboard"),
    # Games CRUD
    path("games/", panel_views.game_list, name="game_list"),
    path("games/create/", panel_views.game_create, name="game_create"),
    path("games/<int:pk>/edit/", panel_views.game_edit, name="game_edit"),
    path("games/<int:pk>/toggle/", panel_views.game_toggle_active, name="game_toggle_active"),
    path("games/<int:pk>/delete/", panel_views.game_delete, name="game_delete"),
    # Denominations CRUD
    path("denominations/", panel_views.denomination_list, name="denomination_list"),
    path("denominations/create/", panel_views.denomination_create, name="denomination_create"),
    path("denominations/<int:pk>/edit/", panel_views.denomination_edit, name="denomination_edit"),
    path(
        "denominations/<int:pk>/toggle/",
        panel_views.denomination_toggle_active,
        name="denomination_toggle_active",
    ),
    path("denominations/<int:pk>/delete/", panel_views.denomination_delete, name="denomination_delete"),
    # Orders & TransactionLog Monitoring
    path("orders/", panel_views.order_list, name="order_list"),
    path("orders/<int:pk>/", panel_views.order_detail, name="order_detail"),
    path("orders/<int:pk>/simulate/", panel_views.order_simulate_payment, name="order_simulate_payment"),
    path("orders/<int:pk>/fulfill/", panel_views.order_retry_fulfillment, name="order_retry_fulfillment"),
]

