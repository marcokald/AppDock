// The <appdock-manager> element: page state, data loading, tabs and the shared dialog.
// Each tab and dialog lives in its own module; their methods are mixed in below.

import { STYLES, SHELL } from "./styles.js";
import { InstalledTab } from "./installed.js";
import { AppMenu } from "./menu.js";
import { AppDialog } from "./app-dialog.js";
import { StoreTab } from "./store.js";
import { InstallDialog } from "./install.js";
import { BackupsTab } from "./backups.js";
import { ProgressTracker } from "./progress.js";

export class AppDockManager extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._busy = new Set();
    this._updating = new Set(); // slugs being updated (by you, or automatically)
    this._tab = "installed";
    this._filter = { q: "", source: "", unsupported: false };
    this._progress = {}; // slug -> install/update progress, see progress.js
    this._cancelRequested = new Set(); // slugs whose install the user cancelled
  }

  set narrow(v) {
    this.toggleAttribute("narrow", Boolean(v));
  }
  set panel(p) {
    this._panelConfig = p.config;
  }
  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) {
      this._render();
      this._load();
      this._openFromUrl();
    }
  }

  // ---- links from the integration page ---------------------------------------------
  // "Add app" opens ?tab=store&flow=<id>, an app's "Reconfigure" opens
  // ?app=<slug>&tab=configuration&flow=<id>. Once the app is installed or its settings
  // are saved, _flowDone() closes that dialog on the integration page.
  _openFromUrl() {
    const query = new URLSearchParams(location.search);
    if (![...query.keys()].length) return;
    this._flowId = query.get("flow");
    history.replaceState(null, "", location.pathname);
    const app = query.get("app");
    const tab = query.get("tab");
    if (app) {
      this._app(app, tab || "info");
    } else if (tab) {
      this.shadowRoot.querySelector(`.tabs [data-tab="${CSS.escape(tab)}"]`)?.click();
    }
  }

  async _flowDone(slug) {
    const flowId = this._flowId;
    if (!flowId) return;
    this._flowId = null;
    try {
      const { done } = await this._hass.callWS({ type: "appdock/flow_done", flow_id: flowId, slug });
      if (done) this._toast("Done. The integration page is updated too.", false);
    } catch (err) {
      // The dialog on the integration page was closed in the meantime: nothing to do.
    }
  }

  connectedCallback() {
    this._timer = setInterval(() => this._tab === "installed" && this._load(), 10000);
  }
  disconnectedCallback() {
    clearInterval(this._timer);
  }

  _navigate(path) {
    history.pushState(null, "", path);
    window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
  }

  _toast(text, error = true) {
    const toast = document.createElement("div");
    toast.className = "toast" + (error ? "" : " ok");
    toast.textContent = text;
    // An open dialog sits in the browser's top layer, above everything on the page: as a
    // popover the message joins that layer, in front of the dialog and its backdrop.
    // Browsers without popovers get it inside the open dialog instead.
    const dialog = this.shadowRoot.querySelector("dialog[open]");
    if (toast.showPopover) {
      toast.popover = "manual";
      this.shadowRoot.appendChild(toast);
      toast.showPopover();
    } else {
      (dialog || this.shadowRoot).appendChild(toast);
    }
    setTimeout(() => toast.remove(), 7000);
  }

  // ---- data ----------------------------------------------------------------------
  async _load() {
    if (!this._hass) return;
    try {
      this._data = await this._hass.callWS({ type: "appdock/list" });
      this._error = null;
    } catch (err) {
      this._error = err.message || String(err);
    }
    if (this._tab === "installed") this._renderInstalled();
  }

  async _action(slug, action) {
    this._busy.add(slug);
    this._renderInstalled();
    try {
      await this._hass.callWS({ type: "appdock/action", slug, action });
    } catch (err) {
      this._toast(`Could not ${action} the app: ${err.message || err}`);
    }
    this._busy.delete(slug);
    await this._load();
  }

  // ---- layout --------------------------------------------------------------------
  _render() {
    this.shadowRoot.innerHTML = `<style>${STYLES}</style>${SHELL}`;
    const root = this.shadowRoot;
    root
      .querySelector(".menu")
      .addEventListener("click", () =>
        this.dispatchEvent(new Event("hass-toggle-menu", { bubbles: true, composed: true })),
      );
    root
      .querySelector(".close")
      .addEventListener("click", () => root.querySelector("dialog").close());
    root.querySelectorAll(".tabs button").forEach((b) =>
      b.addEventListener("click", () => {
        this._tab = b.dataset.tab;
        root.querySelectorAll(".tabs button").forEach((x) => x.classList.toggle("active", x === b));
        this._content().innerHTML = "";
        if (this._tab === "store") {
          this._renderStore();
          this._loadStore();
        } else if (this._tab === "backups") {
          this._loadBackups();
        } else {
          this._renderInstalled();
          this._load();
        }
      }),
    );
  }

  _content() {
    return this.shadowRoot.querySelector(".content");
  }

  _dialog(title, icon) {
    const dialog = this.shadowRoot.querySelector("dialog");
    dialog.querySelector("h2").textContent = title;
    const img = dialog.querySelector(".bar img");
    img.hidden = !icon;
    if (icon) img.src = icon;
    dialog.querySelector(".foot").innerHTML = "";
    if (!dialog.open) dialog.showModal();
    return dialog;
  }

  /** callWS for an install or restore: asks for the agent's install password when it
   * wants one (INSTALL_PASSWORD), and sends it along. */
  async _callWithPassword(msg) {
    let password;
    for (;;) {
      try {
        return await this._hass.callWS(password ? { ...msg, password } : msg);
      } catch (err) {
        if (err.code !== "password_required" && err.code !== "password_wrong") throw err;
        password = await this._askPassword(err.code === "password_wrong");
        if (password === null) {
          throw { code: "password_cancelled", message: "Not installed: no install password entered." };
        }
      }
    }
  }

  /** A small dialog on top of the open one; resolves with the password, or null. */
  _askPassword(wrong) {
    return new Promise((resolve) => {
      const dialog = document.createElement("dialog");
      dialog.className = "password";
      dialog.innerHTML = `
        <div class="bar"><h2>Install password</h2></div>
        <form method="dialog">
          <div class="body">
            <p>${wrong ? "<b>Wrong password.</b> " : ""}This AppDock agent asks for its
              install password to install new apps.</p>
            <input type="password" autocomplete="off" required aria-label="Install password">
          </div>
          <div class="foot">
            <button type="button" class="cancel">Cancel</button>
            <button type="submit" class="primary">Continue</button>
          </div>
        </form>`;
      const input = dialog.querySelector("input");
      let result = null;
      dialog.querySelector("form").addEventListener("submit", () => (result = input.value));
      dialog.querySelector(".cancel").addEventListener("click", () => dialog.close());
      dialog.addEventListener("close", () => {
        dialog.remove();
        resolve(result);
      });
      this.shadowRoot.appendChild(dialog);
      dialog.showModal();
      input.focus();
    });
  }
}

/** Copy the methods of each class onto target's prototype (non-enumerable, like class methods). */
function mixin(target, ...sources) {
  for (const source of sources) {
    for (const name of Object.getOwnPropertyNames(source.prototype)) {
      if (name === "constructor") continue;
      if (Object.prototype.hasOwnProperty.call(target.prototype, name)) {
        throw new Error(`AppDock: duplicate method ${name}`);
      }
      Object.defineProperty(
        target.prototype,
        name,
        Object.getOwnPropertyDescriptor(source.prototype, name),
      );
    }
  }
}

mixin(
  AppDockManager,
  InstalledTab,
  AppMenu,
  AppDialog,
  StoreTab,
  InstallDialog,
  BackupsTab,
  ProgressTracker,
);
