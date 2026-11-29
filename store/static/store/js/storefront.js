(function () {
  "use strict";

  function formatRupiah(numericValue) {
    const num = Number(numericValue);
    if (!Number.isFinite(num)) return "Rp 0";
    return "Rp " + new Intl.NumberFormat("id-ID", {
      minimumFractionDigits: 0,
      maximumFractionDigits: 2,
    }).format(num);
  }

  function initMobileNav() {
    const toggleBtn = document.getElementById("store-menu-btn");
    const mobileMenu = document.getElementById("store-mobile-nav");
    if (!toggleBtn || !mobileMenu) return;

    toggleBtn.addEventListener("click", function () {
      const isHidden = mobileMenu.classList.toggle("hidden");
      toggleBtn.setAttribute("aria-expanded", String(!isHidden));
    });
  }

  function initCheckoutDenominationSelector() {
    const form = document.getElementById("checkout-form");
    if (!form) return;

    const radios = form.querySelectorAll('input[type="radio"][name="denomination"]');
    const summaryName = document.getElementById("summary-denom-name");
    const summaryPrice = document.getElementById("summary-denom-price");

    function syncSelection() {
      let selectedRadio = null;

      radios.forEach(function (radio) {
        const card = radio.closest("[data-denom-card]");
        if (!card) return;

        if (radio.checked) {
          selectedRadio = radio;
          card.classList.add(
            "border-indigo-600",
            "bg-indigo-50/70",
            "ring-2",
            "ring-indigo-500/20"
          );
          card.classList.remove("border-slate-200", "bg-white");
        } else {
          card.classList.remove(
            "border-indigo-600",
            "bg-indigo-50/70",
            "ring-2",
            "ring-indigo-500/20"
          );
          card.classList.add("border-slate-200", "bg-white");
        }
      });

      if (summaryName && summaryPrice) {
        if (selectedRadio) {
          summaryName.textContent = selectedRadio.dataset.denomName || "-";
          summaryPrice.textContent = formatRupiah(selectedRadio.dataset.denomPrice);
        } else {
          summaryName.textContent = "Belum dipilih";
          summaryPrice.textContent = "Rp 0";
        }
      }
    }

    radios.forEach(function (radio) {
      radio.addEventListener("change", syncSelection);
    });

    syncSelection();
  }

  function initCheckoutFormSubmit() {
    const form = document.getElementById("checkout-form");
    if (!form) return;

    const submitBtn = document.getElementById("checkout-submit-btn");
    form.addEventListener("submit", function (event) {
      if (!form.checkValidity()) {
        event.preventDefault();
        form.reportValidity();
        return;
      }
      if (submitBtn) {
        if (submitBtn.disabled) {
          event.preventDefault();
          return;
        }
        submitBtn.disabled = true;
        submitBtn.classList.add("opacity-75", "cursor-not-allowed");
        submitBtn.textContent = "Memproses Pesanan...";
      }
    });
  }

  function initInvoiceCopy() {
    document.querySelectorAll("[data-copy-invoice]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const text = btn.dataset.copyInvoice || "";
        if (!text) return;

        const originalText = btn.textContent;
        function markCopied() {
          btn.textContent = "Tersalin!";
          setTimeout(function () {
            btn.textContent = originalText;
          }, 1800);
        }

        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(markCopied).catch(function () {
            fallbackCopy(text, markCopied);
          });
        } else {
          fallbackCopy(text, markCopied);
        }
      });
    });
  }

  function fallbackCopy(text, callback) {
    const textarea = document.createElement("textarea");
    textarea.value = text;
    textarea.setAttribute("readonly", "");
    textarea.style.position = "absolute";
    textarea.style.left = "-9999px";
    document.body.appendChild(textarea);
    textarea.select();
    try {
      document.execCommand("copy");
      if (callback) callback();
    } finally {
      document.body.removeChild(textarea);
    }
  }

  function initLoadingForms() {
    document.querySelectorAll("form[data-loading-form]").forEach(function (form) {
      form.addEventListener("submit", function (event) {
        const submitButtons = form.querySelectorAll('button[type="submit"]');
        submitButtons.forEach(function (btn) {
          if (btn.disabled) {
            event.preventDefault();
            return;
          }
          btn.disabled = true;
          btn.classList.add("opacity-75", "cursor-not-allowed");
          btn.textContent = btn.dataset.loadingText || "Memproses...";
        });
      });
    });
  }

  function initAlertDismiss() {
    document.querySelectorAll("[data-dismiss-store-alert]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const box = btn.closest("[data-store-alert]");
        if (box) box.remove();
      });
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    initMobileNav();
    initCheckoutDenominationSelector();
    initCheckoutFormSubmit();
    initInvoiceCopy();
    initLoadingForms();
    initAlertDismiss();
  });
})();

