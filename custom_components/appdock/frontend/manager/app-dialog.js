// Dialog for one installed app: Info, Documentation, Configuration and Log tabs.
// Methods are mixed into AppDockManager (manager.js): `this` is the <appdock-manager> element.

import { el, setBusy, STATE } from "./util.js";
import { optionsForm, portsForm } from "./forms.js";

export class AppDialog {
  // ---- one app, with the same tabs as an app's page in Home Assistant ---------------
  async _app(slug, tab = "info") {
    await this._load();
    const app = (this._data?.apps || []).find((a) => a.slug === slug);
    if (!app) return;
    const dialog = this._dialog(app.name, app.has_icon ? `/api/appdock/icon/${app.slug}` : null);
    const body = dialog.querySelector(".body");
    const foot = dialog.querySelector(".foot");
    const tabs = [
      ["info", "Info"],
      ["documentation", "Documentation"],
      ["configuration", "Configuration"],
      ["log", "Log"],
    ];
    const strip = el("div", { class: "dtabs" });
    for (const [key, label] of tabs) {
      const b = el("button", { text: label, class: key === tab ? "active" : "" });
      b.addEventListener("click", () => this._app(slug, key));
      strip.append(b);
    }
    const pane = el("div");
    body.replaceChildren(strip, pane);
    foot.replaceChildren();
    if (tab === "info") this._appInfo(app, pane, foot);
    else if (tab === "documentation") this._appDocs(app, pane);
    else if (tab === "configuration") this._appConfig(app, pane, foot);
    else this._appLog(app, pane, foot);
  }

  _appInfo(app, pane, foot) {
    const [label, color] = STATE[app.state] || [app.state, "var(--secondary-text-color)"];
    const running = app.state === "started";
    const update = app.version_latest && app.version_latest !== app.version;
    pane.append(
      el("p", { class: "info", text: app.description }),
      el(
        "div",
        { class: "meta" },
        el("span", { class: "dot", style: `background:${color}` }),
        document.createTextNode(" " + label + " · Current version: " + app.version),
      ),
    );
    if (update) {
      pane.append(
        el(
          "div",
          { class: "perms" },
          el("b", { text: `Update ${app.name}` }),
          el("p", { text: `Version ${app.version_latest} is available.` }),
        ),
      );
    }
    for (const w of app.warnings || [])
      pane.append(el("div", { class: "warning", text: "⚠️ " + w }));
    if (app.url) {
      const link = el("a", {
        href: app.url,
        target: "_blank",
        rel: "noopener",
        text: `Visit ${app.name} page for more details.`,
      });
      pane.append(el("p", {}, link));
    }
    // The same switches as on an app's Info tab in Home Assistant.
    const toggles = el("div", { class: "form" });
    const toggle = (labelText, checked, help, onChange) => {
      const input = el("input", { type: "checkbox" });
      input.checked = checked;
      input.addEventListener("change", async () => {
        try {
          await onChange(input.checked);
        } catch (err) {
          input.checked = !input.checked;
          this._toast(err.message || String(err));
        }
      });
      toggles.append(
        el(
          "div",
          { class: "field" },
          el("label", { class: "check" }, input, document.createTextNode(" " + labelText)),
          el("div", { class: "help", text: help }),
        ),
      );
    };
    const setOpt = (opts) =>
      this._hass.callWS({ type: "appdock/app_options", slug: app.slug, ...opts });
    toggle(
      "Start on boot",
      app.boot === "auto",
      "Start the app when the agent or your computer starts.",
      (v) => setOpt({ boot: v ? "auto" : "manual" }),
    );
    toggle("Watchdog", app.watchdog, "Restart the app if it stops unexpectedly.", (v) =>
      setOpt({ watchdog: v }),
    );
    toggle("Auto update", app.auto_update, "Install new versions automatically.", (v) =>
      setOpt({ auto_update: v }),
    );
    if (app.has_ingress) {
      toggle(
        "Show in sidebar",
        app.ingress_panel,
        "Add the app's web interface to the sidebar.",
        (v) => setOpt({ ingress_panel: v }),
      );
    }
    pane.append(el("h3", { text: "Options" }), toggles);

    const busy = this._busy.has(app.slug);
    const button = (text, cls, fn) => {
      const b = el("button", { text, class: cls || "" });
      b.disabled = busy;
      b.addEventListener("click", fn);
      foot.append(b);
      return b;
    };
    if (update) foot.append(this._progressSlot(app.slug));
    button("Uninstall", "danger left", () => this._uninstall(app));
    button("Take snapshot", "", () => this._backup(app));
    if (update && this._updating.has(app.slug)) setBusy(button("", "", () => {}), "Updating…");
    else if (update) {
      const b = button("Update", "", async () => {
        setBusy(b, "Updating…");
        await this._update(app);
        this._app(app.slug, "info");
      });
    }
    if (running) {
      button("Stop", "", async () => {
        await this._action(app.slug, "stop");
        this._app(app.slug, "info");
      });
      button("Restart", "", async () => {
        await this._action(app.slug, "restart");
        this._app(app.slug, "info");
      });
    } else {
      button("Start", "", async () => {
        await this._action(app.slug, "start");
        this._app(app.slug, "info");
      });
    }
    if ((app.panel || app.webui) && running) {
      button("Open Web UI", "primary", () => {
        this.shadowRoot.querySelector("dialog").close();
        this._openUi(app);
      });
    }
  }

  async _appDocs(app, pane) {
    pane.textContent = "Loading…";
    try {
      const details = await this._hass.callWS({ type: "appdock/details", slug: app.slug });
      pane.textContent = "";
      if (details.readme) {
        const md = document.createElement("ha-markdown");
        md.breaks = true;
        md.content = details.readme;
        pane.append(md);
      } else {
        pane.textContent = details.description || "This app has no documentation.";
      }
    } catch {
      pane.textContent = "This app has no documentation.";
    }
  }

  async _appLog(app, pane, foot) {
    const pre = el("pre", { text: "Loading…" });
    pane.append(pre);
    const refresh = el("button", { text: "Refresh" });
    foot.append(refresh);
    const load = async () => {
      try {
        const { logs } = await this._hass.callWS({ type: "appdock/logs", slug: app.slug });
        // Strip ANSI colour codes from the container log.
        pre.textContent = logs.replace(/\x1b\[[0-9;]*m/g, "") || "(empty)";
        const body = this.shadowRoot.querySelector("dialog .body");
        body.scrollTop = body.scrollHeight;
      } catch (err) {
        pre.textContent = `Could not load the log: ${err.message || err}`;
      }
    };
    refresh.addEventListener("click", load);
    load();
  }

  async _appConfig(app, pane, foot) {
    pane.textContent = "Loading…";
    let current;
    try {
      current = await this._hass.callWS({ type: "appdock/app_settings", slug: app.slug });
    } catch (err) {
      pane.textContent = `Couldn't load the configuration: ${err.message || err}`;
      return;
    }
    pane.textContent = "";
    const errors = el("div");
    const options = optionsForm(current.schema, current.options, current.translations);
    const ports = portsForm(current.ports, current.translations);
    pane.append(errors, el("h3", { text: "Options" }), options.el);
    if (!ports.empty) {
      pane.append(
        el("h3", { text: "Network" }),
        el("p", {
          class: "info",
          text: "Port numbers on your computer. Leave a field empty to keep that port closed.",
        }),
        ports.el,
      );
    }
    const startPorts = JSON.stringify(ports.value());
    foot.append(el("span", { class: "info left", text: "Saving restarts the app." }));
    const save = el("button", { class: "primary", text: "Save" });
    foot.append(save);
    save.addEventListener("click", async () => {
      errors.replaceChildren();
      save.disabled = true;
      save.textContent = "Saving…";
      const msg = { type: "appdock/save_settings", slug: app.slug, options: options.value() };
      if (!ports.empty && JSON.stringify(ports.value()) !== startPorts) msg.ports = ports.value();
      try {
        await this._hass.callWS(msg);
        this._toast(`${app.name}: configuration saved.`, false);
        this._flowDone(app.slug);
        save.disabled = false;
        save.textContent = "Save";
        this._load();
      } catch (err) {
        errors.append(el("div", { class: "errorbox", text: err.message || String(err) }));
        this.shadowRoot.querySelector("dialog .body").scrollTop = 0;
        save.disabled = false;
        save.textContent = "Save";
      }
    });
  }
}
