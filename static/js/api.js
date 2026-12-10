(function () {
  "use strict";

  const loginOverlay = document.getElementById("login-overlay");
  const loginForm = document.getElementById("login-form");
  const loginPinInput = document.getElementById("login-pin");
  const loginErrorEl = document.getElementById("login-error");
  const btnLogin = document.getElementById("btn-login");
  const btnLogout = document.getElementById("btn-logout");

  function isInvoiceUpstreamRoute(url) {
    if (typeof url !== "string") return false;
    try {
      const parsed = new URL(url, window.location.origin);
      return (
        parsed.pathname === "/api/invoices" ||
        parsed.pathname.startsWith("/api/invoices/")
      );
    } catch (_) {
      return url === "/api/invoices" || url.startsWith("/api/invoices/");
    }
  }

  function showLoginOverlay(message) {
    if (loginErrorEl) {
      loginErrorEl.textContent = message || "";
    }
    if (loginOverlay) {
      loginOverlay.classList.remove("hidden");
    }
    if (loginPinInput) {
      loginPinInput.value = "";
      loginPinInput.focus();
    }
  }

  function hideLoginOverlay() {
    if (loginErrorEl) {
      loginErrorEl.textContent = "";
    }
    if (loginOverlay) {
      loginOverlay.classList.add("hidden");
    }
  }

  async function apiFetch(url, options) {
    const opts = Object.assign({}, options || {});
    opts.credentials = "same-origin";

    const headers = new Headers(opts.headers || {});
    if (
      opts.body &&
      typeof opts.body === "string" &&
      !headers.has("Content-Type")
    ) {
      headers.set("Content-Type", "application/json");
    }
    opts.headers = headers;

    const response = await fetch(url, opts);

    // Only show login overlay on 401 from Mewtwo's own auth/core routes,
    // never on /api/invoices/* upstream errors.
    if (response.status === 401 && !isInvoiceUpstreamRoute(url)) {
      showLoginOverlay("Sesión expirada o no autenticada.");
    }

    return response;
  }

  function buildWsUrl(path) {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const cleanPath = path.startsWith("/") ? path : "/" + path;
    return proto + "//" + window.location.host + cleanPath;
  }

  async function checkAuthOnBoot() {
    try {
      const res = await apiFetch("/api/auth/me", { method: "GET" });
      if (res.ok) {
        hideLoginOverlay();
        window.dispatchEvent(new CustomEvent("mewtwo:authenticated"));
        return true;
      }
      if (res.status === 401) {
        showLoginOverlay("");
        return false;
      }
      showLoginOverlay("No se pudo verificar la sesión (" + res.status + ").");
      return false;
    } catch (_) {
      showLoginOverlay("Error de red al verificar sesión.");
      return false;
    }
  }

  if (loginForm) {
    loginForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!loginPinInput) return;

      const pin = loginPinInput.value.trim();
      if (!pin) {
        if (loginErrorEl) loginErrorEl.textContent = "Ingresa tu PIN.";
        return;
      }

      if (btnLogin) btnLogin.disabled = true;
      if (loginErrorEl) loginErrorEl.textContent = "";

      try {
        const res = await fetch("/api/auth/login", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pin }),
        });

        if (res.ok) {
          hideLoginOverlay();
          window.dispatchEvent(new CustomEvent("mewtwo:authenticated"));
          return;
        }

        let detail = "Error de autenticación (" + res.status + ")";
        try {
          const data = await res.json();
          if (data && typeof data.detail === "string") {
            detail = data.detail;
          }
        } catch (_) {
          // Ignore JSON parse errors
        }
        if (loginErrorEl) loginErrorEl.textContent = detail;
      } catch (_) {
        if (loginErrorEl) {
          loginErrorEl.textContent = "Error de conexión con el servidor.";
        }
      } finally {
        if (btnLogin) btnLogin.disabled = false;
      }
    });
  }

  if (btnLogout) {
    btnLogout.addEventListener("click", async () => {
      try {
        await fetch("/api/auth/logout", {
          method: "POST",
          credentials: "same-origin",
        });
      } catch (_) {
        // Ignore network errors on logout
      }
      window.dispatchEvent(new CustomEvent("mewtwo:loggedout"));
      showLoginOverlay("");
    });
  }

  window.MewtwoAPI = {
    apiFetch,
    buildWsUrl,
    checkAuthOnBoot,
    showLoginOverlay,
    hideLoginOverlay,
  };

  window.addEventListener("DOMContentLoaded", () => {
    checkAuthOnBoot();
  });

  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/service-worker.js").catch(() => {
        // Non-fatal if SW registration fails
      });
    });
  }
})();
