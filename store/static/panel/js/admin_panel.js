(function () {
  "use strict";

  function slugifyText(value) {
    return value
      .toString()
      .normalize("NFKD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase()
      .trim()
      .replace(/[^a-z0-9\s-]/g, "")
      .replace(/[\s_-]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 50);
  }

  function initSidebarDrawer() {
    const sidebar = document.getElementById("panel-sidebar");
    const backdrop = document.getElementById("sidebar-backdrop");
    const openBtn = document.getElementById("sidebar-open-btn");
    const closeBtn = document.getElementById("sidebar-close-btn");

    if (!sidebar || !backdrop || !openBtn) return;

    function openSidebar() {
      sidebar.classList.remove("-translate-x-full");
      backdrop.classList.remove("hidden");
      document.body.classList.add("overflow-hidden");
    }

    function closeSidebar() {
      sidebar.classList.add("-translate-x-full");
      backdrop.classList.add("hidden");
      document.body.classList.remove("overflow-hidden");
    }

    openBtn.addEventListener("click", openSidebar);
    if (closeBtn) closeBtn.addEventListener("click", closeSidebar);
    backdrop.addEventListener("click", closeSidebar);
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !backdrop.classList.contains("hidden")) {
        closeSidebar();
      }
    });
  }

  function initFlashDismiss() {
    document.querySelectorAll("[data-dismiss-alert]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const alertBox = btn.closest("[data-alert-box]");
        if (alertBox) {
          alertBox.remove();
        }
      });
    });
  }

  function initAutoSlug() {
    const nameInput = document.querySelector("[data-slug-source]");
    const slugInput = document.querySelector("[data-slug-input]");
    if (!nameInput || !slugInput) return;

    if (slugInput.value.trim().length > 0) {
      slugInput.dataset.manual = "true";
    } else {
      slugInput.dataset.manual = "false";
    }

    slugInput.addEventListener("input", function () {
      slugInput.dataset.manual = slugInput.value.trim().length > 0 ? "true" : "false";
    });

    nameInput.addEventListener("input", function () {
      if (slugInput.dataset.manual !== "true") {
        slugInput.value = slugifyText(nameInput.value);
      }
    });
  }

  function initLoadingForms() {
    document.querySelectorAll("form[data-loading-form]").forEach(function (form) {
      form.addEventListener("submit", function (event) {
        if (form.dataset.confirmedSubmit === "pending") {
          return;
        }
        if (!form.checkValidity()) {
          event.preventDefault();
          form.reportValidity();
          return;
        }
        const submitButtons = form.querySelectorAll('button[type="submit"]');
        submitButtons.forEach(function (btn) {
          if (btn.disabled) {
            event.preventDefault();
            return;
          }
          btn.disabled = true;
          btn.classList.add("opacity-70", "cursor-not-allowed");
          const loadingText = btn.dataset.loadingText || "Menyimpan...";
          btn.dataset.originalText = btn.textContent;
          btn.textContent = loadingText;
        });
      });
    });
  }

  function initDeleteConfirmModal() {
    const modal = document.getElementById("delete-confirm-modal");
    if (!modal) return;

    const titleEl = document.getElementById("delete-modal-title");
    const messageEl = document.getElementById("delete-modal-message");
    const confirmBtn = document.getElementById("delete-modal-confirm");
    const cancelBtns = modal.querySelectorAll("[data-close-delete-modal]");
    let pendingForm = null;

    function openModal(form) {
      pendingForm = form;
      if (titleEl) {
        titleEl.textContent = form.dataset.confirmTitle || "Konfirmasi Hapus";
      }
      if (messageEl) {
        messageEl.textContent =
          form.dataset.confirmMessage ||
          "Apakah Anda yakin ingin menghapus data ini? Tindakan ini tidak dapat dibatalkan.";
      }
      modal.classList.remove("hidden");
      modal.classList.add("flex");
      if (confirmBtn) confirmBtn.focus();
    }

    function closeModal() {
      modal.classList.add("hidden");
      modal.classList.remove("flex");
      pendingForm = null;
    }

    document.querySelectorAll("form[data-confirm-delete]").forEach(function (form) {
      form.dataset.confirmedSubmit = "pending";
      form.addEventListener("submit", function (event) {
        if (form.dataset.confirmed === "true") {
          return;
        }
        event.preventDefault();
        openModal(form);
      });
    });

    if (confirmBtn) {
      confirmBtn.addEventListener("click", function () {
        if (!pendingForm) return;
        confirmBtn.disabled = true;
        confirmBtn.classList.add("opacity-70", "cursor-not-allowed");
        confirmBtn.textContent = "Menghapus...";
        pendingForm.dataset.confirmed = "true";
        pendingForm.submit();
      });
    }

    cancelBtns.forEach(function (btn) {
      btn.addEventListener("click", closeModal);
    });

    modal.addEventListener("click", function (event) {
      if (event.target === modal) {
        closeModal();
      }
    });

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !modal.classList.contains("hidden")) {
        closeModal();
      }
    });
  }

  function initPasswordToggle() {
    document.querySelectorAll("[data-toggle-password]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const targetId = btn.dataset.togglePassword;
        const input = document.getElementById(targetId);
        if (!input) return;
        const isPassword = input.type === "password";
        input.type = isPassword ? "text" : "password";
        btn.textContent = isPassword ? "Sembunyikan" : "Tampilkan";
      });
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    initSidebarDrawer();
    initFlashDismiss();
    initAutoSlug();
    initLoadingForms();
    initDeleteConfirmModal();
    initPasswordToggle();
  });
})();

