import uuid
from django.db import models


class Game(models.Model):
    name = models.CharField(max_length=120)
    slug = models.SlugField(unique=True)
    publisher = models.CharField(max_length=120, blank=True)
    requires_zone_id = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Denomination(models.Model):
    game = models.ForeignKey(Game, on_delete=models.CASCADE, related_name="denominations")
    name = models.CharField(max_length=120)
    provider_sku = models.CharField(max_length=100)
    price = models.DecimalField(max_digits=12, decimal_places=2)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["price"]

    def __str__(self):
        return f"{self.game.name} - {self.name}"


class Order(models.Model):
    PAYMENT_STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("PAID", "Paid"),
        ("FAILED", "Failed"),
        ("EXPIRED", "Expired"),
    ]
    FULFILLMENT_STATUS_CHOICES = [
        ("WAITING_PAYMENT", "Waiting Payment"),
        ("PROCESSING", "Processing"),
        ("SUCCESS", "Success"),
        ("FAILED", "Failed"),
    ]

    invoice_code = models.CharField(max_length=40, unique=True, editable=False)
    game = models.ForeignKey(Game, on_delete=models.PROTECT)
    denomination = models.ForeignKey(Denomination, on_delete=models.PROTECT)

    game_user_id = models.CharField(max_length=100)
    game_zone_id = models.CharField(max_length=100, blank=True)
    buyer_contact = models.CharField(max_length=100, blank=True)

    amount = models.DecimalField(max_digits=12, decimal_places=2)
    payment_status = models.CharField(max_length=20, choices=PAYMENT_STATUS_CHOICES, default="PENDING")
    fulfillment_status = models.CharField(
        max_length=20, choices=FULFILLMENT_STATUS_CHOICES, default="WAITING_PAYMENT"
    )
    provider_ref = models.CharField(max_length=120, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        if not self.invoice_code:
            self.invoice_code = f"INV-{uuid.uuid4().hex[:10].upper()}"
        if self.denomination_id and not self.amount:
            self.amount = self.denomination.price
        super().save(*args, **kwargs)

    def __str__(self):
        return self.invoice_code


class TransactionLog(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="logs")
    event = models.CharField(max_length=80)
    payload = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.order.invoice_code} - {self.event}"