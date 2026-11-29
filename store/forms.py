from decimal import Decimal
from django import forms
from django.contrib.auth.forms import AuthenticationForm
from django.utils.text import slugify

from .models import Denomination, Game


BASE_INPUT_CLASS = (
    "w-full rounded-lg border border-slate-300 bg-white px-3.5 py-2.5 text-sm text-slate-900 "
    "placeholder-slate-400 shadow-sm transition focus:border-indigo-500 focus:outline-none "
    "focus:ring-2 focus:ring-indigo-500/20"
)
BASE_CHECKBOX_CLASS = (
    "h-4 w-4 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
)


class CheckoutForm(forms.Form):
    """Server-validated checkout form for creating an Order from active Game & Denomination."""

    denomination = forms.ModelChoiceField(
        queryset=Denomination.objects.none(),
        empty_label=None,
        widget=forms.RadioSelect,
        label="Pilih Nominal Top Up",
        error_messages={
            "required": "Pilih salah satu nominal top up terlebih dahulu.",
            "invalid_choice": "Nominal yang dipilih tidak valid atau sudah tidak aktif.",
        },
    )
    game_user_id = forms.CharField(
        max_length=100,
        label="User ID Game",
        widget=forms.TextInput(
            attrs={
                "class": BASE_INPUT_CLASS,
                "placeholder": "Masukkan User ID akun game Anda",
                "autocomplete": "off",
            }
        ),
        error_messages={
            "required": "User ID game wajib diisi.",
            "max_length": "User ID game maksimal 100 karakter.",
        },
    )
    game_zone_id = forms.CharField(
        max_length=100,
        required=False,
        label="Zone / Server ID",
        widget=forms.TextInput(
            attrs={
                "class": BASE_INPUT_CLASS,
                "placeholder": "Masukkan Zone / Server ID (opsional)",
                "autocomplete": "off",
            }
        ),
        error_messages={
            "max_length": "Zone / Server ID maksimal 100 karakter.",
        },
    )
    buyer_contact = forms.CharField(
        max_length=100,
        required=False,
        label="Kontak Pembeli (WhatsApp / Email)",
        widget=forms.TextInput(
            attrs={
                "class": BASE_INPUT_CLASS,
                "placeholder": "Contoh: 081234567890 atau email@domain.com (opsional)",
                "autocomplete": "off",
            }
        ),
        error_messages={
            "max_length": "Kontak pembeli maksimal 100 karakter.",
        },
    )

    def __init__(self, *args, game, **kwargs):
        self.game = game
        super().__init__(*args, **kwargs)
        self.fields["denomination"].queryset = Denomination.objects.filter(
            game=game,
            is_active=True,
        ).order_by("price", "name")

        if game.requires_zone_id:
            self.fields["game_zone_id"].required = True
            self.fields["game_zone_id"].error_messages["required"] = (
                f"Zone / Server ID wajib diisi untuk game {game.name}."
            )
            self.fields["game_zone_id"].widget.attrs["required"] = "required"
            self.fields["game_zone_id"].widget.attrs["placeholder"] = (
                "Masukkan Zone / Server ID (wajib untuk game ini)"
            )

    def clean_game_user_id(self):
        user_id = (self.cleaned_data.get("game_user_id") or "").strip()
        if not user_id:
            raise forms.ValidationError("User ID game wajib diisi.")
        return user_id

    def clean_game_zone_id(self):
        zone_id = (self.cleaned_data.get("game_zone_id") or "").strip()
        if self.game.requires_zone_id and not zone_id:
            raise forms.ValidationError(
                f"Zone / Server ID wajib diisi untuk game {self.game.name}."
            )
        return zone_id

    def clean_buyer_contact(self):
        return (self.cleaned_data.get("buyer_contact") or "").strip()


class InvoiceLookupForm(forms.Form):
    """Form for looking up an order invoice by invoice_code."""

    invoice_code = forms.CharField(
        max_length=40,
        label="Kode Invoice",
        widget=forms.TextInput(
            attrs={
                "class": BASE_INPUT_CLASS,
                "placeholder": "Contoh: INV-A1B2C3D4E5",
                "autocomplete": "off",
            }
        ),
        error_messages={
            "required": "Masukkan kode invoice terlebih dahulu.",
            "max_length": "Kode invoice maksimal 40 karakter.",
        },
    )

    def clean_invoice_code(self):
        code = (self.cleaned_data.get("invoice_code") or "").strip().upper()
        if not code:
            raise forms.ValidationError("Masukkan kode invoice terlebih dahulu.")
        return code


class PaymentSimulationForm(forms.Form):
    """CSRF-protected form for triggering simulated payment outcomes."""

    SIMULATION_STATUS_CHOICES = [
        ("PAID", "PAID"),
        ("FAILED", "FAILED"),
        ("EXPIRED", "EXPIRED"),
    ]

    status = forms.ChoiceField(
        choices=SIMULATION_STATUS_CHOICES,
        error_messages={"invalid_choice": "Status simulasi tidak valid."},
    )
    provider_ref = forms.CharField(max_length=120, required=False)

    def clean_provider_ref(self):
        return (self.cleaned_data.get("provider_ref") or "").strip()


class PanelLoginForm(AuthenticationForm):
    """Custom authentication form styled for the admin panel."""

    username = forms.CharField(
        label="Username",
        max_length=150,
        widget=forms.TextInput(
            attrs={
                "class": BASE_INPUT_CLASS,
                "placeholder": "Masukkan username admin",
                "autocomplete": "username",
                "autofocus": True,
            }
        ),
    )
    password = forms.CharField(
        label="Password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "class": BASE_INPUT_CLASS,
                "placeholder": "Masukkan password",
                "autocomplete": "current-password",
            }
        ),
    )

    error_messages = {
        "invalid_login": "Username atau password tidak valid. Pastikan akun memiliki akses staf.",
        "inactive": "Akun ini sedang dinonaktifkan.",
    }


class GameForm(forms.ModelForm):
    """Form for creating and updating Game records with automatic slug fallback."""

    slug = forms.SlugField(
        required=False,
        max_length=50,
        help_text="Kosongkan untuk membuat slug otomatis dari nama game.",
        widget=forms.TextInput(
            attrs={
                "class": BASE_INPUT_CLASS,
                "placeholder": "contoh: mobile-legends",
                "data-slug-input": "true",
            }
        ),
    )

    class Meta:
        model = Game
        fields = ["name", "slug", "publisher", "requires_zone_id", "is_active"]
        labels = {
            "name": "Nama Game",
            "slug": "Slug URL",
            "publisher": "Publisher",
            "requires_zone_id": "Wajib Zone / Server ID",
            "is_active": "Status Aktif",
        }
        widgets = {
            "name": forms.TextInput(
                attrs={
                    "class": BASE_INPUT_CLASS,
                    "placeholder": "contoh: Mobile Legends",
                    "data-slug-source": "true",
                }
            ),
            "publisher": forms.TextInput(
                attrs={
                    "class": BASE_INPUT_CLASS,
                    "placeholder": "contoh: Moonton (opsional)",
                }
            ),
            "requires_zone_id": forms.CheckboxInput(attrs={"class": BASE_CHECKBOX_CLASS}),
            "is_active": forms.CheckboxInput(attrs={"class": BASE_CHECKBOX_CLASS}),
        }

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise forms.ValidationError("Nama game tidak boleh kosong.")
        return name

    def clean_publisher(self):
        return (self.cleaned_data.get("publisher") or "").strip()

    def clean(self):
        cleaned_data = super().clean()
        name = cleaned_data.get("name")
        slug = (cleaned_data.get("slug") or "").strip()

        if not slug and name:
            slug = slugify(name)[:50]
            if not slug:
                self.add_error(
                    "slug",
                    "Slug tidak dapat dibuat otomatis dari nama ini. Isi slug secara manual.",
                )
            else:
                cleaned_data["slug"] = slug

        if slug:
            qs = Game.objects.filter(slug=slug)
            if self.instance and self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                self.add_error("slug", "Slug ini sudah digunakan oleh game lain.")

        return cleaned_data


class DenominationForm(forms.ModelForm):
    """Form for creating and updating Denomination records."""

    class Meta:
        model = Denomination
        fields = ["game", "name", "provider_sku", "price", "is_active"]
        labels = {
            "game": "Game",
            "name": "Nama Paket / Nominal",
            "provider_sku": "Provider SKU",
            "price": "Harga (Rp)",
            "is_active": "Status Aktif",
        }
        widgets = {
            "game": forms.Select(attrs={"class": BASE_INPUT_CLASS}),
            "name": forms.TextInput(
                attrs={
                    "class": BASE_INPUT_CLASS,
                    "placeholder": "contoh: 86 Diamonds",
                }
            ),
            "provider_sku": forms.TextInput(
                attrs={
                    "class": BASE_INPUT_CLASS,
                    "placeholder": "contoh: ML86",
                }
            ),
            "price": forms.NumberInput(
                attrs={
                    "class": BASE_INPUT_CLASS,
                    "placeholder": "contoh: 20000",
                    "step": "0.01",
                    "min": "0.01",
                }
            ),
            "is_active": forms.CheckboxInput(attrs={"class": BASE_CHECKBOX_CLASS}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["game"].queryset = Game.objects.order_by("name")
        self.fields["game"].empty_label = "-- Pilih Game --"

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise forms.ValidationError("Nama nominal tidak boleh kosong.")
        return name

    def clean_provider_sku(self):
        sku = (self.cleaned_data.get("provider_sku") or "").strip()
        if not sku:
            raise forms.ValidationError("Provider SKU tidak boleh kosong.")
        return sku

    def clean_price(self):
        price = self.cleaned_data.get("price")
        if price is None:
            raise forms.ValidationError("Harga wajib diisi.")
        if price <= Decimal("0"):
            raise forms.ValidationError("Harga harus lebih besar dari 0.")
        return price

