from decimal import Decimal
import hashlib
import hmac
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
import requests

from .fulfillment_service import (
    FulfillmentOutcome,
    HttpTopupProvider,
    InvalidFulfillmentStateError,
    MockTopupProvider,
    fulfill_order,
)
from .models import Denomination, Game, Order, TransactionLog

User = get_user_model()


class CustomAdminPanelTests(TestCase):
    def setUp(self):
        self.staff_user = User.objects.create_user(
            username="adminstaff",
            password="StrongPassword123!",
            is_staff=True,
        )
        self.regular_user = User.objects.create_user(
            username="regularbuyer",
            password="StrongPassword123!",
            is_staff=False,
            is_superuser=False,
        )

        self.game_ml = Game.objects.create(
            name="Mobile Legends",
            slug="mobile-legends",
            publisher="Moonton",
            requires_zone_id=True,
            is_active=True,
        )
        self.game_val = Game.objects.create(
            name="Valorant",
            slug="valorant",
            publisher="Riot Games",
            requires_zone_id=False,
            is_active=False,
        )

        self.denom_ml_86 = Denomination.objects.create(
            game=self.game_ml,
            name="86 Diamonds",
            provider_sku="ML86",
            price=Decimal("20000.00"),
            is_active=True,
        )
        self.denom_val_125 = Denomination.objects.create(
            game=self.game_val,
            name="125 VP",
            provider_sku="VAL125",
            price=Decimal("15000.00"),
            is_active=True,
        )

    def test_anonymous_user_redirected_to_custom_login(self):
        protected_urls = [
            reverse("panel:dashboard"),
            reverse("panel:game_list"),
            reverse("panel:denomination_list"),
            reverse("panel:order_list"),
        ]
        login_url = reverse("panel:login")
        for url in protected_urls:
            response = self.client.get(url)
            self.assertRedirects(response, f"{login_url}?next={url}")

    def test_non_staff_authenticated_user_gets_403(self):
        self.client.force_login(self.regular_user)
        for url in [
            reverse("panel:dashboard"),
            reverse("panel:game_list"),
            reverse("panel:denomination_list"),
            reverse("panel:order_list"),
            reverse("panel:login"),
        ]:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 403)

    def test_non_staff_login_rejected_with_403(self):
        response = self.client.post(
            reverse("panel:login"),
            {"username": "regularbuyer", "password": "StrongPassword123!"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_staff_login_and_safe_next_redirect(self):
        target = reverse("panel:game_list")
        response = self.client.post(
            reverse("panel:login"),
            {
                "username": "adminstaff",
                "password": "StrongPassword123!",
                "next": target,
            },
        )
        self.assertRedirects(response, target)

    def test_unsafe_external_next_ignored_on_login(self):
        response = self.client.post(
            reverse("panel:login"),
            {
                "username": "adminstaff",
                "password": "StrongPassword123!",
                "next": "https://evil.example.com/phish",
            },
        )
        self.assertRedirects(response, reverse("panel:dashboard"))

    def test_logout_requires_post(self):
        self.client.force_login(self.staff_user)
        get_resp = self.client.get(reverse("panel:logout"))
        self.assertEqual(get_resp.status_code, 405)

        post_resp = self.client.post(reverse("panel:logout"))
        self.assertRedirects(post_resp, reverse("panel:login"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_dashboard_metrics_and_recent_data(self):
        order = Order.objects.create(
            game=self.game_ml,
            denomination=self.denom_ml_86,
            game_user_id="12345678",
            game_zone_id="1234",
            amount=Decimal("20000.00"),
            payment_status="PAID",
            fulfillment_status="SUCCESS",
        )
        TransactionLog.objects.create(
            order=order,
            event="PAYMENT_CONFIRMED",
            payload='{"status":"paid"}',
        )

        self.client.force_login(self.staff_user)
        response = self.client.get(reverse("panel:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["game_stats"]["total"], 2)
        self.assertEqual(response.context["game_stats"]["active"], 1)
        self.assertEqual(response.context["denomination_stats"]["total"], 2)
        self.assertEqual(response.context["order_stats"]["total"], 1)
        self.assertEqual(response.context["order_stats"]["paid_revenue"], Decimal("20000.00"))
        self.assertContains(response, order.invoice_code)
        self.assertContains(response, "PAYMENT_CONFIRMED")

    def test_game_create_auto_slug_edit_and_toggle(self):
        self.client.force_login(self.staff_user)
        create_resp = self.client.post(
            reverse("panel:game_create"),
            {
                "name": "Free Fire MAX",
                "slug": "",
                "publisher": "Garena",
                "requires_zone_id": False,
                "is_active": True,
            },
        )
        self.assertRedirects(create_resp, reverse("panel:game_list"))
        created = Game.objects.get(slug="free-fire-max")
        self.assertEqual(created.name, "Free Fire MAX")

        edit_resp = self.client.post(
            reverse("panel:game_edit", args=[created.pk]),
            {
                "name": "Free Fire",
                "slug": "free-fire",
                "publisher": "Garena",
                "requires_zone_id": False,
                "is_active": True,
            },
        )
        self.assertRedirects(edit_resp, reverse("panel:game_list"))
        created.refresh_from_db()
        self.assertEqual(created.slug, "free-fire")

        toggle_resp = self.client.post(reverse("panel:game_toggle_active", args=[created.pk]))
        self.assertRedirects(toggle_resp, reverse("panel:game_list"))
        created.refresh_from_db()
        self.assertFalse(created.is_active)

    def test_game_delete_success_and_protected_error(self):
        self.client.force_login(self.staff_user)

        # Delete unused game succeeds
        unused = Game.objects.create(name="Genshin Impact", slug="genshin-impact")
        del_ok = self.client.post(reverse("panel:game_delete", args=[unused.pk]))
        self.assertRedirects(del_ok, reverse("panel:game_list"))
        self.assertFalse(Game.objects.filter(pk=unused.pk).exists())

        # Create an Order referencing self.game_ml -> deletion triggers ProtectedError
        Order.objects.create(
            game=self.game_ml,
            denomination=self.denom_ml_86,
            game_user_id="98765432",
            game_zone_id="2211",
        )
        del_protected = self.client.post(
            reverse("panel:game_delete", args=[self.game_ml.pk]),
            follow=True,
        )
        self.assertEqual(del_protected.status_code, 200)
        self.assertTrue(Game.objects.filter(pk=self.game_ml.pk).exists())
        self.assertContains(del_protected, "tidak dapat dihapus")

    def test_denomination_crud_validation_and_protected_error(self):
        self.client.force_login(self.staff_user)

        # Validation rejects price <= 0
        invalid_resp = self.client.post(
            reverse("panel:denomination_create"),
            {
                "game": self.game_ml.pk,
                "name": "Invalid Pack",
                "provider_sku": "INV0",
                "price": "0",
                "is_active": True,
            },
        )
        self.assertEqual(invalid_resp.status_code, 200)
        self.assertFormError(invalid_resp.context["form"], "price", "Harga harus lebih besar dari 0.")

        # Valid create
        create_resp = self.client.post(
            reverse("panel:denomination_create"),
            {
                "game": self.game_ml.pk,
                "name": "172 Diamonds",
                "provider_sku": "ML172",
                "price": "40000.00",
                "is_active": True,
            },
        )
        self.assertRedirects(create_resp, reverse("panel:denomination_list"))
        new_denom = Denomination.objects.get(provider_sku="ML172")

        # Filter by game
        list_resp = self.client.get(reverse("panel:denomination_list"), {"game": self.game_ml.pk})
        self.assertContains(list_resp, "172 Diamonds")
        self.assertNotContains(list_resp, "125 VP")

        # Edit
        edit_resp = self.client.post(
            reverse("panel:denomination_edit", args=[new_denom.pk]),
            {
                "game": self.game_ml.pk,
                "name": "172 Diamonds Promo",
                "provider_sku": "ML172P",
                "price": "38500.00",
                "is_active": True,
            },
        )
        self.assertRedirects(edit_resp, reverse("panel:denomination_list"))
        new_denom.refresh_from_db()
        self.assertEqual(new_denom.provider_sku, "ML172P")

        # Delete unused denomination succeeds
        del_ok = self.client.post(reverse("panel:denomination_delete", args=[new_denom.pk]))
        self.assertRedirects(del_ok, reverse("panel:denomination_list"))
        self.assertFalse(Denomination.objects.filter(pk=new_denom.pk).exists())

        # ProtectedError on denomination referenced by Order
        Order.objects.create(
            game=self.game_ml,
            denomination=self.denom_ml_86,
            game_user_id="11223344",
            game_zone_id="1001",
        )
        del_protected = self.client.post(
            reverse("panel:denomination_delete", args=[self.denom_ml_86.pk]),
            follow=True,
        )
        self.assertEqual(del_protected.status_code, 200)
        self.assertTrue(Denomination.objects.filter(pk=self.denom_ml_86.pk).exists())
        self.assertContains(del_protected, "tidak dapat dihapus")

    def test_denomination_toggle_and_order_monitoring_views(self):
        self.client.force_login(self.staff_user)

        toggle_resp = self.client.post(
            reverse("panel:denomination_toggle_active", args=[self.denom_ml_86.pk])
        )
        self.assertRedirects(toggle_resp, reverse("panel:denomination_list"))
        self.denom_ml_86.refresh_from_db()
        self.assertFalse(self.denom_ml_86.is_active)

        order = Order.objects.create(
            game=self.game_ml,
            denomination=self.denom_ml_86,
            game_user_id="55667788",
            game_zone_id="4321",
            payment_status="PENDING",
            fulfillment_status="WAITING_PAYMENT",
        )
        TransactionLog.objects.create(
            order=order,
            event="ORDER_CREATED",
            payload="created via test",
        )

        orders_resp = self.client.get(
            reverse("panel:order_list"),
            {"q": order.invoice_code, "payment_status": "PENDING"},
        )
        self.assertEqual(orders_resp.status_code, 200)
        self.assertContains(orders_resp, order.invoice_code)

        detail_resp = self.client.get(reverse("panel:order_detail", args=[order.pk]))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, "ORDER_CREATED")
        self.assertContains(detail_resp, "created via test")


class PublicStorefrontTests(TestCase):
    def setUp(self):
        self.active_game_zone = Game.objects.create(
            name="Mobile Legends",
            slug="mobile-legends",
            publisher="Moonton",
            requires_zone_id=True,
            is_active=True,
        )
        self.active_game_no_zone = Game.objects.create(
            name="Free Fire",
            slug="free-fire",
            publisher="Garena",
            requires_zone_id=False,
            is_active=True,
        )
        self.inactive_game = Game.objects.create(
            name="Archived Game",
            slug="archived-game",
            publisher="Old Studio",
            requires_zone_id=False,
            is_active=False,
        )

        self.ml_denom_small = Denomination.objects.create(
            game=self.active_game_zone,
            name="86 Diamonds",
            provider_sku="ML86",
            price=Decimal("20000.00"),
            is_active=True,
        )
        self.ml_denom_large = Denomination.objects.create(
            game=self.active_game_zone,
            name="172 Diamonds",
            provider_sku="ML172",
            price=Decimal("39000.00"),
            is_active=True,
        )
        self.ml_denom_inactive = Denomination.objects.create(
            game=self.active_game_zone,
            name="999 Diamonds Promo",
            provider_sku="ML999_OFF",
            price=Decimal("150000.00"),
            is_active=False,
        )
        self.ff_denom = Denomination.objects.create(
            game=self.active_game_no_zone,
            name="140 Diamonds",
            provider_sku="FF140",
            price=Decimal("19500.00"),
            is_active=True,
        )

    def test_catalog_shows_only_active_games_and_supports_search(self):
        resp = self.client.get(reverse("store:catalog"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Mobile Legends")
        self.assertContains(resp, "Free Fire")
        self.assertNotContains(resp, "Archived Game")

        search_resp = self.client.get(reverse("store:catalog"), {"q": "Moonton"})
        self.assertEqual(search_resp.status_code, 200)
        self.assertContains(search_resp, "Mobile Legends")
        self.assertNotContains(search_resp, "Free Fire")

    def test_checkout_page_404_for_inactive_or_unknown_game(self):
        inactive_resp = self.client.get(
            reverse("store:game_checkout", args=[self.inactive_game.slug])
        )
        self.assertEqual(inactive_resp.status_code, 404)

        missing_resp = self.client.get(
            reverse("store:game_checkout", args=["tidak-ada"])
        )
        self.assertEqual(missing_resp.status_code, 404)

    def test_checkout_page_lists_only_active_denominations(self):
        resp = self.client.get(
            reverse("store:game_checkout", args=[self.active_game_zone.slug])
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "86 Diamonds")
        self.assertContains(resp, "172 Diamonds")
        self.assertNotContains(resp, "999 Diamonds Promo")

    def test_checkout_validates_zone_id_requirement(self):
        # Missing zone_id on game with requires_zone_id=True -> rejected
        resp_missing_zone = self.client.post(
            reverse("store:game_checkout", args=[self.active_game_zone.slug]),
            {
                "denomination": self.ml_denom_small.pk,
                "game_user_id": "123456789",
                "game_zone_id": "",
                "buyer_contact": "08123456789",
            },
        )
        self.assertEqual(resp_missing_zone.status_code, 200)
        self.assertFormError(
            resp_missing_zone.context["form"],
            "game_zone_id",
            "Zone / Server ID wajib diisi untuk game Mobile Legends.",
        )
        self.assertEqual(Order.objects.count(), 0)

        # Empty zone_id on game with requires_zone_id=False -> allowed
        resp_ok = self.client.post(
            reverse("store:game_checkout", args=[self.active_game_no_zone.slug]),
            {
                "denomination": self.ff_denom.pk,
                "game_user_id": "5544332211",
                "game_zone_id": "",
                "buyer_contact": "",
            },
        )
        self.assertEqual(resp_ok.status_code, 302)
        self.assertEqual(Order.objects.count(), 1)

    def test_checkout_rejects_inactive_or_other_game_denomination(self):
        # Inactive denomination of same game
        resp_inactive = self.client.post(
            reverse("store:game_checkout", args=[self.active_game_zone.slug]),
            {
                "denomination": self.ml_denom_inactive.pk,
                "game_user_id": "12345678",
                "game_zone_id": "1234",
            },
        )
        self.assertEqual(resp_inactive.status_code, 200)
        self.assertTrue(resp_inactive.context["form"].errors)
        self.assertEqual(Order.objects.count(), 0)

        # Active denomination belonging to a DIFFERENT game
        resp_foreign = self.client.post(
            reverse("store:game_checkout", args=[self.active_game_zone.slug]),
            {
                "denomination": self.ff_denom.pk,
                "game_user_id": "12345678",
                "game_zone_id": "1234",
            },
        )
        self.assertEqual(resp_foreign.status_code, 200)
        self.assertTrue(resp_foreign.context["form"].errors)
        self.assertEqual(Order.objects.count(), 0)

    def test_checkout_creates_order_server_price_log_and_prg_redirect(self):
        # Tampered amount in POST must be ignored by server
        resp = self.client.post(
            reverse("store:game_checkout", args=[self.active_game_zone.slug]),
            {
                "denomination": self.ml_denom_large.pk,
                "game_user_id": "88776655",
                "game_zone_id": "2024",
                "buyer_contact": "buyer@example.com",
                "amount": "1.00",
            },
        )
        self.assertEqual(Order.objects.count(), 1)
        order = Order.objects.first()
        self.assertEqual(order.amount, Decimal("39000.00"))
        self.assertEqual(order.payment_status, "PENDING")
        self.assertEqual(order.fulfillment_status, "WAITING_PAYMENT")
        self.assertTrue(order.invoice_code.startswith("INV-"))

        self.assertEqual(order.logs.count(), 1)
        log = order.logs.first()
        self.assertEqual(log.event, "ORDER_CREATED")

        expected_url = reverse("store:invoice_detail", args=[order.invoice_code])
        self.assertRedirects(resp, expected_url)

        # Follow PRG destination
        detail_resp = self.client.get(expected_url)
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, order.invoice_code)
        self.assertContains(detail_resp, "172 Diamonds")
        self.assertContains(detail_resp, "88776655")
        self.assertContains(detail_resp, "ORDER_CREATED")

    def test_invoice_lookup_and_detail_found_and_not_found(self):
        order = Order.objects.create(
            game=self.active_game_zone,
            denomination=self.ml_denom_small,
            game_user_id="10203040",
            game_zone_id="9999",
            buyer_contact="08111112222",
        )
        TransactionLog.objects.create(
            order=order,
            event="WEBHOOK_RECEIVED",
            payload='{"api_key":"secret-should-not-leak","message":"Menunggu verifikasi"}',
        )

        # Empty GET search shows validation error cleanly
        empty_resp = self.client.get(reverse("store:invoice_lookup"), {"invoice_code": "   "})
        self.assertEqual(empty_resp.status_code, 200)
        self.assertFormError(
            empty_resp.context["form"],
            "invoice_code",
            "Masukkan kode invoice terlebih dahulu.",
        )

        # Valid lookup redirects to detail (case-insensitive trimmed)
        lookup_resp = self.client.get(
            reverse("store:invoice_lookup"),
            {"invoice_code": f" {order.invoice_code.lower()} "},
        )
        self.assertRedirects(
            lookup_resp,
            reverse("store:invoice_detail", args=[order.invoice_code]),
        )

        # Detail found sanitizes secret keys
        detail_resp = self.client.get(
            reverse("store:invoice_detail", args=[order.invoice_code])
        )
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, order.invoice_code)
        self.assertContains(detail_resp, "Menunggu verifikasi")
        self.assertNotContains(detail_resp, "secret-should-not-leak")

        # Missing invoice returns friendly 404 without 500
        missing_resp = self.client.get(
            reverse("store:invoice_detail", args=["INV-NOTFOUND"])
        )
        self.assertEqual(missing_resp.status_code, 404)
        self.assertContains(missing_resp, "Invoice Tidak Ditemukan", status_code=404)
        self.assertContains(missing_resp, "INV-NOTFOUND", status_code=404)


@override_settings(PAYMENT_WEBHOOK_SECRET="test-webhook-secret", ALLOW_PAYMENT_SIMULATION=True)
class WebhookAndSimulationTests(TestCase):
    def setUp(self):
        self.staff_user = User.objects.create_user(
            username="panelstaff",
            password="StrongPassword123!",
            is_staff=True,
        )
        self.regular_user = User.objects.create_user(
            username="regularuser",
            password="StrongPassword123!",
            is_staff=False,
        )
        self.game = Game.objects.create(
            name="Mobile Legends",
            slug="mobile-legends",
            publisher="Moonton",
            requires_zone_id=True,
            is_active=True,
        )
        self.denom = Denomination.objects.create(
            game=self.game,
            name="86 Diamonds",
            provider_sku="ML86",
            price=Decimal("20000.00"),
            is_active=True,
        )
        self.order = Order.objects.create(
            game=self.game,
            denomination=self.denom,
            game_user_id="12345678",
            game_zone_id="1001",
            buyer_contact="081234567890",
        )
        self.webhook_url = reverse("store:payment_webhook")

    def _sign_body(self, raw_body: bytes, secret: str = "test-webhook-secret") -> str:
        digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return f"sha256={digest}"

    def test_webhook_rejects_missing_or_invalid_signature(self):
        body = json.dumps(
            {"invoice_code": self.order.invoice_code, "status": "PAID"}
        ).encode("utf-8")

        missing_sig_resp = self.client.post(
            self.webhook_url,
            data=body,
            content_type="application/json",
        )
        self.assertEqual(missing_sig_resp.status_code, 401)

        wrong_sig_resp = self.client.post(
            self.webhook_url,
            data=body,
            content_type="application/json",
            HTTP_X_WEBHOOK_SIGNATURE="sha256=deadbeef",
        )
        self.assertEqual(wrong_sig_resp.status_code, 401)
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, "PENDING")

    def test_webhook_rejects_invalid_payload_amount_mismatch_and_unknown_invoice(self):
        # Malformed JSON -> 400
        bad_json = b"{not-valid-json"
        resp_bad_json = self.client.post(
            self.webhook_url,
            data=bad_json,
            content_type="application/json",
            HTTP_X_WEBHOOK_SIGNATURE=self._sign_body(bad_json),
        )
        self.assertEqual(resp_bad_json.status_code, 400)

        # Missing required field -> 400
        missing_field = json.dumps({"invoice_code": self.order.invoice_code}).encode("utf-8")
        resp_missing = self.client.post(
            self.webhook_url,
            data=missing_field,
            content_type="application/json",
            HTTP_X_WEBHOOK_SIGNATURE=self._sign_body(missing_field),
        )
        self.assertEqual(resp_missing.status_code, 400)

        # Unknown invoice -> 404
        unknown_body = json.dumps(
            {"invoice_code": "INV-DOESNOTEXIST", "status": "PAID"}
        ).encode("utf-8")
        resp_unknown = self.client.post(
            self.webhook_url,
            data=unknown_body,
            content_type="application/json",
            HTTP_X_WEBHOOK_SIGNATURE=self._sign_body(unknown_body),
        )
        self.assertEqual(resp_unknown.status_code, 404)

        # Amount mismatch -> 400 + audit log persisted
        mismatch_body = json.dumps(
            {
                "invoice_code": self.order.invoice_code,
                "status": "PAID",
                "amount": "5000.00",
            }
        ).encode("utf-8")
        resp_mismatch = self.client.post(
            self.webhook_url,
            data=mismatch_body,
            content_type="application/json",
            HTTP_X_WEBHOOK_SIGNATURE=self._sign_body(mismatch_body),
        )
        self.assertEqual(resp_mismatch.status_code, 400)
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, "PENDING")
        self.assertTrue(
            self.order.logs.filter(event="PAYMENT_AMOUNT_MISMATCH").exists()
        )

    def test_webhook_valid_paid_and_idempotent_duplicate(self):
        payload = {
            "invoice_code": self.order.invoice_code,
            "status": "PAID",
            "amount": "20000.00",
            "provider_ref": "GW-REF-9911",
        }
        body = json.dumps(payload).encode("utf-8")

        resp_first = self.client.post(
            self.webhook_url,
            data=body,
            content_type="application/json",
            HTTP_X_WEBHOOK_SIGNATURE=self._sign_body(body),
        )
        self.assertEqual(resp_first.status_code, 200)
        data_first = resp_first.json()
        self.assertTrue(data_first["ok"])
        self.assertFalse(data_first["idempotent"])
        self.assertEqual(data_first["payment_status"], "PAID")
        self.assertEqual(data_first["fulfillment_status"], "SUCCESS")
        self.assertEqual(data_first["provider_ref"], "GW-REF-9911")

        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, "PAID")
        self.assertEqual(self.order.fulfillment_status, "SUCCESS")
        self.assertEqual(self.order.provider_ref, "GW-REF-9911")
        self.assertTrue(self.order.logs.filter(event="PAYMENT_CONFIRMED").exists())
        self.assertTrue(self.order.logs.filter(event="FULFILLMENT_COMPLETED").exists())

        # Duplicate PAID webhook -> idempotent 200, does not overwrite ref or double-confirm
        duplicate_body = json.dumps(
            {
                "invoice_code": self.order.invoice_code,
                "status": "PAID",
                "amount": "20000.00",
                "provider_ref": "GW-REF-DIFFERENT",
            }
        ).encode("utf-8")
        resp_dup = self.client.post(
            self.webhook_url,
            data=duplicate_body,
            content_type="application/json",
            HTTP_X_WEBHOOK_SIGNATURE=self._sign_body(duplicate_body),
        )
        self.assertEqual(resp_dup.status_code, 200)
        data_dup = resp_dup.json()
        self.assertTrue(data_dup["idempotent"])
        self.order.refresh_from_db()
        self.assertEqual(self.order.provider_ref, "GW-REF-9911")
        self.assertEqual(self.order.logs.filter(event="PAYMENT_CONFIRMED").count(), 1)
        self.assertEqual(
            self.order.logs.filter(event="PAYMENT_IDEMPOTENT_IGNORED").count(), 1
        )

    def test_webhook_blocks_illegal_transition_from_expired_to_paid(self):
        expired_body = json.dumps(
            {"invoice_code": self.order.invoice_code, "status": "EXPIRED"}
        ).encode("utf-8")
        resp_exp = self.client.post(
            self.webhook_url,
            data=expired_body,
            content_type="application/json",
            HTTP_X_WEBHOOK_SIGNATURE=self._sign_body(expired_body),
        )
        self.assertEqual(resp_exp.status_code, 200)

        paid_body = json.dumps(
            {"invoice_code": self.order.invoice_code, "status": "PAID"}
        ).encode("utf-8")
        resp_illegal = self.client.post(
            self.webhook_url,
            data=paid_body,
            content_type="application/json",
            HTTP_X_WEBHOOK_SIGNATURE=self._sign_body(paid_body),
        )
        self.assertEqual(resp_illegal.status_code, 409)
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, "EXPIRED")
        self.assertTrue(
            self.order.logs.filter(event="PAYMENT_TRANSITION_REJECTED").exists()
        )

    def test_storefront_simulation_paid_failed_expired_and_disabled_flag(self):
        sim_url = reverse("store:simulate_payment", args=[self.order.invoice_code])
        detail_url = reverse("store:invoice_detail", args=[self.order.invoice_code])

        # PAID simulation
        resp_paid = self.client.post(sim_url, {"status": "PAID"})
        self.assertRedirects(resp_paid, detail_url)
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, "PAID")
        self.assertEqual(self.order.fulfillment_status, "SUCCESS")
        self.assertTrue(self.order.provider_ref.startswith("SIM-"))

        # Second order for FAILED simulation
        order_fail = Order.objects.create(
            game=self.game,
            denomination=self.denom,
            game_user_id="99998888",
            game_zone_id="1002",
        )
        resp_fail = self.client.post(
            reverse("store:simulate_payment", args=[order_fail.invoice_code]),
            {"status": "FAILED"},
        )
        self.assertRedirects(
            resp_fail, reverse("store:invoice_detail", args=[order_fail.invoice_code])
        )
        order_fail.refresh_from_db()
        self.assertEqual(order_fail.payment_status, "FAILED")
        self.assertEqual(order_fail.fulfillment_status, "FAILED")
        self.assertTrue(order_fail.logs.filter(event="PAYMENT_FAILED").exists())

        # Third order for EXPIRED + disabled simulation flag
        order_exp = Order.objects.create(
            game=self.game,
            denomination=self.denom,
            game_user_id="77776666",
            game_zone_id="1003",
        )
        with override_settings(ALLOW_PAYMENT_SIMULATION=False):
            disabled_resp = self.client.post(
                reverse("store:simulate_payment", args=[order_exp.invoice_code]),
                {"status": "EXPIRED"},
            )
            self.assertEqual(disabled_resp.status_code, 403)

        resp_exp = self.client.post(
            reverse("store:simulate_payment", args=[order_exp.invoice_code]),
            {"status": "EXPIRED"},
        )
        self.assertRedirects(
            resp_exp, reverse("store:invoice_detail", args=[order_exp.invoice_code])
        )
        order_exp.refresh_from_db()
        self.assertEqual(order_exp.payment_status, "EXPIRED")
        self.assertTrue(order_exp.logs.filter(event="PAYMENT_EXPIRED").exists())

    def test_panel_admin_simulation_permission_and_execution(self):
        panel_sim_url = reverse("panel:order_simulate_payment", args=[self.order.pk])

        self.client.force_login(self.regular_user)
        forbidden_resp = self.client.post(panel_sim_url, {"status": "PAID"})
        self.assertEqual(forbidden_resp.status_code, 403)

        self.client.force_login(self.staff_user)
        ok_resp = self.client.post(panel_sim_url, {"status": "PAID"})
        self.assertRedirects(ok_resp, reverse("panel:order_detail", args=[self.order.pk]))
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, "PAID")
        self.assertEqual(self.order.fulfillment_status, "SUCCESS")


class FulfillmentServiceTests(TestCase):
    def setUp(self):
        self.staff_user = User.objects.create_user(
            username="fulfillstaff",
            password="StrongPassword123!",
            is_staff=True,
        )
        self.regular_user = User.objects.create_user(
            username="fulfillbuyer",
            password="StrongPassword123!",
            is_staff=False,
        )
        self.game = Game.objects.create(
            name="Valorant",
            slug="valorant",
            publisher="Riot Games",
            requires_zone_id=False,
            is_active=True,
        )
        self.denom = Denomination.objects.create(
            game=self.game,
            name="125 VP",
            provider_sku="VAL125",
            price=Decimal("15000.00"),
            is_active=True,
        )
        self.paid_order = Order.objects.create(
            game=self.game,
            denomination=self.denom,
            game_user_id="PlayerOne#ID",
            payment_status="PAID",
            fulfillment_status="WAITING_PAYMENT",
        )
        self.unpaid_order = Order.objects.create(
            game=self.game,
            denomination=self.denom,
            game_user_id="PlayerTwo#ID",
            payment_status="PENDING",
            fulfillment_status="WAITING_PAYMENT",
        )

    def test_fulfillment_blocked_when_payment_not_paid(self):
        with self.assertRaises(InvalidFulfillmentStateError):
            fulfill_order(self.unpaid_order.invoice_code, source="unit_test")

        self.unpaid_order.refresh_from_db()
        self.assertEqual(self.unpaid_order.fulfillment_status, "WAITING_PAYMENT")
        self.assertTrue(
            self.unpaid_order.logs.filter(event="FULFILLMENT_BLOCKED_UNPAID").exists()
        )

    def test_mock_provider_success_and_idempotency(self):
        first = fulfill_order(
            self.paid_order.invoice_code,
            source="unit_test",
            provider=MockTopupProvider(scenario="success"),
        )
        self.assertTrue(first.processed)
        self.assertFalse(first.idempotent)
        self.assertEqual(first.outcome, FulfillmentOutcome.SUCCESS)

        self.paid_order.refresh_from_db()
        self.assertEqual(self.paid_order.fulfillment_status, "SUCCESS")
        self.assertTrue(self.paid_order.provider_ref.startswith("SIM-"))
        saved_ref = self.paid_order.provider_ref
        self.assertTrue(self.paid_order.logs.filter(event="FULFILLMENT_STARTED").exists())
        self.assertTrue(self.paid_order.logs.filter(event="FULFILLMENT_COMPLETED").exists())

        # Re-running on already SUCCESS order must be idempotent
        second = fulfill_order(
            self.paid_order.invoice_code,
            source="unit_test_retry",
            allow_retry=True,
            provider=MockTopupProvider(scenario="success"),
        )
        self.assertFalse(second.processed)
        self.assertTrue(second.idempotent)
        self.paid_order.refresh_from_db()
        self.assertEqual(self.paid_order.provider_ref, saved_ref)
        self.assertEqual(
            self.paid_order.logs.filter(event="FULFILLMENT_COMPLETED").count(), 1
        )
        self.assertTrue(
            self.paid_order.logs.filter(event="FULFILLMENT_IDEMPOTENT_IGNORED").exists()
        )

    def test_provider_timeout_and_http_error_handling_without_leaking_secrets(self):
        # Mock timeout scenario
        timeout_res = fulfill_order(
            self.paid_order.invoice_code,
            source="unit_test_timeout",
            provider=MockTopupProvider(scenario="timeout"),
        )
        self.assertTrue(timeout_res.processed)
        self.assertEqual(timeout_res.outcome, FulfillmentOutcome.RETRYABLE_FAILURE)
        self.paid_order.refresh_from_db()
        self.assertEqual(self.paid_order.fulfillment_status, "FAILED")
        self.assertTrue(self.paid_order.logs.filter(event="FULFILLMENT_FAILED").exists())

        # Real HTTP adapter timeout via requests.post mock -> safe retryable failure, no secret leak
        http_provider = HttpTopupProvider(
            base_url="https://provider.invalid/api",
            api_key="super-secret-api-key-999",
            timeout_seconds=3.0,
        )
        with patch("store.fulfillment_service.requests.post", side_effect=requests.Timeout("timed out")):
            http_res = fulfill_order(
                self.paid_order.invoice_code,
                source="unit_test_http_timeout",
                allow_retry=True,
                provider=http_provider,
            )
        self.assertEqual(http_res.outcome, FulfillmentOutcome.RETRYABLE_FAILURE)
        self.paid_order.refresh_from_db()
        self.assertEqual(self.paid_order.fulfillment_status, "FAILED")
        all_payloads = " ".join(self.paid_order.logs.values_list("payload", flat=True))
        self.assertNotIn("super-secret-api-key-999", all_payloads)

    def test_panel_retry_fulfillment_action_and_permissions(self):
        # Set paid_order to FAILED first
        self.paid_order.fulfillment_status = "FAILED"
        self.paid_order.save(update_fields=["fulfillment_status"])

        retry_url = reverse("panel:order_retry_fulfillment", args=[self.paid_order.pk])

        # Non-staff forbidden
        self.client.force_login(self.regular_user)
        forbidden = self.client.post(retry_url)
        self.assertEqual(forbidden.status_code, 403)

        # Staff retry on FAILED PAID order succeeds in mock mode
        self.client.force_login(self.staff_user)
        ok_resp = self.client.post(retry_url, follow=True)
        self.assertEqual(ok_resp.status_code, 200)
        self.paid_order.refresh_from_db()
        self.assertEqual(self.paid_order.fulfillment_status, "SUCCESS")

        # Staff trigger on unpaid order blocked safely
        unpaid_url = reverse("panel:order_retry_fulfillment", args=[self.unpaid_order.pk])
        blocked_resp = self.client.post(unpaid_url, follow=True)
        self.assertEqual(blocked_resp.status_code, 200)
        self.unpaid_order.refresh_from_db()
        self.assertEqual(self.unpaid_order.fulfillment_status, "WAITING_PAYMENT")
        self.assertContains(blocked_resp, "PAID")
