// Sidebar panel for an app's web UI (AppDock).
// Gets a short-lived session with the user's HA login, then shows the app in an iframe.

const REFRESH_MS = 5 * 60 * 1000;

class AppDockPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>
        /* HA doesn't give custom panels a fixed height, so size to the viewport. */
        :host { display: flex; flex-direction: column;
                height: 100vh; height: 100dvh; overflow: hidden;
                background: var(--primary-background-color); }
        header { display: flex; align-items: center; height: var(--header-height, 56px);
                 padding: 0 12px; gap: 12px; flex: none;
                 background: var(--app-header-background-color, var(--primary-color));
                 color: var(--app-header-text-color, white);
                 border-bottom: var(--app-header-border-bottom, none);
                 font-family: var(--ha-font-family-body, Roboto, sans-serif); }
        header .title { font-size: 20px; flex: 1; overflow: hidden;
                        text-overflow: ellipsis; white-space: nowrap; }
        button { background: none; border: 0; color: inherit; cursor: pointer;
                 width: 40px; height: 40px; border-radius: 50%; display: none;
                 align-items: center; justify-content: center; }
        button:hover { background: rgba(127, 127, 127, 0.2); }
        :host([narrow]) button { display: inline-flex; }
        iframe { flex: 1 1 auto; min-height: 0; width: 100%; height: 100%;
                 border: 0; display: block;
                 background: var(--primary-background-color); }
        .message { padding: 24px; color: var(--primary-text-color);
                   font-family: var(--ha-font-family-body, Roboto, sans-serif); }
      </style>
      <header>
        <button title="Menu" aria-label="Menu">
          <svg viewBox="0 0 24 24" width="24" height="24" fill="currentColor">
            <path d="M3,6H21V8H3V6M3,11H21V13H3V11M3,16H21V18H3V16Z"/></svg>
        </button>
        <div class="title"></div>
      </header>
      <div class="message">Opening…</div>`;
    this.shadowRoot
      .querySelector("button")
      .addEventListener("click", () =>
        this.dispatchEvent(new Event("hass-toggle-menu", { bubbles: true, composed: true })),
      );
  }

  set narrow(value) {
    this.toggleAttribute("narrow", Boolean(value));
  }

  set panel(panel) {
    this._config = panel.config;
    this.shadowRoot.querySelector(".title").textContent = panel.config.title;
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._started && this._config) {
      this._started = true;
      this._open();
    }
  }

  async _session() {
    return this._hass.callApi("POST", "appdock/ingress_session", { slug: this._config.slug });
  }

  async _open() {
    const message = this.shadowRoot.querySelector(".message");
    try {
      const { path } = await this._session();
      const frame = document.createElement("iframe");
      frame.title = this._config.title;
      frame.allow = "fullscreen; clipboard-read; clipboard-write; camera; microphone";
      frame.src = path;
      message.replaceWith(frame);
      this._timer = setInterval(() => this._session().catch(() => {}), REFRESH_MS);
    } catch (err) {
      message.textContent = `Couldn't open ${this._config.title}: ${err.body?.message || err.message || err}`;
      this._started = false;
    }
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    this._started = false;
    const frame = this.shadowRoot.querySelector("iframe");
    if (frame) {
      const message = document.createElement("div");
      message.className = "message";
      message.textContent = "Opening…";
      frame.replaceWith(message);
    }
  }

  connectedCallback() {
    if (this._hass && this._config && !this._started) {
      this._started = true;
      this._open();
    }
  }
}

if (!customElements.get("appdock-panel")) {
  customElements.define("appdock-panel", AppDockPanel);
}
