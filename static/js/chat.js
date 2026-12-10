(function () {
  "use strict";

  const MAX_RECONNECT_ATTEMPTS = 5;

  let conversationHistory = [];

  const selectProject = document.getElementById("select-project");
  const selectModel = document.getElementById("select-model");
  const selectEffort = document.getElementById("select-effort");
  const toggleNotify = document.getElementById("toggle-notify");
  const convBadge = document.getElementById("conv-badge");
  const btnNewChat = document.getElementById("btn-new-chat");
  const btnRenameChat = document.getElementById("btn-rename-chat");
  const selectConversation = document.getElementById("select-conversation");
  const btnToggleControls = document.getElementById("btn-toggle-controls");
  const btnCloseControls = document.getElementById("btn-close-controls");
  const chatControlsBody = document.getElementById("chat-controls-body");
  const controlsSummaryMeta = document.getElementById("controls-summary-meta");
  const chatMessages = document.getElementById("chat-messages");
  const chatEmptyState = document.getElementById("chat-empty-state");
  const chatForm = document.getElementById("chat-form");
  const chatInput = document.getElementById("chat-input");
  const btnSend = document.getElementById("btn-send");
  const btnStop = document.getElementById("btn-stop");
  const btnAttachInvoice = document.getElementById("btn-attach-invoice");
  const invoiceFileInput = document.getElementById("invoice-file-input");
  const wsStatusBadge = document.getElementById("ws-status-badge");
  const wsStatusText = document.getElementById("ws-status-text");

  let activeJobId = null;
  let currentConversationId = null;
  let lastSeq = 0;
  let isTerminal = false;
  let reconnectAttempts = 0;
  let reconnectTimer = null;
  let activeWs = null;
  let activeCardState = null;

  function setWsBadge(state, label) {
    if (wsStatusBadge) {
      wsStatusBadge.setAttribute("data-state", state);
    }
    if (wsStatusText) {
      wsStatusText.textContent = label;
    }
  }

  async function loadConversationsFromServer() {
    try {
      const res = await window.MewtwoAPI.apiFetch("/api/conversations", {
        method: "GET",
      });
      if (!res.ok) return;
      const data = await res.json();
      if (Array.isArray(data.conversations)) {
        conversationHistory = data.conversations.map((c) => ({
          id: c.id,
          name: c.name,
          project: c.workspace || ".",
          updatedAt: c.updated_at || Date.now(),
        }));
        renderConversationSelect();
        if (convBadge) {
          convBadge.textContent = getConversationLabel(currentConversationId);
        }
      }
    } catch (_) {
      // Ignore network errors on background history load
    }
  }

  async function saveConversationToServer(convId, name) {
    try {
      await window.MewtwoAPI.apiFetch(
        `/api/conversations/${encodeURIComponent(convId)}`,
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name,
            workspace: selectProject ? selectProject.value : ".",
          }),
        }
      );
    } catch (_) {
      // Ignore network errors
    }
  }

  function loadConversations() {
    return conversationHistory;
  }

  function saveConversations(list) {
    conversationHistory = list.slice(0, 50);
  }

  function getConversationLabel(convId) {
    if (!convId) return "Nueva sesión";
    const found = loadConversations().find((c) => c.id === convId);
    return (found && found.name) || convId.slice(0, 12);
  }

  function upsertConversation(convId, customName) {
    if (!convId) return;
    const list = loadConversations();
    const idx = list.findIndex((c) => c.id === convId);
    const projectLabel =
      selectProject && selectProject.selectedOptions[0]
        ? selectProject.selectedOptions[0].textContent
        : ".";
    if (idx >= 0) {
      if (customName) list[idx].name = customName;
      list[idx].updatedAt = Date.now();
    } else {
      list.unshift({
        id: convId,
        name: customName || `${projectLabel} · ${convId.slice(0, 6)}`,
        project: selectProject ? selectProject.value : ".",
        updatedAt: Date.now(),
      });
    }
    saveConversations(list);
    renderConversationSelect();
  }

  function renderConversationSelect() {
    if (!selectConversation) return;
    const list = loadConversations();
    selectConversation.replaceChildren();
    const newOpt = document.createElement("option");
    newOpt.value = "";
    newOpt.textContent = "+ Nueva conversación";
    selectConversation.appendChild(newOpt);

    for (const item of list) {
      const opt = document.createElement("option");
      opt.value = item.id;
      opt.textContent = item.name || item.id.slice(0, 12);
      selectConversation.appendChild(opt);
    }
    selectConversation.value = currentConversationId || "";
  }

  function updateControlsSummary() {
    if (!controlsSummaryMeta) return;
    const proj =
      selectProject && selectProject.selectedOptions[0]
        ? selectProject.selectedOptions[0].textContent
        : ".";
    const model = selectModel ? selectModel.value : "";
    const effort = selectEffort ? selectEffort.value : "";
    controlsSummaryMeta.textContent = `${proj} · ${model} (${effort})`;
  }

  function setControlsOpen(isOpen) {
    if (!chatControlsBody || !btnToggleControls) return;
    chatControlsBody.classList.toggle("hidden", !isOpen);
    btnToggleControls.setAttribute("aria-expanded", String(isOpen));
  }

  function setConversationId(convId) {
    currentConversationId = convId || null;
    if (currentConversationId) {
      upsertConversation(currentConversationId);
    }
    if (convBadge) {
      convBadge.textContent = getConversationLabel(currentConversationId);
      convBadge.title = currentConversationId || "Nueva sesión";
    }
    if (selectConversation) {
      selectConversation.value = currentConversationId || "";
    }
  }

  function setGeneratingUI(isGenerating) {
    if (btnSend) {
      btnSend.disabled = isGenerating;
      btnSend.classList.toggle("hidden", isGenerating);
    }
    if (btnStop) {
      btnStop.disabled = !isGenerating;
      btnStop.classList.toggle("hidden", !isGenerating);
    }
    if (btnToggleControls) {
    btnToggleControls.addEventListener("click", () => {
      const isOpen = btnToggleControls.getAttribute("aria-expanded") === "true";
      setControlsOpen(!isOpen);
    });
  }

  if (btnCloseControls) {
    btnCloseControls.addEventListener("click", () => setControlsOpen(false));
  }

  [selectProject, selectModel, selectEffort].forEach((el) => {
    if (el) el.addEventListener("change", updateControlsSummary);
  });

  if (selectConversation) {
    selectConversation.addEventListener("change", () => {
      if (activeJobId) return;
      const chosenId = selectConversation.value || null;
      if (chosenId) {
        const entry = loadConversations().find((c) => c.id === chosenId);
        if (
          entry &&
          entry.project &&
          selectProject &&
          Array.from(selectProject.options).some((o) => o.value === entry.project)
        ) {
          selectProject.value = entry.project;
          updateControlsSummary();
        }
      }
      setConversationId(chosenId);
    });
  }

  if (btnRenameChat) {
    btnRenameChat.addEventListener("click", () => {
      if (!currentConversationId) {
        window.alert("Inicia una conversación primero para poder nombrarla.");
        return;
      }
      const currentName = getConversationLabel(currentConversationId);
      const nextName = window.prompt("Nombre de la conversación:", currentName);
      if (nextName && nextName.trim()) {
        const cleanName = nextName.trim();
        upsertConversation(currentConversationId, cleanName);
        setConversationId(currentConversationId);
        saveConversationToServer(currentConversationId, cleanName);
      }
    });
  }

  renderConversationSelect();
  updateControlsSummary();

  if (btnNewChat) {
      btnNewChat.disabled = isGenerating;
    }
    if (!isGenerating) {
      setWsBadge("connected", "Listo");
    }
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

  function scrollToBottom() {
    if (chatMessages) {
      chatMessages.scrollTop = chatMessages.scrollHeight;
    }
  }

  function hideEmptyState() {
    if (chatEmptyState) {
      chatEmptyState.classList.add("hidden");
    }
  }

  function appendUserMessage(promptText) {
    hideEmptyState();
    const card = document.createElement("article");
    card.className = "msg-card user";

    const header = document.createElement("div");
    header.className = "msg-header";
    header.textContent = "Tú";

    const body = document.createElement("p");
    body.className = "msg-text";
    body.textContent = promptText;

    card.appendChild(header);
    card.appendChild(body);
    chatMessages.appendChild(card);
    scrollToBottom();
  }

  function createAssistantCard() {
    hideEmptyState();
    const card = document.createElement("article");
    card.className = "msg-card assistant";

    const header = document.createElement("div");
    header.className = "msg-header";
    const titleSpan = document.createElement("span");
    titleSpan.textContent = "Mewtwo / Agy";
    const modelSpan = document.createElement("span");
    modelSpan.textContent = selectModel ? selectModel.value : "";
    header.appendChild(titleSpan);
    header.appendChild(modelSpan);

    const toolStepsEl = document.createElement("div");
    toolStepsEl.className = "tool-steps";

    const bodyEl = document.createElement("div");
    bodyEl.className = "markdown-body";

    const errorEl = document.createElement("div");
    errorEl.className = "msg-error hidden";

    const footerEl = document.createElement("div");
    footerEl.className = "msg-footer";

    card.appendChild(header);
    card.appendChild(toolStepsEl);
    card.appendChild(bodyEl);
    card.appendChild(errorEl);
    card.appendChild(footerEl);
    chatMessages.appendChild(card);
    scrollToBottom();

    return {
      card,
      toolStepsEl,
      bodyEl,
      errorEl,
      footerEl,
      markdownBuffer: "",
      toolElements: new Map(),
    };
  }

  function showCardError(state, message) {
    if (!state || !state.errorEl) return;
    state.errorEl.textContent = message;
    state.errorEl.classList.remove("hidden");
  }

  function updateToolStep(state, ev) {
    if (!state || !ev.tool_name) return;
    const key = ev.tool_name + ":" + (ev.step_type || "");
    let row = state.toolElements.get(key);

    if (!row) {
      row = document.createElement("div");
      row.className = "tool-step";

      const nameSpan = document.createElement("span");
      nameSpan.className = "tool-step-name";
      nameSpan.textContent = ev.tool_name;

      const stateSpan = document.createElement("span");
      stateSpan.className = "tool-step-state";

      row.appendChild(nameSpan);
      row.appendChild(stateSpan);
      state.toolStepsEl.appendChild(row);
      state.toolElements.set(key, { row, stateSpan });
      row = state.toolElements.get(key);
    }

    const parts = [];
    if (ev.state) parts.push(ev.state);
    if (typeof ev.duration_seconds === "number") {
      parts.push(ev.duration_seconds.toFixed(1) + "s");
    }
    row.stateSpan.textContent = parts.join(" · ") || "en curso";
    scrollToBottom();
  }

  function finishActiveJob(statusLabel) {
    isTerminal = true;
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    if (activeCardState && activeCardState.footerEl && !activeCardState.footerEl.textContent) {
      activeCardState.footerEl.textContent = "Estado: " + statusLabel;
    }
    activeJobId = null;
    setGeneratingUI(false);
  }

  function handleStreamEvent(ev) {
    if (!ev || typeof ev !== "object") return;

    if (typeof ev.seq === "number") {
      if (ev.seq <= lastSeq) {
        return;
      }
      lastSeq = ev.seq;
    }

    if (ev.conversation_id) {
      setConversationId(ev.conversation_id);
    }

    if (!activeCardState) return;

    if (ev.event === "step_update") {
      if (ev.tool_name) {
        updateToolStep(activeCardState, ev);
      }
      if (typeof ev.text_delta === "string" && ev.text_delta.length > 0) {
        activeCardState.markdownBuffer += ev.text_delta;
        renderMarkdownSafe(activeCardState.bodyEl, activeCardState.markdownBuffer);
        scrollToBottom();
      }
      return;
    }

    if (ev.event === "result") {
      if (typeof ev.response === "string" && ev.response.length > 0) {
        activeCardState.markdownBuffer = ev.response;
        renderMarkdownSafe(activeCardState.bodyEl, activeCardState.markdownBuffer);
      }
      if (ev.error) {
        showCardError(activeCardState, String(ev.error));
      }
      const metaParts = [];
      if (typeof ev.duration_seconds === "number") {
        metaParts.push(ev.duration_seconds.toFixed(1) + "s");
      }
      if (typeof ev.num_turns === "number") {
        metaParts.push(ev.num_turns + " turno(s)");
      }
      if (metaParts.length > 0) {
        activeCardState.footerEl.textContent = metaParts.join(" · ");
      }
      scrollToBottom();
      return;
    }

    if (ev.event === "status") {
      if (ev.error) {
        showCardError(activeCardState, String(ev.error));
      }
      if (
        ev.status === "completed" ||
        ev.status === "error" ||
        ev.status === "cancelled"
      ) {
        finishActiveJob(ev.status);
      }
      return;
    }

    if (ev.event === "raw" && typeof ev.text_delta === "string") {
      activeCardState.markdownBuffer +=
        (activeCardState.markdownBuffer ? "\n" : "") + ev.text_delta;
      renderMarkdownSafe(activeCardState.bodyEl, activeCardState.markdownBuffer);
      scrollToBottom();
    }
  }

  function connectJobWebSocket(jobId) {
    if (!jobId || isTerminal) {
      setGeneratingUI(false);
      return;
    }

    if (activeWs) {
      try {
        activeWs.onclose = null;
        activeWs.onerror = null;
        activeWs.close();
      } catch (_) {
        // Ignore cleanup errors
      }
      activeWs = null;
    }

    const wsPath =
      "/ws/jobs/" +
      encodeURIComponent(jobId) +
      "?last_seq=" +
      encodeURIComponent(String(lastSeq));
    const ws = new WebSocket(window.MewtwoAPI.buildWsUrl(wsPath));
    activeWs = ws;
    setWsBadge("streaming", "Conectando...");

    ws.onopen = () => {
      reconnectAttempts = 0;
      setWsBadge("streaming", "Streaming");
    };

    ws.onmessage = (msgEvent) => {
      try {
        const parsed = JSON.parse(msgEvent.data);
        handleStreamEvent(parsed);
      } catch (_) {
        // Ignore malformed frames
      }
    };

    ws.onerror = () => {
      if (isTerminal || !activeJobId) {
        setGeneratingUI(false);
      } else {
        setWsBadge("reconnecting", "Error de conexión");
      }
    };

    ws.onclose = async (closeEvent) => {
      activeWs = null;
      if (isTerminal || !activeJobId) {
        setGeneratingUI(false);
        return;
      }

      if (closeEvent && closeEvent.code === 1008) {
        showCardError(
          activeCardState,
          "Conexión WebSocket rechazada o job no encontrado."
        );
        activeJobId = null;
        setGeneratingUI(false);
        setWsBadge("error", "Desconectado");
        return;
      }

      if (closeEvent && closeEvent.code === 1000) {
        try {
          const res = await window.MewtwoAPI.apiFetch(
            "/api/jobs/" + encodeURIComponent(activeJobId),
            { method: "GET" }
          );
          if (res.status === 401) {
            return;
          }
          if (res.status === 404) {
            finishActiveJob("error");
            return;
          }
          if (res.ok) {
            const job = await res.json();
            if (
              job.status === "completed" ||
              job.status === "error" ||
              job.status === "cancelled"
            ) {
              if (job.error) {
                showCardError(activeCardState, String(job.error));
              }
              finishActiveJob(job.status);
              return;
            }
          }
        } catch (_) {
          // Fall through to bounded reconnect
        }
      }

      if (reconnectAttempts < MAX_RECONNECT_ATTEMPTS) {
        reconnectAttempts += 1;
        const delay = Math.min(1000 * Math.pow(2, reconnectAttempts - 1), 8000);
        setWsBadge(
          "reconnecting",
          "Reconectando (" + reconnectAttempts + "/" + MAX_RECONNECT_ATTEMPTS + ")..."
        );
        reconnectTimer = setTimeout(() => {
          connectJobWebSocket(activeJobId);
        }, delay);
      } else {
        showCardError(
          activeCardState,
          "Conexión WebSocket perdida tras múltiples intentos."
        );
        activeJobId = null;
        setGeneratingUI(false);
        setWsBadge("error", "Desconectado");
      }
    };
  }

  async function loadProjects() {
    if (!selectProject) return;
    const previousValue = selectProject.value;
    try {
      const res = await window.MewtwoAPI.apiFetch("/api/projects", {
        method: "GET",
      });
      if (!res.ok) {
        if (
          selectProject.options.length === 1 &&
          selectProject.options[0].textContent === "Cargando proyectos..."
        ) {
          selectProject.options[0].textContent = ".";
        }
        return;
      }
      const data = await res.json();
      const projects = Array.isArray(data.projects) ? data.projects : [];

      selectProject.replaceChildren();
      if (projects.length === 0) {
        const opt = document.createElement("option");
        opt.value = ".";
        opt.textContent = ".";
        selectProject.appendChild(opt);
        return;
      }

      for (const proj of projects) {
        const opt = document.createElement("option");
        opt.value = String(proj.path || ".");
        opt.textContent = String(proj.name || proj.path || ".");
        selectProject.appendChild(opt);
      }

      if (
        previousValue &&
        Array.from(selectProject.options).some((o) => o.value === previousValue)
      ) {
        selectProject.value = previousValue;
      }
    } catch (_) {
      if (
        selectProject.options.length === 1 &&
        selectProject.options[0].textContent === "Cargando proyectos..."
      ) {
        selectProject.options[0].textContent = ".";
      }
    }
  }

  async function startPromptJob(promptText) {
    if (activeJobId) return;

    appendUserMessage(promptText);
    activeCardState = createAssistantCard();
    lastSeq = 0;
    isTerminal = false;
    reconnectAttempts = 0;
    setGeneratingUI(true);

    const payload = {
      prompt: promptText,
      workspace: selectProject ? selectProject.value : ".",
      conversation_id: currentConversationId,
      model: selectModel ? selectModel.value : "gemini-4-hydrogen",
      effort: selectEffort ? selectEffort.value : "medium",
      notify_on_finish: toggleNotify ? Boolean(toggleNotify.checked) : false,
    };

    try {
      const res = await window.MewtwoAPI.apiFetch("/api/jobs", {
        method: "POST",
        body: JSON.stringify(payload),
      });

      if (!res.ok) {
        let detail = "Error al iniciar job (" + res.status + ")";
        try {
          const errData = await res.json();
          if (errData && typeof errData.detail === "string") {
            detail = errData.detail;
          }
        } catch (_) {
          // Ignore parse error
        }
        showCardError(activeCardState, detail);
        setGeneratingUI(false);
        return;
      }

      const job = await res.json();
      activeJobId = job.job_id;
      if (job.conversation_id) {
        setConversationId(job.conversation_id);
      }
      connectJobWebSocket(activeJobId);
    } catch (_) {
      showCardError(activeCardState, "Error de red al enviar el prompt.");
      setGeneratingUI(false);
    }
  }

  if (chatForm) {
    chatForm.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!chatInput || activeJobId) return;
      const promptText = chatInput.value.trim();
      if (!promptText) return;
      chatInput.value = "";
      chatInput.style.height = "auto";
      startPromptJob(promptText);
    });
  }

  if (chatInput) {
    chatInput.addEventListener("input", () => {
      chatInput.style.height = "auto";
      chatInput.style.height = Math.min(chatInput.scrollHeight, 140) + "px";
    });

    chatInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        if (chatForm) {
          chatForm.requestSubmit();
        }
      }
    });
  }

  if (btnStop) {
    btnStop.addEventListener("click", async () => {
      if (!activeJobId) return;
      const jobIdToCancel = activeJobId;
      btnStop.disabled = true;

      if (activeWs && activeWs.readyState === WebSocket.OPEN) {
        try {
          activeWs.send(JSON.stringify({ action: "cancel" }));
        } catch (_) {
          // Fallback to HTTP cancel below
        }
      }

      try {
        const res = await window.MewtwoAPI.apiFetch(
          "/api/jobs/" + encodeURIComponent(jobIdToCancel) + "/cancel",
          { method: "POST" }
        );
        if (res.status === 404) {
          if (activeJobId === jobIdToCancel) {
            finishActiveJob("cancelled");
          }
          return;
        }
        if (res.ok) {
          let cancelStatus = "cancelled";
          try {
            const job = await res.json();
            if (job && typeof job.status === "string") {
              cancelStatus = job.status;
            }
          } catch (_) {
            // Ignore JSON parse errors
          }
          if (!activeWs || activeWs.readyState !== WebSocket.OPEN) {
            if (activeWs) {
              try {
                activeWs.onclose = null;
                activeWs.onerror = null;
                activeWs.close();
              } catch (_) {
                // Ignore
              }
              activeWs = null;
            }
            if (activeJobId === jobIdToCancel) {
              finishActiveJob(cancelStatus);
            }
          }
        } else if (activeJobId === jobIdToCancel) {
          btnStop.disabled = false;
        }
      } catch (_) {
        if (activeJobId === jobIdToCancel && !activeWs) {
          btnStop.disabled = false;
        }
      }
    });
  }

  if (btnToggleControls) {
    btnToggleControls.addEventListener("click", () => {
      const isOpen = btnToggleControls.getAttribute("aria-expanded") === "true";
      setControlsOpen(!isOpen);
    });
  }

  if (btnCloseControls) {
    btnCloseControls.addEventListener("click", () => setControlsOpen(false));
  }

  [selectProject, selectModel, selectEffort].forEach((el) => {
    if (el) el.addEventListener("change", updateControlsSummary);
  });

  if (selectConversation) {
    selectConversation.addEventListener("change", () => {
      if (activeJobId) return;
      const chosenId = selectConversation.value || null;
      if (chosenId) {
        const entry = loadConversations().find((c) => c.id === chosenId);
        if (
          entry &&
          entry.project &&
          selectProject &&
          Array.from(selectProject.options).some((o) => o.value === entry.project)
        ) {
          selectProject.value = entry.project;
          updateControlsSummary();
        }
      }
      setConversationId(chosenId);
    });
  }

  if (btnRenameChat) {
    btnRenameChat.addEventListener("click", () => {
      if (!currentConversationId) {
        window.alert("Inicia una conversación primero para poder nombrarla.");
        return;
      }
      const currentName = getConversationLabel(currentConversationId);
      const nextName = window.prompt("Nombre de la conversación:", currentName);
      if (nextName && nextName.trim()) {
        const cleanName = nextName.trim();
        upsertConversation(currentConversationId, cleanName);
        setConversationId(currentConversationId);
        saveConversationToServer(currentConversationId, cleanName);
      }
    });
  }

  renderConversationSelect();
  updateControlsSummary();

  if (btnNewChat) {
    btnNewChat.addEventListener("click", () => {
      if (activeJobId) return;
      setConversationId(null);
      if (chatMessages) {
        const divider = document.createElement("div");
        divider.className = "thread-divider";
        divider.textContent = "Nueva conversación";
        chatMessages.appendChild(divider);
        scrollToBottom();
      }
    });
  }

  if (btnAttachInvoice && invoiceFileInput) {
    btnAttachInvoice.addEventListener("click", () => {
      const customEv = new CustomEvent("mewtwo:attach-invoice", {
        cancelable: true,
      });
      const notCancelled = window.dispatchEvent(customEv);
      if (notCancelled) {
        invoiceFileInput.click();
      }
    });
  }

  // Bottom navigation tabs
  const navButtons = document.querySelectorAll(".bottom-nav-btn[data-tab]");
  const viewSections = document.querySelectorAll(".view-section[data-view]");
  navButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.getAttribute("data-tab");
      navButtons.forEach((other) => {
        other.setAttribute("aria-selected", other === btn ? "true" : "false");
      });
      viewSections.forEach((sec) => {
        sec.classList.toggle("active", sec.getAttribute("data-view") === tab);
      });
      window.dispatchEvent(
        new CustomEvent("mewtwo:tabchange", { detail: { tab } })
      );
    });
  });

  window.addEventListener("mewtwo:authenticated", () => {
    setWsBadge("connected", "Listo");
    loadProjects();
    loadConversationsFromServer();
  });

  window.addEventListener("mewtwo:loggedout", () => {
    isTerminal = true;
    activeJobId = null;
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    if (activeWs) {
      try {
        activeWs.onclose = null;
        activeWs.onerror = null;
        activeWs.close();
      } catch (_) {
        // Ignore
      }
      activeWs = null;
    }
    setGeneratingUI(false);
    setWsBadge("idle", "Desconectado");
  });
})();
