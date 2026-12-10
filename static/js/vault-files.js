(function () {
  "use strict";

  const root = document.getElementById("vault-panel-root");
  if (!root) return;

  let isInitialized = false;
  let activeSubTab = "vault";
  let currentFilePath = "";
  let vaultLoadedOnce = false;
  let filesLoadedOnce = false;

  let errorBanner = null;
  let tabBtnVault = null;
  let tabBtnFiles = null;
  let vaultSection = null;
  let filesSection = null;

  let vaultSearchForm = null;
  let vaultSearchInput = null;
  let vaultResultsList = null;
  let vaultReaderBox = null;
  let vaultReaderTitle = null;
  let vaultReaderPath = null;
  let vaultReaderBody = null;

  let filesBreadcrumbs = null;
  let filesList = null;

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
      // Ignore parse errors
    }
    return fallback + " (" + res.status + ")";
  }

  function formatBytes(bytes) {
    if (typeof bytes !== "number" || !Number.isFinite(bytes)) return "";
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
    return (bytes / (1024 * 1024)).toFixed(1) + " MB";
  }

  function renderMarkdownSafe(targetEl, markdownText) {
    if (!targetEl) return;
    const text = typeof markdownText === "string" ? markdownText : "";
    if (window.DOMPurify && window.marked && typeof window.marked.parse === "function") {
      targetEl.classList.remove("plain-fallback");
      const rawHtml = window.marked.parse(text, { breaks: true, gfm: true });
      targetEl.innerHTML = window.DOMPurify.sanitize(rawHtml);
    } else {
      targetEl.classList.add("plain-fallback");
      targetEl.textContent = text;
    }
  }

  function switchSubTab(tab) {
    activeSubTab = tab;
    if (tabBtnVault) {
      tabBtnVault.setAttribute("aria-selected", tab === "vault" ? "true" : "false");
    }
    if (tabBtnFiles) {
      tabBtnFiles.setAttribute("aria-selected", tab === "files" ? "true" : "false");
    }
    if (vaultSection) {
      vaultSection.classList.toggle("hidden", tab !== "vault");
    }
    if (filesSection) {
      filesSection.classList.toggle("hidden", tab !== "files");
    }
    showError("");

    if (tab === "vault" && !vaultLoadedOnce) {
      searchVault(vaultSearchInput ? vaultSearchInput.value : "");
    } else if (tab === "files" && !filesLoadedOnce) {
      listFiles(currentFilePath);
    }
  }

  function buildShell() {
    root.className = "panel-scroll";
    root.replaceChildren();

    const header = document.createElement("div");
    header.className = "panel-header";

    const title = document.createElement("h2");
    title.className = "panel-title";
    title.textContent = "Vault y Archivos";

    const switcher = document.createElement("div");
    switcher.className = "segmented-control";
    switcher.setAttribute("role", "tablist");

    tabBtnVault = document.createElement("button");
    tabBtnVault.type = "button";
    tabBtnVault.className = "segmented-btn";
    tabBtnVault.setAttribute("role", "tab");
    tabBtnVault.setAttribute("aria-selected", "true");
    tabBtnVault.textContent = "Notas Vault";
    tabBtnVault.addEventListener("click", () => switchSubTab("vault"));

    tabBtnFiles = document.createElement("button");
    tabBtnFiles.type = "button";
    tabBtnFiles.className = "segmented-btn";
    tabBtnFiles.setAttribute("role", "tab");
    tabBtnFiles.setAttribute("aria-selected", "false");
    tabBtnFiles.textContent = "Archivos";
    tabBtnFiles.addEventListener("click", () => switchSubTab("files"));

    switcher.appendChild(tabBtnVault);
    switcher.appendChild(tabBtnFiles);
    header.appendChild(title);
    header.appendChild(switcher);

    errorBanner = document.createElement("div");
    errorBanner.className = "panel-alert hidden";
    errorBanner.setAttribute("role", "alert");

    // Vault Section
    vaultSection = document.createElement("div");
    vaultSection.className = "subpanel-stack";

    vaultSearchForm = document.createElement("form");
    vaultSearchForm.className = "search-bar";
    vaultSearchForm.addEventListener("submit", (ev) => {
      ev.preventDefault();
      searchVault(vaultSearchInput ? vaultSearchInput.value : "");
    });

    vaultSearchInput = document.createElement("input");
    vaultSearchInput.type = "search";
    vaultSearchInput.className = "field-input";
    vaultSearchInput.placeholder = "Buscar en ObsidianVault...";
    vaultSearchInput.setAttribute("aria-label", "Buscar notas en Vault");

    const btnSearch = document.createElement("button");
    btnSearch.type = "submit";
    btnSearch.className = "btn-primary";
    btnSearch.textContent = "Buscar";

    vaultSearchForm.appendChild(vaultSearchInput);
    vaultSearchForm.appendChild(btnSearch);

    vaultResultsList = document.createElement("div");
    vaultResultsList.className = "stack-list";

    vaultReaderBox = document.createElement("div");
    vaultReaderBox.className = "note-reader hidden";

    const readerHeader = document.createElement("div");
    readerHeader.className = "note-reader-header";

    const btnBack = document.createElement("button");
    btnBack.type = "button";
    btnBack.className = "btn-secondary";
    btnBack.textContent = "← Volver";
    btnBack.addEventListener("click", () => {
      vaultReaderBox.classList.add("hidden");
      vaultResultsList.classList.remove("hidden");
    });

    const readerMeta = document.createElement("div");
    readerMeta.className = "note-reader-meta";

    vaultReaderTitle = document.createElement("h3");
    vaultReaderTitle.className = "note-reader-title";
    vaultReaderPath = document.createElement("div");
    vaultReaderPath.className = "metric-sub";

    readerMeta.appendChild(vaultReaderTitle);
    readerMeta.appendChild(vaultReaderPath);
    readerHeader.appendChild(btnBack);
    readerHeader.appendChild(readerMeta);

    vaultReaderBody = document.createElement("div");
    vaultReaderBody.className = "markdown-body note-reader-body";

    vaultReaderBox.appendChild(readerHeader);
    vaultReaderBox.appendChild(vaultReaderBody);

    vaultSection.appendChild(vaultSearchForm);
    vaultSection.appendChild(vaultResultsList);
    vaultSection.appendChild(vaultReaderBox);

    // Files Section
    filesSection = document.createElement("div");
    filesSection.className = "subpanel-stack hidden";

    const filesTopBar = document.createElement("div");
    filesTopBar.className = "files-topbar";

    filesBreadcrumbs = document.createElement("nav");
    filesBreadcrumbs.className = "breadcrumbs";
    filesBreadcrumbs.setAttribute("aria-label", "Ruta actual");

    const btnRefreshFiles = document.createElement("button");
    btnRefreshFiles.type = "button";
    btnRefreshFiles.className = "btn-secondary";
    btnRefreshFiles.textContent = "Recargar";
    btnRefreshFiles.addEventListener("click", () => listFiles(currentFilePath));

    filesTopBar.appendChild(filesBreadcrumbs);
    filesTopBar.appendChild(btnRefreshFiles);

    filesList = document.createElement("div");
    filesList.className = "stack-list";

    filesSection.appendChild(filesTopBar);
    filesSection.appendChild(filesList);

    root.appendChild(header);
    root.appendChild(errorBanner);
    root.appendChild(vaultSection);
    root.appendChild(filesSection);

    isInitialized = true;
  }

  async function searchVault(query) {
    if (!isInitialized) buildShell();
    showError("");
    const q = (query || "").trim();

    try {
      const url = "/api/vault/search?q=" + encodeURIComponent(q) + "&limit=50";
      const res = await window.MewtwoAPI.apiFetch(url, { method: "GET" });
      if (!res.ok) {
        showError(await extractErrorDetail(res, "Error al buscar en Vault"));
        return;
      }
      const data = await res.json();
      vaultLoadedOnce = true;
      renderVaultResults(Array.isArray(data.results) ? data.results : []);
    } catch (_) {
      showError("Error de red al buscar en ObsidianVault.");
    }
  }

  function renderVaultResults(results) {
    if (!vaultResultsList || !vaultReaderBox) return;
    vaultReaderBox.classList.add("hidden");
    vaultResultsList.classList.remove("hidden");
    vaultResultsList.replaceChildren();

    if (results.length === 0) {
      const empty = document.createElement("div");
      empty.className = "panel-empty";
      empty.textContent = "No se encontraron notas.";
      vaultResultsList.appendChild(empty);
      return;
    }

    for (const item of results) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "list-item-btn";
      btn.addEventListener("click", () => readVaultNote(item.path));

      const top = document.createElement("div");
      top.className = "list-item-top";

      const nameEl = document.createElement("span");
      nameEl.className = "list-item-title";
      nameEl.textContent = String(item.name || item.path || "Nota");

      const sizeEl = document.createElement("span");
      sizeEl.className = "metric-sub";
      sizeEl.textContent = formatBytes(item.size);

      top.appendChild(nameEl);
      top.appendChild(sizeEl);

      const pathEl = document.createElement("div");
      pathEl.className = "list-item-path";
      pathEl.textContent = String(item.path || "");

      btn.appendChild(top);
      btn.appendChild(pathEl);

      if (item.snippet) {
        const snippetEl = document.createElement("div");
        snippetEl.className = "list-item-snippet";
        snippetEl.textContent = String(item.snippet);
        btn.appendChild(snippetEl);
      }

      vaultResultsList.appendChild(btn);
    }
  }

  async function readVaultNote(notePath) {
    if (!notePath) return;
    showError("");

    try {
      const url = "/api/vault/read?path=" + encodeURIComponent(notePath);
      const res = await window.MewtwoAPI.apiFetch(url, { method: "GET" });
      if (!res.ok) {
        showError(await extractErrorDetail(res, "Error al leer nota"));
        return;
      }
      const data = await res.json();
      if (vaultReaderTitle) {
        vaultReaderTitle.textContent = String(data.name || notePath);
      }
      if (vaultReaderPath) {
        vaultReaderPath.textContent = String(data.path || notePath);
      }
      renderMarkdownSafe(vaultReaderBody, data.content || "");
      vaultResultsList.classList.add("hidden");
      vaultReaderBox.classList.remove("hidden");
    } catch (_) {
      showError("Error de red al leer la nota.");
    }
  }

  function renderBreadcrumbs(relPath) {
    if (!filesBreadcrumbs) return;
    filesBreadcrumbs.replaceChildren();

    const homeBtn = document.createElement("button");
    homeBtn.type = "button";
    homeBtn.className = "crumb-btn";
    homeBtn.textContent = "Inicio";
    homeBtn.addEventListener("click", () => listFiles(""));
    filesBreadcrumbs.appendChild(homeBtn);

    const parts = (relPath || "").split("/").filter(Boolean);
    let acc = "";
    for (const part of parts) {
      const sep = document.createElement("span");
      sep.className = "crumb-sep";
      sep.textContent = "/";
      filesBreadcrumbs.appendChild(sep);

      acc = acc ? acc + "/" + part : part;
      const target = acc;
      const segBtn = document.createElement("button");
      segBtn.type = "button";
      segBtn.className = "crumb-btn";
      segBtn.textContent = part;
      segBtn.addEventListener("click", () => listFiles(target));
      filesBreadcrumbs.appendChild(segBtn);
    }
  }

  async function listFiles(relPath) {
    if (!isInitialized) buildShell();
    showError("");
    const cleanPath = relPath || "";

    try {
      const url = "/api/files/list?path=" + encodeURIComponent(cleanPath);
      const res = await window.MewtwoAPI.apiFetch(url, { method: "GET" });
      if (!res.ok) {
        showError(await extractErrorDetail(res, "Error al listar archivos"));
        return;
      }
      const data = await res.json();
      filesLoadedOnce = true;
      currentFilePath = typeof data.path === "string" ? data.path : cleanPath;
      renderBreadcrumbs(currentFilePath);
      renderFilesList(Array.isArray(data.entries) ? data.entries : []);
    } catch (_) {
      showError("Error de red al listar archivos.");
    }
  }

  function renderFilesList(entries) {
    if (!filesList) return;
    filesList.replaceChildren();

    if (entries.length === 0) {
      const empty = document.createElement("div");
      empty.className = "panel-empty";
      empty.textContent = "Directorio vacío.";
      filesList.appendChild(empty);
      return;
    }

    for (const entry of entries) {
      const row = document.createElement("div");
      row.className = "file-row";

      const mainBtn = document.createElement("button");
      mainBtn.type = "button";
      mainBtn.className = "file-main-btn";

      const nameEl = document.createElement("span");
      nameEl.className = "file-name";
      nameEl.textContent = (entry.is_dir ? "📁 " : "📄 ") + String(entry.name || "");

      const metaEl = document.createElement("span");
      metaEl.className = "metric-sub";
      metaEl.textContent = entry.is_dir ? "Carpeta" : formatBytes(entry.size);

      mainBtn.appendChild(nameEl);
      mainBtn.appendChild(metaEl);

      if (entry.is_dir) {
        mainBtn.addEventListener("click", () => listFiles(entry.path));
      } else {
        mainBtn.addEventListener("click", () => {
          window.location.assign(
            "/api/files/download?path=" + encodeURIComponent(entry.path)
          );
        });
      }

      const dlLink = document.createElement("a");
      dlLink.className = "btn-secondary file-dl-btn";
      dlLink.href = "/api/files/download?path=" + encodeURIComponent(entry.path);
      dlLink.setAttribute("download", "");
      dlLink.setAttribute("rel", "noopener");
      dlLink.textContent = entry.is_dir ? "ZIP" : "Bajar";

      row.appendChild(mainBtn);
      row.appendChild(dlLink);
      filesList.appendChild(row);
    }
  }

  window.addEventListener("mewtwo:authenticated", () => {
    if (!isInitialized) buildShell();
    vaultLoadedOnce = false;
    filesLoadedOnce = false;
  });

  window.addEventListener("mewtwo:tabchange", (ev) => {
    if (ev && ev.detail && ev.detail.tab === "vault") {
      if (!isInitialized) buildShell();
      if (activeSubTab === "vault" && !vaultLoadedOnce) {
        searchVault(vaultSearchInput ? vaultSearchInput.value : "");
      } else if (activeSubTab === "files" && !filesLoadedOnce) {
        listFiles(currentFilePath);
      }
    }
  });

  window.addEventListener("mewtwo:loggedout", () => {
    vaultLoadedOnce = false;
    filesLoadedOnce = false;
    currentFilePath = "";
    if (vaultResultsList) vaultResultsList.replaceChildren();
    if (filesList) filesList.replaceChildren();
    if (vaultReaderBox) vaultReaderBox.classList.add("hidden");
    showError("");
  });
})();
