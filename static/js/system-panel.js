(function () {
  "use strict";

  const root = document.getElementById("system-panel-root");
  if (!root) return;

  let isInitialized = false;
  let isLoading = false;
  const inFlightUnits = new Set();

  let errorBanner = null;
  let telemetryGrid = null;
  let quotasList = null;
  let servicesList = null;
  let btnRefresh = null;

  function showError(message) {
    if (!errorBanner) return;
    if (message) {
      errorBanner.textContent = message;
      errorBanner.classList.remove("hidden");
    } else {
      errorBanner.textContent = "";
      errorBanner.classList.add("hidden");
    }
  }

  async function extractErrorDetail(res, fallback) {
    try {
      const data = await res.json();
      if (data && typeof data.detail === "string" && data.detail.trim()) {
        return data.detail;
      }
    } catch (_) {
      // Ignore JSON parse errors
    }
    return fallback + " (" + res.status + ")";
  }

  function buildShell() {
    root.className = "panel-scroll";
    root.replaceChildren();

    const header = document.createElement("div");
    header.className = "panel-header";

    const title = document.createElement("h2");
    title.className = "panel-title";
    title.textContent = "Sistema y Servicios";

    btnRefresh = document.createElement("button");
    btnRefresh.type = "button";
    btnRefresh.className = "btn-secondary";
    btnRefresh.textContent = "Actualizar";
    btnRefresh.addEventListener("click", () => {
      refreshAll();
    });

    header.appendChild(title);
    header.appendChild(btnRefresh);

    errorBanner = document.createElement("div");
    errorBanner.className = "panel-alert hidden";
    errorBanner.setAttribute("role", "alert");

    const telemetryHeading = document.createElement("h3");
    telemetryHeading.className = "section-heading";
    telemetryHeading.textContent = "Telemetría";

    telemetryGrid = document.createElement("div");
    telemetryGrid.className = "telemetry-grid";

    const quotasHeading = document.createElement("h3");
    quotasHeading.className = "section-heading";
    quotasHeading.textContent = "Cuotas Omarchy Agent Usage";

    quotasList = document.createElement("div");
    quotasList.className = "stack-list";

    const servicesHeading = document.createElement("h3");
    servicesHeading.className = "section-heading";
    servicesHeading.textContent = "Servicios On-Demand";

    servicesList = document.createElement("div");
    servicesList.className = "stack-list";

    root.appendChild(header);
    root.appendChild(errorBanner);
    root.appendChild(telemetryHeading);
    root.appendChild(telemetryGrid);
    root.appendChild(quotasHeading);
    root.appendChild(quotasList);
    root.appendChild(servicesHeading);
    root.appendChild(servicesList);

    isInitialized = true;
  }

  function createMetricCard(label, valueText, subText, percent) {
    const card = document.createElement("div");
    card.className = "metric-card";

    const labelEl = document.createElement("div");
    labelEl.className = "metric-label";
    labelEl.textContent = label;

    const valEl = document.createElement("div");
    valEl.className = "metric-value";
    valEl.textContent = valueText;

    card.appendChild(labelEl);
    card.appendChild(valEl);

    if (typeof percent === "number" && Number.isFinite(percent)) {
      const bar = document.createElement("div");
      bar.className = "progress-track";
      const fill = document.createElement("div");
      fill.className = "progress-fill";
      const clamped = Math.max(0, Math.min(100, percent));
      fill.style.width = clamped.toFixed(1) + "%";
      if (clamped >= 85) {
        fill.classList.add("danger");
      } else if (clamped >= 70) {
        fill.classList.add("warning");
      }
      bar.appendChild(fill);
      card.appendChild(bar);
    }

    if (subText) {
      const subEl = document.createElement("div");
      subEl.className = "metric-sub";
      subEl.textContent = subText;
      card.appendChild(subEl);
    }

    return card;
  }

  function renderTelemetry(data) {
    if (!telemetryGrid || !quotasList) return;
    telemetryGrid.replaceChildren();
    quotasList.replaceChildren();

    const cpu = data && data.cpu ? data.cpu : null;
    if (cpu && typeof cpu.load_1m === "number") {
      telemetryGrid.appendChild(
        createMetricCard(
          "CPU Load",
          cpu.load_1m.toFixed(2),
          "5m: " +
            Number(cpu.load_5m || 0).toFixed(2) +
            " · 15m: " +
            Number(cpu.load_15m || 0).toFixed(2)
        )
      );
    } else {
      telemetryGrid.appendChild(createMetricCard("CPU Load", "N/D", "No disponible"));
    }

    const mem = data && data.memory ? data.memory : null;
    if (mem && typeof mem.used_mb === "number" && typeof mem.total_mb === "number") {
      const usedGb = (mem.used_mb / 1024).toFixed(1);
      const totalGb = (mem.total_mb / 1024).toFixed(1);
      const pct = typeof mem.used_percent === "number" ? mem.used_percent : 0;
      telemetryGrid.appendChild(
        createMetricCard(
          "Memoria RAM",
          pct.toFixed(1) + "%",
          usedGb + " / " + totalGb + " GB",
          pct
        )
      );
    } else {
      telemetryGrid.appendChild(createMetricCard("Memoria RAM", "N/D", "No disponible"));
    }

    const thermal = data && data.thermal ? data.thermal : null;
    if (thermal && typeof thermal.temp_c === "number") {
      telemetryGrid.appendChild(
        createMetricCard(
          "Temperatura",
          thermal.temp_c.toFixed(1) + " °C",
          thermal.source ? String(thermal.source) : "Sensor térmico"
        )
      );
    } else {
      telemetryGrid.appendChild(createMetricCard("Temperatura", "N/D", "Sin sensor"));
    }

    const usage = data && data.agent_usage ? data.agent_usage : {};
    const limitsMap = usage.limits && typeof usage.limits === "object" ? usage.limits : {};
    const scansMap = usage.scans && typeof usage.scans === "object" ? usage.scans : {};
    const providers = Array.from(
      new Set([...Object.keys(limitsMap), ...Object.keys(scansMap)])
    ).sort();

    if (providers.length === 0) {
      const empty = document.createElement("div");
      empty.className = "panel-empty";
      empty.textContent = "Sin datos de cuotas en caché.";
      quotasList.appendChild(empty);
      return;
    }

    for (const provider of providers) {
      const limitEntry = limitsMap[provider] || null;
      const scanEntry = scansMap[provider] || null;

      const card = document.createElement("div");
      card.className = "system-card";

      const top = document.createElement("div");
      top.className = "system-card-top";

      const nameEl = document.createElement("span");
      nameEl.className = "system-card-title";
      nameEl.textContent = provider;
      top.appendChild(nameEl);

      if (limitEntry && limitEntry.plan_label) {
        const badge = document.createElement("span");
        badge.className = "pill-badge";
        badge.textContent = String(limitEntry.plan_label);
        top.appendChild(badge);
      }
      card.appendChild(top);

      const details = document.createElement("div");
      details.className = "quota-details";

      if (limitEntry) {
        if (limitEntry.no_plan) {
          const line = document.createElement("div");
          line.textContent = "Sin plan activo";
          details.appendChild(line);
        } else if (limitEntry.unlimited) {
          const line = document.createElement("div");
          line.textContent = "Uso ilimitado";
          details.appendChild(line);
        } else if (
          typeof limitEntry.used === "number" &&
          typeof limitEntry.entitlement === "number"
        ) {
          const line = document.createElement("div");
          line.textContent =
            "Uso: " + limitEntry.used + " / " + limitEntry.entitlement;
          details.appendChild(line);
        }

        if (Array.isArray(limitEntry.limits)) {
          for (const sub of limitEntry.limits) {
            if (!sub || typeof sub !== "object") continue;
            const label = sub.label || sub.name || sub.window || "Cuota";
            const pct =
              typeof sub.usedPercent === "number"
                ? sub.usedPercent
                : typeof sub.used_percent === "number"
                  ? sub.used_percent
                  : null;
            const remaining =
              typeof sub.remainingPercent === "number"
                ? sub.remainingPercent
                : typeof sub.remaining_percent === "number"
                  ? sub.remaining_percent
                  : null;
            const line = document.createElement("div");
            if (pct !== null) {
              line.textContent = label + ": " + pct + "% usado";
            } else if (remaining !== null) {
              line.textContent = label + ": " + remaining + "% disponible";
            } else {
              line.textContent = String(label);
            }
            details.appendChild(line);
          }
        }

        if (limitEntry.resets_at) {
          const line = document.createElement("div");
          line.textContent = "Reinicio: " + String(limitEntry.resets_at);
          details.appendChild(line);
        }
        if (limitEntry.stale) {
          const line = document.createElement("div");
          line.className = "text-warning";
          line.textContent = "Datos en caché desactualizados (stale)";
          details.appendChild(line);
        }
      }

      if (scanEntry) {
        const line = document.createElement("div");
        line.textContent =
          "Hoy: " +
          Number(scanEntry.today_prompts || 0) +
          " prompts · " +
          Number(scanEntry.today_sessions || 0) +
          " sesiones · " +
          Number(scanEntry.today_total_tokens || 0).toLocaleString() +
          " tokens";
        details.appendChild(line);
      }

      if (details.childElementCount > 0) {
        card.appendChild(details);
      }
      quotasList.appendChild(card);
    }
  }

  function renderServices(services) {
    if (!servicesList) return;
    servicesList.replaceChildren();

    if (!Array.isArray(services) || services.length === 0) {
      const empty = document.createElement("div");
      empty.className = "panel-empty";
      empty.textContent = "No se encontraron servicios configurados.";
      servicesList.appendChild(empty);
      return;
    }

    for (const svc of services) {
      const unit = String(svc.unit || "");
      const isBusy = inFlightUnits.has(unit);

      const card = document.createElement("div");
      card.className = "system-card";

      const top = document.createElement("div");
      top.className = "system-card-top";

      const left = document.createElement("div");
      left.className = "service-meta";

      const unitEl = document.createElement("div");
      unitEl.className = "system-card-title";
      unitEl.textContent = unit;

      const scopeEl = document.createElement("div");
      scopeEl.className = "metric-sub";
      scopeEl.textContent = "scope: " + String(svc.scope || "system");

      left.appendChild(unitEl);
      left.appendChild(scopeEl);

      const statusBadge = document.createElement("span");
      statusBadge.className =
        "pill-badge " + (svc.active ? "pill-active" : "pill-inactive");
      statusBadge.textContent = String(svc.status || (svc.active ? "active" : "inactive"));

      top.appendChild(left);
      top.appendChild(statusBadge);
      card.appendChild(top);

      const actions = document.createElement("div");
      actions.className = "service-actions";

      const actionSpecs = [
        { action: "start", label: "Start", cls: "btn-service-start" },
        { action: "stop", label: "Stop", cls: "btn-service-stop" },
        { action: "restart", label: "Restart", cls: "btn-secondary" },
      ];

      for (const spec of actionSpecs) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = spec.cls;
        btn.disabled = isBusy;
        btn.textContent = isBusy ? "..." : spec.label;
        btn.addEventListener("click", () => {
          handleServiceAction(unit, spec.action, services);
        });
        actions.appendChild(btn);
      }

      card.appendChild(actions);
      servicesList.appendChild(card);
    }
  }

  async function handleServiceAction(unit, action, currentServices) {
    if (!unit || inFlightUnits.has(unit)) return;
    inFlightUnits.add(unit);
    showError("");
    renderServices(currentServices);

    try {
      const res = await window.MewtwoAPI.apiFetch(
        "/api/system/services/" +
          encodeURIComponent(unit) +
          "/" +
          encodeURIComponent(action),
        { method: "POST" }
      );
      if (!res.ok) {
        const msg = await extractErrorDetail(
          res,
          "Error al ejecutar " + action + " en " + unit
        );
        showError(msg);
      }
    } catch (_) {
      showError("Error de red al controlar " + unit + ".");
    } finally {
      inFlightUnits.delete(unit);
      try {
        await loadServices();
      } catch (err) {
        if (errorBanner && errorBanner.classList.contains("hidden")) {
          showError(
            err && err.message ? err.message : "Error al recargar servicios."
          );
        }
      }
    }
  }

  async function loadTelemetry() {
    const res = await window.MewtwoAPI.apiFetch("/api/system/telemetry", {
      method: "GET",
    });
    if (!res.ok) {
      throw new Error(await extractErrorDetail(res, "Error al cargar telemetría"));
    }
    const data = await res.json();
    renderTelemetry(data);
  }

  async function loadServices() {
    const res = await window.MewtwoAPI.apiFetch("/api/system/services", {
      method: "GET",
    });
    if (!res.ok) {
      throw new Error(await extractErrorDetail(res, "Error al cargar servicios"));
    }
    const data = await res.json();
    renderServices(Array.isArray(data.services) ? data.services : []);
  }

  async function refreshAll() {
    if (!isInitialized) buildShell();
    if (isLoading) return;
    isLoading = true;
    if (btnRefresh) {
      btnRefresh.disabled = true;
      btnRefresh.textContent = "Cargando...";
    }
    showError("");

    try {
      const results = await Promise.allSettled([loadTelemetry(), loadServices()]);
      const errors = results
        .filter((r) => r.status === "rejected")
        .map((r) => (r.reason && r.reason.message ? r.reason.message : "Error de red"));
      if (errors.length > 0) {
        showError(errors.join(" · "));
      }
    } finally {
      isLoading = false;
      if (btnRefresh) {
        btnRefresh.disabled = false;
        btnRefresh.textContent = "Actualizar";
      }
    }
  }

  window.addEventListener("mewtwo:authenticated", () => {
    refreshAll();
  });

  window.addEventListener("mewtwo:tabchange", (ev) => {
    if (ev && ev.detail && ev.detail.tab === "system") {
      refreshAll();
    }
  });

  window.addEventListener("mewtwo:loggedout", () => {
    inFlightUnits.clear();
    if (telemetryGrid) telemetryGrid.replaceChildren();
    if (quotasList) quotasList.replaceChildren();
    if (servicesList) servicesList.replaceChildren();
    showError("");
  });
})();
