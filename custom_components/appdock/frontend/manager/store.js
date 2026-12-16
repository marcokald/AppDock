// "App store" tab: search and filter the store, and manage repositories.
// Methods are mixed into AppDockManager (manager.js): `this` is the <appdock-manager> element.

import { el, esc, sizeText } from "./util.js";

export class StoreTab {
  async _loadStore() {
    this._storeError = null;
    try {
      this._store = await this._hass.callWS({ type: "appdock/store" });
    } catch (err) {
      this._storeError = err.message || String(err);
    }
    this._renderStore();
  }

  // ---- store ---------------------------------------------------------------------
  _renderStore() {
    const box = this._content();
    if (!box || this._tab !== "store") return;
    if (this._storeError) {
      box.innerHTML = `<div class="error">Couldn't load the store: ${esc(this._storeError)}</div>`;
      return;
    }
    if (!this._store) {
      box.innerHTML = `<div class="empty">Loading the store…</div>`;
      return;
    }
    const sources = [...new Set(this._store.apps.map((a) => a.source))].sort();
    if (!box.querySelector(".toolbar")) {
      box.innerHTML = `
        <div class="toolbar">
          <input type="search" placeholder="Search apps…">
          <select class="source"><option value="">All sources</option></select>
          <label class="info"><input type="checkbox" class="unsupported"> Show unsupported</label>
          <span class="info disk"></span>
          <button class="repos">Repositories</button>
          <button class="check-store">Check for updates</button>
        </div>
        <div class="grid"></div>`;
      const q = box.querySelector("input[type=search]");
      q.value = this._filter.q;
      q.addEventListener("input", () => {
        this._filter.q = q.value;
        this._renderStoreGrid();
      });
      const src = box.querySelector(".source");
      src.addEventListener("change", () => {
        this._filter.source = src.value;
        this._renderStoreGrid();
      });
      const uns = box.querySelector(".unsupported");
      uns.checked = this._filter.unsupported;
      uns.addEventListener("change", () => {
        this._filter.unsupported = uns.checked;
        this._renderStoreGrid();
      });
      box.querySelector(".repos").addEventListener("click", () => this._repositories());
      box.querySelector(".check-store").addEventListener("click", async (ev) => {
        await this._checkUpdates(ev.target);
        ev.target.disabled = false;
        ev.target.textContent = "Check for updates";
        this._loadStore();
      });
    }
    const select = box.querySelector(".source");
    select.innerHTML =
      `<option value="">All sources</option>` +
      sources
        .map((s) => `<option ${s === this._filter.source ? "selected" : ""}>${esc(s)}</option>`)
        .join("");
    const gb =
      this._store.disk_free_mb != null ? (this._store.disk_free_mb / 1024).toFixed(1) : null;
    box.querySelector(".disk").textContent = gb ? `${gb} GB free for apps` : "";
    this._renderStoreGrid();
  }

  _renderStoreGrid() {
    const grid = this._content().querySelector(".grid");
    if (!grid) return;
    const { q, source, unsupported } = this._filter;
    const needle = q.trim().toLowerCase();
    const apps = this._store.apps.filter(
      (a) =>
        (!source || a.source === source) &&
        (unsupported || a.installable || a.installed) &&
        (!needle || `${a.name} ${a.description}`.toLowerCase().includes(needle)),
    );
    if (!apps.length) {
      grid.innerHTML = `<div class="empty">No apps match.</div>`;
      return;
    }
    grid.innerHTML = apps
      .map(
        (a) => `
      <div class="card click ${a.installable || a.installed ? "" : "dim"}" data-slug="${esc(a.slug)}" tabindex="0">
        <div class="top">
          ${a.icon_url ? `<img src="${esc(a.icon_url)}" alt="" loading="lazy">` : `<ha-icon icon="mdi:puzzle"></ha-icon>`}
          <div><div class="name">${esc(a.name)}</div><div class="version">${esc(a.version)}</div></div>
        </div>
        <div class="desc">${esc(a.description)}</div>
        <div class="meta">
          <span class="badge">${esc(a.source)}</span>
          ${a.download_size ? `<span class="badge" title="Download size">⬇ ${sizeText(a.download_size)}</span>` : ""}
          ${a.installed ? `<span class="badge update">Installed</span>` : ""}
          ${a.permissions.length ? `<span class="badge warn">Needs approval</span>` : ""}
          ${a.warnings.length ? `<span class="badge warn">Read before installing</span>` : ""}
          ${a.ingress ? `<span class="badge">Web UI in sidebar</span>` : ""}
          ${a.unsupported_reason ? `<span class="badge bad">${esc(a.unsupported_reason)}</span>` : ""}
        </div>
        ${a.installed || !a.installable ? "" : `<div class="actions"><button class="primary" data-do="install">Install</button></div>`}
      </div>`,
      )
      .join("");
    for (const card of grid.querySelectorAll(".card")) {
      const app = apps.find((a) => a.slug === card.dataset.slug);
      card.addEventListener("click", () => this._details(app)); // Install opens the same dialog
      card.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") this._details(app);
      });
    }
  }

  _repositories() {
    const dialog = this._dialog("Repositories");
    const body = dialog.querySelector(".body");
    const foot = dialog.querySelector(".foot");
    const render = () => {
      const repos = this._store?.repositories || [];
      const list = el("div", { class: "form" });
      if (!repos.length)
        list.append(
          el("p", { class: "info", text: "You don't have any app repositories configured" }),
        );
      for (const url of repos) {
        const remove = el("button", { class: "danger", text: "Remove" });
        remove.addEventListener("click", async () => {
          remove.disabled = true;
          try {
            await this._hass.callWS({ type: "appdock/remove_repository", url });
            await this._loadStore();
            render();
          } catch (err) {
            remove.disabled = false;
            this._toast(err.message || String(err));
          }
        });
        list.append(el("div", { class: "repo-row" }, el("span", { text: url }), remove));
      }
      const input = el("input", { type: "url", placeholder: "https://github.com/…" });
      const add = el("button", { class: "primary", text: "Add" });
      add.addEventListener("click", async () => {
        const url = input.value.trim();
        if (!url) return;
        add.disabled = true;
        add.textContent = "Adding…";
        try {
          await this._hass.callWS({ type: "appdock/add_repository", url });
          await this._loadStore();
          render();
        } catch (err) {
          add.disabled = false;
          add.textContent = "Add";
          this._toast(`Couldn't add the repository: ${err.message || err}`);
        }
      });
      body.replaceChildren(
        list,
        el("h3", { text: "Add repository" }),
        el(
          "div",
          { class: "form" },
          el("div", { class: "field" }, el("label", { text: "URL" }), input),
        ),
      );
      foot.replaceChildren(add);
    };
    render();
  }
}
