// "Installed" tab: app cards and the actions on an installed app.
// Methods are mixed into AppDockManager (manager.js): `this` is the <appdock-manager> element.

import { el, esc, STATE } from "./util.js";

export class InstalledTab {
  // ---- installed ---------------------------------------------------------------------
  _renderInstalled() {
    const box = this._content();
    if (!box || this._tab !== "installed") return;
    if (this._error) {
      box.innerHTML = `<div class="error">Couldn't load the apps: ${esc(this._error)}</div>`;
      return;
    }
    const apps = this._data?.apps || [];
    if (!this._data) {
      box.innerHTML = `<div class="empty">Loading…</div>`;
      return;
    }
    if (!apps.length) {
      box.innerHTML = `<div class="empty"><p>You don't have any apps installed yet.</p>
        <p><button class="primary go-store">Install app</button></p></div>`;
      box
        .querySelector(".go-store")
        .addEventListener("click", () =>
          this.shadowRoot.querySelector('[data-tab="store"]').click(),
        );
      return;
    }
    const updates = apps.filter((a) => a.version_latest && a.version_latest !== a.version);
    box.innerHTML = `<div class="toolbar">
        <button class="check">Check for updates</button>
        ${updates.length ? `<button class="primary update-all">Update all (${updates.length})</button>` : ""}
      </div><div class="grid">${apps
        .map((a) => {
          const [label, color] = STATE[a.state] || [a.state, "var(--secondary-text-color)"];
          const busy = this._busy.has(a.slug) ? "disabled" : "";
          const running = a.state === "started";
          const update = a.version_latest && a.version_latest !== a.version;
          return `<div class="card click" data-slug="${esc(a.slug)}" tabindex="0">
        <div class="top">
          ${
            a.has_icon
              ? `<img src="/api/appdock/icon/${esc(a.slug)}" alt="">`
              : `<ha-icon icon="${esc(a.icon || "mdi:puzzle")}"></ha-icon>`
          }
          <div><div class="name">${esc(a.name)}</div><div class="version">${esc(a.version)}</div></div>
        </div>
        <div class="desc">${esc(a.description)}</div>
        <div class="meta">
          <span class="dot" style="background:${color}"></span>${esc(label)}
          ${update ? `<span class="badge update">Update available</span>` : ""}
          ${(a.warnings || []).map((w) => `<span class="badge warn" title="${esc(w)}">⚠️ ${esc(w.split(",")[0])}</span>`).join("")}
        </div>
        <div class="progress-slot" data-slug="${esc(a.slug)}"></div>
        <div class="actions">
          ${this._primary(a) ? `<button class="primary" data-do="${this._primary(a)[0]}" ${busy}>${this._primary(a)[1]}</button>` : ""}
          ${a.panel || a.webui ? `<button data-do="webui" ${running ? "" : 'disabled title="Start the app first"'}>Open</button>` : ""}
          <button data-do="info">Info</button>
          <button class="danger" data-do="uninstall" ${busy}>Uninstall</button>
          <span class="spacer"></span>
          <button class="icon more" title="More actions" aria-label="More actions" ${busy}>⋮</button>
        </div>
        <label class="info autoupd"><input type="checkbox" class="auto" ${a.auto_update ? "checked" : ""}> Auto update</label>
      </div>`;
        })
        .join("")}</div>`;
    this._paintAllProgress();
    box.querySelector(".check").addEventListener("click", (ev) => this._checkUpdates(ev.target));
    box.querySelector(".update-all")?.addEventListener("click", (ev) => this._updateAll(ev.target));
    for (const card of box.querySelectorAll(".card")) {
      const app = apps.find((a) => a.slug === card.dataset.slug);
      card.addEventListener("click", (ev) => {
        if (ev.target.closest("button, label, input")) return;
        this._app(app.slug, "info");
      });
      card.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") this._app(app.slug, "info");
      });
      card.querySelector(".auto").addEventListener("change", async (ev) => {
        try {
          await this._hass.callWS({
            type: "appdock/app_options",
            slug: app.slug,
            auto_update: ev.target.checked,
          });
        } catch (err) {
          ev.target.checked = !ev.target.checked;
          this._toast(err.message || String(err));
        }
      });
      card
        .querySelectorAll(".actions button[data-do]")
        .forEach((b) => b.addEventListener("click", () => this._cardAction(app, b.dataset.do)));
      card.querySelector(".more").addEventListener("click", (ev) => this._menu(app, ev.target));
    }
  }

  /** Extra button, only when it's the obvious next step: Update or Start. */
  _primary(a) {
    if (a.version_latest && a.version_latest !== a.version) return ["update", "Update"];
    if (a.state !== "started") return ["start", "Start"];
    return null;
  }

  _cardAction(app, what) {
    if (what === "webui") this._openUi(app);
    else if (what === "update") this._update(app);
    else if (["start", "stop", "restart"].includes(what)) this._action(app.slug, what);
    else if (what === "backup") this._backup(app);
    else if (what === "uninstall") this._uninstall(app);
    else this._app(app.slug, what); // info, documentation, configuration, log
  }

  _openUi(app) {
    if (app.panel) this._navigate(app.panel);
    else if (app.webui) window.open(app.webui, "_blank", "noopener");
  }

  async _update(app) {
    this._busy.add(app.slug);
    this._renderInstalled();
    try {
      await this._withProgress([app.slug], () =>
        this._hass.callWS({ type: "appdock/update", slug: app.slug }),
      );
      this._toast(`${app.name} updated to v${app.version_latest}.`, false);
    } catch (err) {
      this._toast(`Update failed: ${err.message || err}`);
    }
    this._busy.delete(app.slug);
    await this._load();
  }

  async _updateAll(button) {
    button.disabled = true;
    button.textContent = "Updating…";
    try {
      const apps = this._data?.apps || [];
      const slugs = apps.filter((a) => a.version_latest && a.version_latest !== a.version);
      const { results } = await this._withProgress(
        slugs.map((a) => a.slug),
        () => this._hass.callWS({ type: "appdock/update_all" }),
      );
      const failed = Object.entries(results).filter(([, r]) => r !== "updated");
      if (failed.length) this._toast(failed.map(([s, r]) => `${s}: ${r}`).join("; "));
      else this._toast("All apps updated.", false);
    } catch (err) {
      this._toast(err.message || String(err));
    }
    await this._load();
  }

  async _checkUpdates(button) {
    button.disabled = true;
    button.textContent = "Checking…";
    try {
      await this._hass.callWS({ type: "appdock/check_updates" });
    } catch (err) {
      this._toast(err.message || String(err));
    }
    this._store = null;
    await this._load();
  }

  async _backup(app) {
    this._busy.add(app.slug);
    this._renderInstalled();
    try {
      const res = await this._hass.callWS({ type: "appdock/backup_create", slug: app.slug });
      this._toast(
        `Snapshot of ${app.name} taken (${(res.size / 1048576).toFixed(1)} MB). See the Snapshots tab.`,
        false,
      );
    } catch (err) {
      this._toast(`Snapshot failed: ${err.message || err}`);
    }
    this._busy.delete(app.slug);
    this._renderInstalled();
  }

  _uninstall(app) {
    const dialog = this._dialog("Uninstall app");
    const body = dialog.querySelector(".body");
    const foot = dialog.querySelector(".foot");
    const removeData = el("input", { type: "checkbox" });
    body.replaceChildren(
      el("p", {
        text: `${app.name} will be stopped and removed. Its data and settings are kept, so installing it again continues where you left off.`,
      }),
      el(
        "label",
        {},
        removeData,
        document.createTextNode(" Also delete its data and settings (can't be undone)"),
      ),
    );
    foot.innerHTML = `<button class="primary go">Uninstall</button>`;
    const go = foot.querySelector(".go");
    go.addEventListener("click", async () => {
      go.disabled = true;
      go.textContent = "Uninstalling...";
      try {
        await this._hass.callWS({
          type: "appdock/uninstall",
          slug: app.slug,
          remove_data: removeData.checked,
        });
        dialog.close();
        this._toast(`${app.name} was uninstalled.`, false);
        this._load();
      } catch (err) {
        go.disabled = false;
        go.textContent = "Uninstall";
        this._toast(err.message || String(err));
      }
    });
  }
}
