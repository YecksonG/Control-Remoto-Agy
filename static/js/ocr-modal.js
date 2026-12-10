(function () {
  "use strict";

  const MAX_IMAGE_BYTES = 4 * 1024 * 1024;
  const SUPPORTED_MIMES = new Set(["image/jpeg", "image/png", "image/webp"]);
  const CATEGORIAS_GASTO = [
    "servicios",
    "nomina",
    "proveedores",
    "alquiler",
    "mantenimiento",
    "marketing",
    "impuestos",
    "otros",
  ];

  const modalRoot = document.getElementById("ocr-modal-root");
  const fileInput = document.getElementById("invoice-file-input");
  if (!modalRoot || !fileInput) return;

  let state = null;
  let isConfirming = false;

  function todayIso() {
    const d = new Date();
    const yyyy = d.getFullYear();
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const dd = String(d.getDate()).padStart(2, "0");
    return yyyy + "-" + mm + "-" + dd;
  }

  function normalizeMime(rawMime) {
    const base = String(rawMime || "").split(";")[0].trim().toLowerCase();
    return base === "image/jpg" ? "image/jpeg" : base;
  }

  function openModal() {
    modalRoot.className = "ocr-modal-backdrop";
    modalRoot.setAttribute("aria-hidden", "false");
  }

  function closeModal() {
    if (isConfirming) return;
    modalRoot.className = "hidden";
    modalRoot.setAttribute("aria-hidden", "true");
    modalRoot.replaceChildren();
    state = null;
    fileInput.value = "";
  }

  async function extractErrorDetail(res, fallback) {
    try {
      const data = await res.json();
      if (data && typeof data.detail === "string" && data.detail.trim()) {
        return data.detail;
      }
      if (data && Array.isArray(data.detail) && data.detail.length > 0) {
        const first = data.detail[0];
        if (first && typeof first.msg === "string") {
          return first.msg;
        }
      }
    } catch (_) {
      // Ignore parse error
    }
    return fallback + " (" + res.status + ")";
  }

  function normalizeImageFile(file) {
    return new Promise((resolve, reject) => {
      const mime = normalizeMime(file.type);
      if (SUPPORTED_MIMES.has(mime) && file.size <= MAX_IMAGE_BYTES) {
        resolve({ blob: file, mimeType: mime, filename: file.name || "factura.jpg" });
        return;
      }

      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => {
        URL.revokeObjectURL(url);
        const maxDim = 1920;
        let w = img.naturalWidth || img.width;
        let h = img.naturalHeight || img.height;
        if (w > maxDim || h > maxDim) {
          const ratio = Math.min(maxDim / w, maxDim / h);
          w = Math.max(1, Math.round(w * ratio));
          h = Math.max(1, Math.round(h * ratio));
        }

        const canvas = document.createElement("canvas");
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext("2d");
        if (!ctx) {
          reject(new Error("No se pudo procesar la imagen en el navegador."));
          return;
        }
        ctx.drawImage(img, 0, 0, w, h);

        canvas.toBlob(
          (blob) => {
            if (!blob) {
              reject(new Error("No se pudo comprimir la imagen."));
              return;
            }
            if (blob.size > MAX_IMAGE_BYTES) {
              reject(new Error("La imagen supera el límite de 4 MB incluso comprimida."));
              return;
            }
            resolve({ blob, mimeType: "image/jpeg", filename: "factura.jpg" });
          },
          "image/jpeg",
          0.82
        );
      };
      img.onerror = () => {
        URL.revokeObjectURL(url);
        if (file.size > MAX_IMAGE_BYTES) {
          reject(new Error("La imagen supera el límite de 4 MB."));
        } else {
          reject(new Error("Formato de imagen no soportado. Usa JPEG, PNG o WEBP."));
        }
      };
      img.src = url;
    });
  }

  function renderLoadingModal(message) {
    openModal();
    modalRoot.replaceChildren();

    const dialog = document.createElement("div");
    dialog.className = "ocr-modal-card";
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");

    const title = document.createElement("h2");
    title.className = "panel-title";
    title.textContent = "Procesando factura OCR";

    const msg = document.createElement("p");
    msg.className = "metric-sub";
    msg.textContent = message || "Subiendo y analizando imagen...";

    dialog.appendChild(title);
    dialog.appendChild(msg);
    modalRoot.appendChild(dialog);
  }

  function renderSimpleMessageModal(titleText, messageText, isError) {
    openModal();
    modalRoot.replaceChildren();

    const dialog = document.createElement("div");
    dialog.className = "ocr-modal-card";
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");

    const title = document.createElement("h2");
    title.className = "panel-title";
    title.textContent = titleText;

    const msg = document.createElement("div");
    msg.className = isError ? "panel-alert" : "panel-success";
    msg.textContent = messageText;

    const btnClose = document.createElement("button");
    btnClose.type = "button";
    btnClose.className = "btn-primary";
    btnClose.textContent = "Cerrar";
    btnClose.addEventListener("click", closeModal);

    dialog.appendChild(title);
    dialog.appendChild(msg);
    dialog.appendChild(btnClose);
    modalRoot.appendChild(dialog);
  }

  function buildInitialState(ocrResponse) {
    const preview = ocrResponse.preview || {};
    const totales = preview.totales || {};
    const prov = preview.proveedor || {};
    const rawItems = Array.isArray(preview.items) ? preview.items : [];
    const tasaBcv = Number(preview.tasa_bcv) > 0 ? Number(preview.tasa_bcv) : 1;

    const items = rawItems.map((it) => ({
      insumo_id: it.insumo_id || "",
      insumo_nombre: String(it.nombre_extraido || ""),
      cantidad_comprada: Number(it.cantidad) > 0 ? Number(it.cantidad) : 1,
      unidad_compra: String(it.unidad || it.unidad_base || "und"),
      factor_conversion: 1,
      total_usd:
        Number(it.monto_usd) > 0
          ? Number(it.monto_usd)
          : Number(it.monto_extraido) > 0
            ? Number(it.monto_extraido)
            : 1,
      crear_insumo: Boolean(it.es_nuevo),
      categoria_sugerida: String(it.categoria_sugerida || "General"),
    }));

    const totalUsdFromPreview =
      Number(totales.total_usd) > 0
        ? Number(totales.total_usd)
        : items.reduce((acc, it) => acc + (Number(it.total_usd) || 0), 0) || 1;

    const totalBsFromPreview =
      typeof totales.total_bs === "number" && totales.total_bs >= 0
        ? Number(totales.total_bs)
        : Number((totalUsdFromPreview * tasaBcv).toFixed(2));

    const firstDesc =
      items.length > 0
        ? items.map((i) => i.insumo_nombre).filter(Boolean).slice(0, 3).join(", ")
        : prov.nombre
          ? "Factura " + prov.nombre
          : "Gasto general";

    return {
      draftId: ocrResponse.draft_id,
      mode:
        preview.mode_suggestion === "gasto_general"
          ? "gasto_general"
          : "compra_insumos",
      preview,
      errorMsg: "",
      compra: {
        fecha: String(preview.fecha || todayIso()),
        proveedor_id: prov.id ? String(prov.id) : "",
        create_new_proveedor: !prov.id && Boolean(prov.nombre),
        new_proveedor_nombre: String(prov.nombre || ""),
        new_proveedor_rif: String(prov.rif || ""),
        tasa_bcv: tasaBcv,
        numero_factura: String(preview.numero_factura || ""),
        cuenta_id: "",
        total_usd: Number(totalUsdFromPreview.toFixed(2)),
        notas: "",
        items,
        gastos_no_inventariables: [],
      },
      gasto: {
        fecha: String(preview.fecha || todayIso()),
        categoria: "otros",
        descripcion: firstDesc,
        monto_usd: Number(totalUsdFromPreview.toFixed(2)),
        monto_bs: totalBsFromPreview,
        tasa_bcv: tasaBcv,
        notas: "",
      },
    };
  }

  function makeField(labelText, inputEl) {
    const wrap = document.createElement("label");
    wrap.className = "ocr-field";
    const lbl = document.createElement("span");
    lbl.className = "ocr-field-label";
    lbl.textContent = labelText;
    wrap.appendChild(lbl);
    wrap.appendChild(inputEl);
    return wrap;
  }

  function recalculateCompraTotal() {
    if (!state) return;
    const itemsSum = state.compra.items.reduce(
      (acc, it) => acc + (Number(it.total_usd) || 0),
      0
    );
    const gastosSum = state.compra.gastos_no_inventariables.reduce(
      (acc, g) => acc + (Number(g.total_usd) || 0),
      0
    );
    const total = itemsSum + gastosSum;
    if (total > 0) {
      state.compra.total_usd = Number(total.toFixed(2));
    }
  }

  function renderEditorModal() {
    if (!state) return;
    openModal();
    modalRoot.replaceChildren();

    const dialog = document.createElement("div");
    dialog.className = "ocr-modal-card";
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");

    // Header
    const header = document.createElement("div");
    header.className = "ocr-modal-header";

    const title = document.createElement("h2");
    title.className = "panel-title";
    title.textContent = "Revisar Factura OCR";

    const btnCancel = document.createElement("button");
    btnCancel.type = "button";
    btnCancel.className = "btn-secondary";
    btnCancel.textContent = "Cancelar";
    btnCancel.disabled = isConfirming;
    btnCancel.addEventListener("click", closeModal);

    header.appendChild(title);
    header.appendChild(btnCancel);
    dialog.appendChild(header);

    // Mode Switcher
    const modeBar = document.createElement("div");
    modeBar.className = "segmented-control";

    const btnCompra = document.createElement("button");
    btnCompra.type = "button";
    btnCompra.className = "segmented-btn";
    btnCompra.setAttribute(
      "aria-selected",
      state.mode === "compra_insumos" ? "true" : "false"
    );
    btnCompra.textContent = "Compra de Insumos";
    btnCompra.disabled = isConfirming;
    btnCompra.addEventListener("click", () => {
      state.mode = "compra_insumos";
      state.errorMsg = "";
      renderEditorModal();
    });

    const btnGasto = document.createElement("button");
    btnGasto.type = "button";
    btnGasto.className = "segmented-btn";
    btnGasto.setAttribute(
      "aria-selected",
      state.mode === "gasto_general" ? "true" : "false"
    );
    btnGasto.textContent = "Gasto General";
    btnGasto.disabled = isConfirming;
    btnGasto.addEventListener("click", () => {
      state.mode = "gasto_general";
      state.errorMsg = "";
      renderEditorModal();
    });

    modeBar.appendChild(btnCompra);
    modeBar.appendChild(btnGasto);
    dialog.appendChild(modeBar);

    if (state.errorMsg) {
      const errEl = document.createElement("div");
      errEl.className = "panel-alert";
      errEl.setAttribute("role", "alert");
      errEl.textContent = state.errorMsg;
      dialog.appendChild(errEl);
    }

    const body = document.createElement("div");
    body.className = "ocr-modal-body";

    if (state.mode === "compra_insumos") {
      renderCompraForm(body);
    } else {
      renderGastoForm(body);
    }
    dialog.appendChild(body);

    // Footer with 1-tap Confirm
    const footer = document.createElement("div");
    footer.className = "ocr-modal-footer";

    const btnConfirm = document.createElement("button");
    btnConfirm.type = "button";
    btnConfirm.className = "btn-primary btn-confirm-ocr";
    btnConfirm.disabled = isConfirming;
    btnConfirm.textContent = isConfirming ? "Confirmando..." : "Confirmar Factura";
    btnConfirm.addEventListener("click", handleConfirmSubmit);

    footer.appendChild(btnConfirm);
    dialog.appendChild(footer);
    modalRoot.appendChild(dialog);
  }

  function renderCompraForm(container) {
    const c = state.compra;
    const proveedores = Array.isArray(state.preview.proveedores_disponibles)
      ? state.preview.proveedores_disponibles
      : [];

    const provSelect = document.createElement("select");
    provSelect.className = "field-select";
    const emptyOpt = document.createElement("option");
    emptyOpt.value = "";
    emptyOpt.textContent = "-- Sin proveedor / Nuevo --";
    provSelect.appendChild(emptyOpt);

    for (const p of proveedores) {
      const opt = document.createElement("option");
      opt.value = String(p.id || "");
      opt.textContent = String(p.nombre || p.id || "");
      provSelect.appendChild(opt);
    }
    provSelect.value = c.proveedor_id || "";
    provSelect.addEventListener("change", () => {
      c.proveedor_id = provSelect.value;
      if (c.proveedor_id) {
        c.create_new_proveedor = false;
      }
      renderEditorModal();
    });
    container.appendChild(makeField("Proveedor registrado", provSelect));

    const newProvToggle = document.createElement("label");
    newProvToggle.className = "toggle-pill";
    const newProvCb = document.createElement("input");
    newProvCb.type = "checkbox";
    newProvCb.checked = c.create_new_proveedor;
    newProvCb.addEventListener("change", () => {
      c.create_new_proveedor = newProvCb.checked;
      if (c.create_new_proveedor) c.proveedor_id = "";
      renderEditorModal();
    });
    const newProvSpan = document.createElement("span");
    newProvSpan.textContent = "Crear proveedor nuevo";
    newProvToggle.appendChild(newProvCb);
    newProvToggle.appendChild(newProvSpan);
    container.appendChild(newProvToggle);

    if (c.create_new_proveedor) {
      const row = document.createElement("div");
      row.className = "ocr-grid-2";

      const nameIn = document.createElement("input");
      nameIn.type = "text";
      nameIn.className = "field-input";
      nameIn.value = c.new_proveedor_nombre;
      nameIn.placeholder = "Nombre proveedor";
      nameIn.addEventListener("input", () => {
        c.new_proveedor_nombre = nameIn.value;
      });

      const rifIn = document.createElement("input");
      rifIn.type = "text";
      rifIn.className = "field-input";
      rifIn.value = c.new_proveedor_rif;
      rifIn.placeholder = "RIF (opcional)";
      rifIn.addEventListener("input", () => {
        c.new_proveedor_rif = rifIn.value;
      });

      row.appendChild(makeField("Nombre proveedor", nameIn));
      row.appendChild(makeField("RIF", rifIn));
      container.appendChild(row);
    }

    const metaRow = document.createElement("div");
    metaRow.className = "ocr-grid-2";

    const fechaIn = document.createElement("input");
    fechaIn.type = "date";
    fechaIn.className = "field-input";
    fechaIn.value = c.fecha;
    fechaIn.addEventListener("input", () => {
      c.fecha = fechaIn.value;
    });

    const tasaIn = document.createElement("input");
    tasaIn.type = "number";
    tasaIn.step = "any";
    tasaIn.min = "0.01";
    tasaIn.className = "field-input";
    tasaIn.value = String(c.tasa_bcv);
    tasaIn.addEventListener("input", () => {
      c.tasa_bcv = parseFloat(tasaIn.value) || 0;
    });

    metaRow.appendChild(makeField("Fecha", fechaIn));
    metaRow.appendChild(makeField("Tasa BCV", tasaIn));
    container.appendChild(metaRow);

    const metaRow2 = document.createElement("div");
    metaRow2.className = "ocr-grid-2";

    const factIn = document.createElement("input");
    factIn.type = "text";
    factIn.className = "field-input";
    factIn.value = c.numero_factura;
    factIn.placeholder = "N° Factura";
    factIn.addEventListener("input", () => {
      c.numero_factura = factIn.value;
    });

    const totalIn = document.createElement("input");
    totalIn.type = "number";
    totalIn.step = "any";
    totalIn.min = "0.01";
    totalIn.className = "field-input";
    totalIn.value = String(c.total_usd);
    totalIn.addEventListener("input", () => {
      c.total_usd = parseFloat(totalIn.value) || 0;
    });

    metaRow2.appendChild(makeField("Número factura", factIn));
    metaRow2.appendChild(makeField("Total USD", totalIn));
    container.appendChild(metaRow2);

    // Items list
    const itemsHead = document.createElement("div");
    itemsHead.className = "ocr-section-row";
    const itemsTitle = document.createElement("h3");
    itemsTitle.className = "section-heading";
    itemsTitle.textContent = "Ítems (" + c.items.length + ")";
    const btnAddItem = document.createElement("button");
    btnAddItem.type = "button";
    btnAddItem.className = "btn-secondary";
    btnAddItem.textContent = "+ Ítem";
    btnAddItem.addEventListener("click", () => {
      c.items.push({
        insumo_id: "",
        insumo_nombre: "",
        cantidad_comprada: 1,
        unidad_compra: "und",
        factor_conversion: 1,
        total_usd: 1,
        crear_insumo: true,
        categoria_sugerida: "General",
      });
      recalculateCompraTotal();
      renderEditorModal();
    });
    itemsHead.appendChild(itemsTitle);
    itemsHead.appendChild(btnAddItem);
    container.appendChild(itemsHead);

    c.items.forEach((item, idx) => {
      const card = document.createElement("div");
      card.className = "ocr-item-card";

      const topRow = document.createElement("div");
      topRow.className = "ocr-item-top";

      const nameIn = document.createElement("input");
      nameIn.type = "text";
      nameIn.className = "field-input";
      nameIn.placeholder = "Nombre del insumo";
      nameIn.value = item.insumo_nombre;
      nameIn.addEventListener("input", () => {
        item.insumo_nombre = nameIn.value;
      });

      const btnDel = document.createElement("button");
      btnDel.type = "button";
      btnDel.className = "btn-danger";
      btnDel.textContent = "×";
      btnDel.setAttribute("aria-label", "Eliminar ítem");
      btnDel.addEventListener("click", () => {
        c.items.splice(idx, 1);
        recalculateCompraTotal();
        renderEditorModal();
      });

      topRow.appendChild(nameIn);
      topRow.appendChild(btnDel);
      card.appendChild(topRow);

      const numsRow = document.createElement("div");
      numsRow.className = "ocr-grid-3";

      const qtyIn = document.createElement("input");
      qtyIn.type = "number";
      qtyIn.step = "any";
      qtyIn.min = "0.001";
      qtyIn.className = "field-input";
      qtyIn.value = String(item.cantidad_comprada);
      qtyIn.addEventListener("input", () => {
        item.cantidad_comprada = parseFloat(qtyIn.value) || 0;
      });

      const unitIn = document.createElement("input");
      unitIn.type = "text";
      unitIn.className = "field-input";
      unitIn.value = item.unidad_compra;
      unitIn.addEventListener("input", () => {
        item.unidad_compra = unitIn.value;
      });

      const usdIn = document.createElement("input");
      usdIn.type = "number";
      usdIn.step = "any";
      usdIn.min = "0.01";
      usdIn.className = "field-input";
      usdIn.value = String(item.total_usd);
      usdIn.addEventListener("input", () => {
        item.total_usd = parseFloat(usdIn.value) || 0;
        recalculateCompraTotal();
        totalIn.value = String(c.total_usd);
      });

      numsRow.appendChild(makeField("Cant.", qtyIn));
      numsRow.appendChild(makeField("Unidad", unitIn));
      numsRow.appendChild(makeField("Total $", usdIn));
      card.appendChild(numsRow);
      container.appendChild(card);
    });

    // Gastos no inventariables
    const gniHead = document.createElement("div");
    gniHead.className = "ocr-section-row";
    const gniTitle = document.createElement("h3");
    gniTitle.className = "section-heading";
    gniTitle.textContent =
      "Gastos no inventariables (" + c.gastos_no_inventariables.length + ")";
    const btnAddGni = document.createElement("button");
    btnAddGni.type = "button";
    btnAddGni.className = "btn-secondary";
    btnAddGni.textContent = "+ Gasto";
    btnAddGni.addEventListener("click", () => {
      c.gastos_no_inventariables.push({ nombre: "", total_usd: 1 });
      recalculateCompraTotal();
      renderEditorModal();
    });
    gniHead.appendChild(gniTitle);
    gniHead.appendChild(btnAddGni);
    container.appendChild(gniHead);

    c.gastos_no_inventariables.forEach((gni, idx) => {
      const card = document.createElement("div");
      card.className = "ocr-item-card";

      const row = document.createElement("div");
      row.className = "ocr-gni-row";

      const nameIn = document.createElement("input");
      nameIn.type = "text";
      nameIn.className = "field-input";
      nameIn.placeholder = "Descripción (ej. Flete)";
      nameIn.value = gni.nombre;
      nameIn.addEventListener("input", () => {
        gni.nombre = nameIn.value;
      });

      const usdIn = document.createElement("input");
      usdIn.type = "number";
      usdIn.step = "any";
      usdIn.min = "0.01";
      usdIn.className = "field-input";
      usdIn.value = String(gni.total_usd);
      usdIn.addEventListener("input", () => {
        gni.total_usd = parseFloat(usdIn.value) || 0;
        recalculateCompraTotal();
        totalIn.value = String(c.total_usd);
      });

      const btnDel = document.createElement("button");
      btnDel.type = "button";
      btnDel.className = "btn-danger";
      btnDel.textContent = "×";
      btnDel.addEventListener("click", () => {
        c.gastos_no_inventariables.splice(idx, 1);
        recalculateCompraTotal();
        renderEditorModal();
      });

      row.appendChild(nameIn);
      row.appendChild(usdIn);
      row.appendChild(btnDel);
      card.appendChild(row);
      container.appendChild(card);
    });
  }

  function renderGastoForm(container) {
    const g = state.gasto;

    const catSelect = document.createElement("select");
    catSelect.className = "field-select";
    for (const cat of CATEGORIAS_GASTO) {
      const opt = document.createElement("option");
      opt.value = cat;
      opt.textContent = cat.charAt(0).toUpperCase() + cat.slice(1);
      catSelect.appendChild(opt);
    }
    catSelect.value = g.categoria;
    catSelect.addEventListener("change", () => {
      g.categoria = catSelect.value;
    });
    container.appendChild(makeField("Categoría", catSelect));

    const descIn = document.createElement("input");
    descIn.type = "text";
    descIn.className = "field-input";
    descIn.value = g.descripcion;
    descIn.placeholder = "Descripción del gasto";
    descIn.addEventListener("input", () => {
      g.descripcion = descIn.value;
    });
    container.appendChild(makeField("Descripción", descIn));

    const row1 = document.createElement("div");
    row1.className = "ocr-grid-2";

    const usdIn = document.createElement("input");
    usdIn.type = "number";
    usdIn.step = "any";
    usdIn.min = "0.01";
    usdIn.className = "field-input";
    usdIn.value = String(g.monto_usd);

    const bsIn = document.createElement("input");
    bsIn.type = "number";
    bsIn.step = "any";
    bsIn.min = "0";
    bsIn.className = "field-input";
    bsIn.value = g.monto_bs !== null ? String(g.monto_bs) : "";

    usdIn.addEventListener("input", () => {
      g.monto_usd = parseFloat(usdIn.value) || 0;
      if (g.tasa_bcv > 0) {
        g.monto_bs = Number((g.monto_usd * g.tasa_bcv).toFixed(2));
        bsIn.value = String(g.monto_bs);
      }
    });
    bsIn.addEventListener("input", () => {
      g.monto_bs = bsIn.value === "" ? null : parseFloat(bsIn.value);
    });

    row1.appendChild(makeField("Monto USD", usdIn));
    row1.appendChild(makeField("Monto Bs", bsIn));
    container.appendChild(row1);

    const row2 = document.createElement("div");
    row2.className = "ocr-grid-2";

    const tasaIn = document.createElement("input");
    tasaIn.type = "number";
    tasaIn.step = "any";
    tasaIn.min = "0.01";
    tasaIn.className = "field-input";
    tasaIn.value = g.tasa_bcv !== null ? String(g.tasa_bcv) : "";
    tasaIn.addEventListener("input", () => {
      g.tasa_bcv = tasaIn.value === "" ? null : parseFloat(tasaIn.value);
    });

    const fechaIn = document.createElement("input");
    fechaIn.type = "date";
    fechaIn.className = "field-input";
    fechaIn.value = g.fecha;
    fechaIn.addEventListener("input", () => {
      g.fecha = fechaIn.value;
    });

    row2.appendChild(makeField("Tasa BCV", tasaIn));
    row2.appendChild(makeField("Fecha", fechaIn));
    container.appendChild(row2);

    const notasIn = document.createElement("textarea");
    notasIn.className = "field-textarea";
    notasIn.rows = 2;
    notasIn.value = g.notas;
    notasIn.placeholder = "Notas adicionales (opcional)";
    notasIn.addEventListener("input", () => {
      g.notas = notasIn.value;
    });
    container.appendChild(makeField("Notas", notasIn));
  }

  function buildConfirmPayload() {
    if (state.mode === "compra_insumos") {
      const c = state.compra;
      if (!c.fecha) throw new Error("La fecha es obligatoria.");
      if (!(c.tasa_bcv > 0)) throw new Error("La tasa BCV debe ser mayor a 0.");
      if (!(c.total_usd > 0)) throw new Error("El total USD debe ser mayor a 0.");
      if (c.items.length === 0 && c.gastos_no_inventariables.length === 0) {
        throw new Error("Agrega al menos un ítem o un gasto no inventariable.");
      }

      const items = c.items.map((it, idx) => {
        const nombre = String(it.insumo_nombre || "").trim();
        const unidad = String(it.unidad_compra || "").trim();
        if (!nombre) throw new Error("El ítem #" + (idx + 1) + " requiere nombre.");
        if (!unidad) throw new Error("El ítem #" + (idx + 1) + " requiere unidad.");
        if (!(it.cantidad_comprada > 0)) {
          throw new Error("El ítem #" + (idx + 1) + " requiere cantidad > 0.");
        }
        if (!(it.total_usd > 0)) {
          throw new Error("El ítem #" + (idx + 1) + " requiere total USD > 0.");
        }
        return {
          insumo_id: it.insumo_id || null,
          insumo_nombre: nombre,
          cantidad_comprada: Number(it.cantidad_comprada),
          unidad_compra: unidad,
          factor_conversion: Number(it.factor_conversion) || 1.0,
          total_usd: Number(it.total_usd),
          crear_insumo: Boolean(it.crear_insumo),
          categoria_sugerida: it.categoria_sugerida || null,
        };
      });

      const gastos = c.gastos_no_inventariables.map((gni, idx) => {
        const nombre = String(gni.nombre || "").trim();
        if (!nombre) {
          throw new Error("El gasto no inventariable #" + (idx + 1) + " requiere nombre.");
        }
        if (!(gni.total_usd > 0)) {
          throw new Error("El gasto #" + (idx + 1) + " requiere total USD > 0.");
        }
        return { nombre, total_usd: Number(gni.total_usd) };
      });

      let createProveedor = null;
      if (c.create_new_proveedor) {
        const pName = String(c.new_proveedor_nombre || "").trim();
        if (pName.length < 2) {
          throw new Error("El nombre del proveedor nuevo debe tener al menos 2 caracteres.");
        }
        createProveedor = {
          nombre: pName,
          rif: String(c.new_proveedor_rif || "").trim() || null,
        };
      }

      return {
        draft_id: state.draftId,
        mode: "compra_insumos",
        create_proveedor: createProveedor,
        payload: {
          fecha: c.fecha,
          proveedor_id: c.proveedor_id || null,
          tasa_bcv: Number(c.tasa_bcv),
          total_usd: Number(c.total_usd),
          numero_factura: String(c.numero_factura || "").trim() || null,
          notas: String(c.notas || "").trim() || null,
          items,
          gastos_no_inventariables: gastos,
        },
      };
    }

    const g = state.gasto;
    if (!g.fecha) throw new Error("La fecha es obligatoria.");
    if (!String(g.descripcion || "").trim()) {
      throw new Error("La descripción es obligatoria.");
    }
    if (!(g.monto_usd > 0)) {
      throw new Error("El monto USD debe ser mayor a 0.");
    }

    if (g.monto_bs !== null && (!Number.isFinite(g.monto_bs) || g.monto_bs < 0)) {
      throw new Error("El monto Bs debe ser mayor o igual a 0.");
    }
    if (g.tasa_bcv !== null && (!Number.isFinite(g.tasa_bcv) || g.tasa_bcv <= 0)) {
      throw new Error("La tasa BCV debe ser mayor a 0.");
    }

    return {
      draft_id: state.draftId,
      mode: "gasto_general",
      payload: {
        fecha: g.fecha,
        categoria: g.categoria,
        descripcion: String(g.descripcion).trim(),
        monto_usd: Number(g.monto_usd),
        monto_bs:
          typeof g.monto_bs === "number" && Number.isFinite(g.monto_bs)
            ? g.monto_bs
            : null,
        tasa_bcv:
          typeof g.tasa_bcv === "number" && Number.isFinite(g.tasa_bcv)
            ? g.tasa_bcv
            : null,
        notas: String(g.notas || "").trim() || null,
      },
    };
  }

  async function handleConfirmSubmit() {
    if (!state || isConfirming) return;

    let body;
    try {
      body = buildConfirmPayload();
    } catch (err) {
      state.errorMsg = err && err.message ? err.message : "Datos inválidos.";
      renderEditorModal();
      return;
    }

    isConfirming = true;
    state.errorMsg = "";
    renderEditorModal();

    try {
      const res = await window.MewtwoAPI.apiFetch("/api/invoices/confirm", {
        method: "POST",
        body: JSON.stringify(body),
      });

      if (res.ok) {
        const data = await res.json();
        const confirmedId = String(data.draft_id || state.draftId);
        isConfirming = false;
        state = null;
        renderSimpleMessageModal(
          "Factura Confirmada",
          "Borrador " +
            confirmedId +
            " registrado exitosamente en La Parada del Sabor.",
          false
        );
        return;
      }

      let msg = await extractErrorDetail(res, "Error al confirmar factura");
      if (res.status === 409) {
        msg = "Conflicto (409): " + msg;
      } else if (res.status === 502 || res.status === 503 || res.status === 504) {
        msg = "Servicio La Parada del Sabor no disponible (" + res.status + "): " + msg;
      }
      state.errorMsg = msg;
    } catch (_) {
      state.errorMsg = "Error de red al confirmar la factura.";
    } finally {
      isConfirming = false;
      if (state) {
        renderEditorModal();
      }
    }
  }

  fileInput.addEventListener("change", async () => {
    const file = fileInput.files && fileInput.files[0];
    if (!file) return;

    renderLoadingModal("Validando y subiendo imagen...");

    try {
      const normalized = await normalizeImageFile(file);
      const formData = new FormData();
      formData.append("file", normalized.blob, normalized.filename);
      formData.append("mime_type", normalized.mimeType);

      const res = await window.MewtwoAPI.apiFetch("/api/invoices/ocr", {
        method: "POST",
        body: formData,
      });

      if (!res.ok) {
        const detail = await extractErrorDetail(res, "Error en OCR");
        renderSimpleMessageModal("Error OCR", detail, true);
        return;
      }

      const data = await res.json();
      state = buildInitialState(data);
      renderEditorModal();
    } catch (err) {
      const msg =
        err && err.message
          ? err.message
          : "No se pudo procesar la imagen de la factura.";
      renderSimpleMessageModal("Error OCR", msg, true);
    }
  });

  window.addEventListener("mewtwo:loggedout", () => {
    isConfirming = false;
    closeModal();
  });
})();
