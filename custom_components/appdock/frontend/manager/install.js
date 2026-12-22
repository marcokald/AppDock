// Installing from the store: the app's details dialog and "Customize & install…".
// Methods are mixed into AppDockManager (manager.js): `this` is the <appdock-manager> element.

import { el, sizeText } from "./util.js";
import { optionsForm, portsForm } from "./forms.js";

export class InstallDialog {
  /**
   * The versions of an app that can be installed on this computer, newest first (the
   * agent checks the registry; only versions with an image for this computer). Loaded
   * once per app and kept, so reopening the dialog or switching tabs is instant.
   */
  _loadVersions(app) {
    this._versionCache ??= {};
    const key = `${app.slug}@${app.version}`;
    this._versionCache[key] ??= this._hass
      .callWS({ type: "appdock/versions", slug: app.slug })
      .then(({ versions }) => (versions?.length ? versions : [app.version]))
      .catch(() => {
        delete this._versionCache[key]; // try again next time
        return [app.version]; // the repository's version can always be installed
      });
    return this._versionCache[key];
  }

  /** "Version 1.2.0", or a dropdown when there's more than one. value(): the choice. */
  _versionPicker(app, versions, chosen = app.version) {
    let value = chosen;
    if (!versions || versions.length < 2)
      return { el: el("span", { class: "version", text: "Version " + chosen }), value: () => value };
    const select = el("select", { "aria-label": "Version to install" });
    for (const v of versions) {
      const option = el("option", { text: v === versions[0] ? `${v} (newest)` : v });
      option.value = v;
      option.selected = v === value;
      select.append(option);
    }
    select.addEventListener("change", () => {
      value = select.value;
    });
    return {
      el: el("span", { class: "version" }, document.createTextNode("Version "), select),
      value: () => value,
    };
  }

  /** The install message, with the version only when it isn't the newest. */
  _installMessage(app, version, extra = {}) {
    const msg = { type: "appdock/install", slug: app.slug, ...extra };
    if (version && version !== app.version) msg.version = version;
    return msg;
  }

  async _details(app, tab = "info") {
    if (app.installed) {
      this._app(app.slug, "info");
      return;
    }
    const dialog = this._dialog(app.name, app.icon_url);
    const body = dialog.querySelector(".body");
    const foot = dialog.querySelector(".foot");
    const strip = el("div", { class: "dtabs" });
    for (const [key, label] of [
      ["info", "Info"],
      ["documentation", "Documentation"],
    ]) {
      const b = el("button", { text: label, class: key === tab ? "active" : "" });
      b.addEventListener("click", () => this._details(app, key));
      strip.append(b);
    }
    const pane = el("div", { text: "Loading…" });
    body.replaceChildren(strip, pane);
    foot.replaceChildren();
    // The details and the versions load together, so the dialog opens complete.
    const [loaded, versions] = await Promise.all([
      this._hass.callWS({ type: "appdock/details", slug: app.slug }).catch(() => null),
      this._loadVersions(app),
    ]);
    const details = loaded || app; // fall back to the summary
    pane.textContent = "";
    if (tab === "documentation") {
      if (details.readme) {
        const md = document.createElement("ha-markdown");
        md.breaks = true;
        md.content = details.readme;
        pane.append(md);
      } else {
        pane.textContent = details.description || "This app has no documentation.";
      }
      return;
    }
    const version = this._versionPicker(app, versions);
    pane.append(
      el("p", { class: "info", text: details.description || "" }),
      el("div", { class: "meta" }, el("span", { class: "badge", text: app.source }), version.el),
    );
    for (const w of details.warnings || app.warnings || [])
      pane.append(el("div", { class: "warning", text: "⚠️ " + w }));
    const perms = details.permissions || [];
    let approve = null;
    if (perms.length) {
      approve = el("input", { type: "checkbox" });
      const list = el("ul");
      for (const t of details.permissions_text || perms) list.append(el("li", { text: t }));
      pane.append(
        el(
          "div",
          { class: "perms" },
          el("b", { text: "This app needs access to your computer:" }),
          list,
          el("label", {}, approve, document.createTextNode(" I approve this access")),
        ),
      );
    }
    if (!app.installable) {
      foot.append(el("span", { class: "info", text: `Not available: ${app.unsupported_reason}` }));
      return;
    }
    if (app.download_size)
      foot.append(
        el("span", { class: "info left", text: `Download: ${sizeText(app.download_size)}` }),
      );
    const custom = el("button", { text: "Customize & install…" });
    custom.addEventListener("click", () => this._customize(app, details, version.value()));
    const go = el("button", { class: "primary", text: "Install" });
    foot.prepend(this._progressSlot(app.slug));
    foot.append(custom, go);
    go.addEventListener("click", async () => {
      if (approve && !approve.checked) {
        this._toast("Tick “I approve this access” first.");
        return;
      }
      go.disabled = true;
      go.textContent = "Installing…";
      try {
        await this._withProgress([app.slug], () =>
          this._callWithPassword(this._installMessage(app, version.value(), { approve: perms })),
        );
        this._toast(`${app.name} is installed.`, false);
        this._flowDone(app.slug);
        this._store = null;
        this.shadowRoot.querySelector('[data-tab="installed"]').click();
        this._app(app.slug, "info");
      } catch (err) {
        go.disabled = false;
        go.textContent = "Install";
        if (this._wasCancelled(app.slug)) {
          this._toast(`Installing ${app.name} was cancelled.`, false);
          return;
        }
        const text = err.message || String(err);
        // Settings can't help when the agent refuses new apps (ALLOW_INSTALL=false) or
        // the install password was the problem.
        this._toast(text.includes("ALLOW_INSTALL") || String(err.code).startsWith("password")
          ? text
          : `${text} — if the app needs settings first, use “Customize & install…”.`);
      }
    });
  }

  async _customize(app, details, chosen = app.version) {
    const dialog = this._dialog(`Install ${app.name}`, app.icon_url);
    const body = dialog.querySelector(".body");
    const foot = dialog.querySelector(".foot");
    body.innerHTML = "";
    const errors = el("div");
    const version = this._versionPicker(app, await this._loadVersions(app), chosen);
    body.append(errors, el("div", { class: "meta" }, version.el));
    for (const w of details.warnings || app.warnings || [])
      body.append(el("div", { class: "warning", text: "⚠️ " + w }));
    const perms = details.permissions || [];
    let approve = null;
    if (perms.length) {
      approve = el("input", { type: "checkbox" });
      const list = el("ul");
      for (const t of details.permissions_text || perms) list.append(el("li", { text: t }));
      body.append(
        el(
          "div",
          { class: "perms" },
          el("b", { text: "This app needs access to your computer:" }),
          list,
          el("label", {}, approve, document.createTextNode(" I approve this access")),
        ),
      );
    }
    body.append(el("h3", { text: "Settings" }));
    const options = optionsForm(details.schema, details.options, details.translations);
    body.append(options.el);
    const ports = portsForm(details.ports, details.translations);
    if (!ports.empty) {
      body.append(
        el("h3", { text: "Network ports" }),
        el("p", {
          class: "info",
          text: "Port numbers on your computer. Leave a field empty to keep that port closed.",
        }),
        ports.el,
      );
    }
    foot.innerHTML = `${app.download_size ? `<span class="info" style="margin-right:auto">Download: ${sizeText(app.download_size)}</span>` : ""}
      <button class="back">Back</button><button class="primary go">Install</button>`;
    foot.prepend(this._progressSlot(app.slug));
    foot.querySelector(".back").addEventListener("click", () => this._details(app));
    const go = foot.querySelector(".go");
    go.addEventListener("click", async () => {
      errors.replaceChildren();
      if (approve && !approve.checked) {
        errors.append(
          el("div", {
            class: "errorbox",
            text: "Tick “I approve this access” to install this app.",
          }),
        );
        body.scrollTop = 0;
        return;
      }
      const values = options.value();
      go.disabled = true;
      go.textContent = "Checking…";
      try {
        await this._hass.callWS({ type: "appdock/validate", slug: app.slug, options: values });
        go.textContent = "Installing…";
        const msg = this._installMessage(app, version.value(), { approve: perms, options: values });
        if (!ports.empty) msg.ports = ports.value();
        await this._withProgress([app.slug], () => this._callWithPassword(msg));
        dialog.close();
        this._toast(`${app.name} is installed.`, false);
        this._flowDone(app.slug);
        this._store = null;
        this.shadowRoot.querySelector('[data-tab="installed"]').click();
      } catch (err) {
        go.disabled = false;
        go.textContent = "Install";
        if (this._wasCancelled(app.slug)) {
          this._toast(`Installing ${app.name} was cancelled.`, false);
          return;
        }
        errors.append(el("div", { class: "errorbox", text: err.message || String(err) }));
        body.scrollTop = 0;
      }
    });
  }
}
