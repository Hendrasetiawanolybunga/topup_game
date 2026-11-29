from django.urls import path

from . import views

app_name = "store"

urlpatterns = [
    path("", views.game_catalog, name="catalog"),
    path("game/<slug:slug>/", views.game_checkout, name="game_checkout"),
    path("invoice/", views.invoice_lookup, name="invoice_lookup"),
    path("invoice/<str:invoice_code>/", views.invoice_detail, name="invoice_detail"),
    path(
        "invoice/<str:invoice_code>/simulate/",
        views.simulate_invoice_payment,
        name="simulate_payment",
    ),
    path("webhooks/payment/", views.payment_webhook, name="payment_webhook"),
]

