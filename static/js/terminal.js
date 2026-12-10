(function () {
  "use strict";

  const root = document.getElementById("terminal-panel-root");
  if (!root) return;

  let isInitialized = false;
  let term = null;
  let fitAddon = null;
  let ws = null;
  let resizeObserver = null;

  let statusEl = null;
  let btnReconnect = null;
  let termHost = null;

  function setStatus(state, text) {
    if (!statusEl) return;
    statusEl.setAttribute("data-state", state);
    statusEl.textContent = text;
  }

  function sendResize() {
    if (!term || !fitAddon) return;
    try {
      fitAddon.fit();
    } catch (_) {
      return;
    }
    if (ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(
          JSON.stringify({
            type: "resize",
            cols: term.cols,
            rows: term.rows,
          })
        );
      } catch (_) {
        // Ignore send errors
      }
    }
  }

  function sendKeySequence(seq) {
    if (!seq) return;
    if (ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(seq);
      } catch (_) {
        // Ignore send errors
      }
    }
    if (term) {
      term.focus();
    }
  }

  function closeSocket() {
    if (ws) {
      try {
        ws.onopen = null;
        ws.onmessage = null;
        ws.onerror = null;
        ws.onclose = null;
        ws.close();
      } catch (_) {
        // Ignore cleanup errors
      }
      ws = null;
    }
  }

  function connectTerminal() {
    if (!isInitialized) buildShell();
    if (!term) return;

    closeSocket();
    setStatus("reconnecting", "Conectando...");

    const socket = new WebSocket(window.MewtwoAPI.buildWsUrl("/ws/terminal"));
    ws = socket;

    socket.onopen = () => {
      setStatus("connected", "Conectado");
      sendResize();
      term.focus();
    };

    socket.onmessage = (event) => {
      if (typeof event.data === "string") {
        term.write(event.data);
      } else if (event.data instanceof ArrayBuffer) {
        term.write(new Uint8Array(event.data));
      }
    };

    socket.onerror = () => {
      setStatus("error", "Error WS");
    };

    socket.onclose = () => {
      if (ws === socket) {
        ws = null;
      }
      setStatus("idle", "Desconectado");
    };
  }

  function buildShell() {
    root.className = "terminal-shell";
    root.replaceChildren();

    const toolbar = document.createElement("div");
    toolbar.className = "terminal-toolbar";

    const titleWrap = document.createElement("div");
    titleWrap.className = "terminal-title-wrap";

    const title = document.createElement("h2");
    title.className = "panel-title";
    title.textContent = "Terminal PTY";

    statusEl = document.createElement("span");
    statusEl.className = "pill-badge";
    statusEl.textContent = "Inactivo";

    titleWrap.appendChild(title);
    titleWrap.appendChild(statusEl);

    btnReconnect = document.createElement("button");
    btnReconnect.type = "button";
    btnReconnect.className = "btn-secondary";
    btnReconnect.textContent = "Reconectar";
    btnReconnect.addEventListener("click", () => {
      connectTerminal();
    });

    toolbar.appendChild(titleWrap);
    toolbar.appendChild(btnReconnect);
    root.appendChild(toolbar);

    const hasXterm =
      typeof window.Terminal === "function" &&
      window.FitAddon &&
      typeof window.FitAddon.FitAddon === "function";

    if (!hasXterm) {
      if (btnReconnect) {
        btnReconnect.disabled = true;
      }
      const fallback = document.createElement("div");
      fallback.className = "panel-alert";
      fallback.setAttribute("role", "alert");
      fallback.textContent =
        "No se pudo cargar xterm.js (sin conexión al CDN o bloqueado). Verifica tu conexión y recarga la página.";
      root.appendChild(fallback);
      isInitialized = true;
      return;
    }

    termHost = document.createElement("div");
    termHost.className = "terminal-host";
    root.appendChild(termHost);

    const extraBar = document.createElement("div");
    extraBar.className = "terminal-extra-keys";
    extraBar.setAttribute("role", "toolbar");
    extraBar.setAttribute("aria-label", "Teclas rápidas de terminal");

    const keys = [
      { label: "Ctrl+C", seq: "\x03" },
      { label: "Tab", seq: "\t" },
      { label: "Esc", seq: "\x1b" },
      { label: "Up", seq: "\x1b[A" },
      { label: "Down", seq: "\x1b[B" },
    ];

    for (const k of keys) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "extra-key-btn";
      btn.textContent = k.label;
      btn.addEventListener("click", () => sendKeySequence(k.seq));
      extraBar.appendChild(btn);
    }
    root.appendChild(extraBar);

    term = new window.Terminal({
      cursorBlink: true,
      fontSize: 13,
      fontFamily:
        'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace',
      theme: {
        background: "#08090a",
        foreground: "#f7f8f8",
        cursor: "#22d3ee",
        selectionBackground: "rgba(6, 182, 212, 0.3)",
      },
      scrollback: 2000,
    });

    fitAddon = new window.FitAddon.FitAddon();
    term.loadAddon(fitAddon);
    term.open(termHost);
    fitAddon.fit();

    term.onData((data) => {
      if (ws && ws.readyState === WebSocket.OPEN) {
        try {
          ws.send(data);
        } catch (_) {
          // Ignore send errors
        }
      }
    });

    if (typeof ResizeObserver === "function") {
      resizeObserver = new ResizeObserver(() => {
        sendResize();
      });
      resizeObserver.observe(termHost);
    } else {
      window.addEventListener("resize", sendResize);
    }

    isInitialized = true;
  }

  window.addEventListener("mewtwo:tabchange", (ev) => {
    if (ev && ev.detail && ev.detail.tab === "terminal") {
      if (!isInitialized) {
        buildShell();
      }
      if (term && !ws) {
        connectTerminal();
      } else {
        setTimeout(sendResize, 50);
      }
    }
  });

  window.addEventListener("mewtwo:loggedout", () => {
    closeSocket();
    setStatus("idle", "Desconectado");
  });
})();
