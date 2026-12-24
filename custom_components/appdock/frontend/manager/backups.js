// "Snapshots" tab: list, download, delete and restore app snapshots.
// Methods are mixed into AppDockManager (manager.js): `this` is the <appdock-manager> element.

import { esc, snapshotSize } from "./util.js";

export class BackupsTab {
  // ---- backups --------------------------------------------------------------------
  async _loadBackups() {
    const box = this._content();
    box.innerHTML = `<div class="empty">Loading…</div>`;
    let backups;
    try {
      backups = await this._hass.callWS({ type: "appdock/backups" });
    } catch (err) {
      box.innerHTML = `<div class="error">Couldn't load the snapshots: ${esc(err.message || err)}</div>`;
      return;
    }
    if (this._tab !== "backups") return;
    const intro = `<p class="info" style="max-width:1100px;margin:0 auto 12px">
      Use <b>Take snapshot</b> in an app's ⋮ menu to save its data and settings.
      Home Assistant's own backups include all apps automatically; after restoring one
      of those, the apps appear here with “From Home Assistant backup”.</p>`;
    if (!backups.length) {
      box.innerHTML = intro + `<div class="empty">No snapshots yet.</div>`;
      return;
    }
    box.innerHTML =
      intro +
      `<div class="grid">${backups
        .map(
          (b) => `
      <div class="card" data-name="${esc(b.name)}">
        <div class="top">
          <img src="/api/appdock/icon/${esc(b.slug)}" alt=""
               onerror="this.replaceWith(Object.assign(document.createElement('ha-icon'),{icon:'mdi:archive'}))">
          <div><div class="name">${esc(b.app_name)}</div>
            <div class="version">v${esc(b.version)} · ${new Date(b.created * 1000).toLocaleString()}</div></div>
        </div>
        <div class="meta">
          <span class="badge">${snapshotSize(b.size)}</span>
          ${b.location === "home_assistant" ? `<span class="badge update">From Home Assistant backup</span>` : ""}
        </div>
        <div class="actions">
          <button data-do="restore">Restore</button>
          <button data-do="download">Download</button>
          <button data-do="delete">Delete</button>
        </div>
      </div>`,
        )
        .join("")}</div>`;
    for (const card of box.querySelectorAll(".card")) {
      const backup = backups.find((b) => b.name === card.dataset.name);
      card.querySelectorAll("button").forEach((btn) =>
        btn.addEventListener("click", () => {
          const what = btn.dataset.do;
          if (what === "restore") this._restore(backup);
          else if (what === "download") this._download(backup);
          else if (what === "delete") this._deleteBackup(backup);
        }),
      );
    }
  }

  async _download(backup) {
    try {
      const { path } = await this._hass.callWS({
        type: "auth/sign_path",
        path: `/api/appdock/backup/${backup.name}`,
        expires: 60,
      });
      const a = document.createElement("a");
      a.href = path;
      a.download = backup.name;
      document.body.appendChild(a);
      a.click();
      a.remove();
    } catch (err) {
      this._toast(`Download failed: ${err.message || err}`);
    }
  }

  async _deleteBackup(backup) {
    const dialog = this._dialog(`Delete snapshot of ${backup.app_name}?`);
    dialog.querySelector(".body").textContent =
      `${backup.name} will be deleted. This can't be undone.`;
    const foot = dialog.querySelector(".foot");
    foot.innerHTML = `<button class="primary del">Delete</button>`;
    foot.querySelector(".del").addEventListener("click", async () => {
      try {
        await this._hass.callWS({ type: "appdock/backup_delete", name: backup.name });
        dialog.close();
        this._loadBackups();
      } catch (err) {
        this._toast(err.message || String(err));
      }
    });
  }

  async _restore(backup) {
    const dialog = this._dialog(`Restore snapshot of ${backup.app_name}`);
    const body = dialog.querySelector(".body");
    const foot = dialog.querySelector(".foot");
    body.textContent = "Loading…";
    let info;
    try {
      info = await this._hass.callWS({ type: "appdock/backup_info", name: backup.name });
    } catch (err) {
      body.textContent = `Can't read this snapshot: ${err.message || err}`;
      return;
    }
    const needsApproval = !info.installed && info.permissions.length;
    body.innerHTML = `
      <p>${
        info.installed
          ? `This replaces the current data and settings of <b>${esc(info.name)}</b> with the
           snapshot from ${new Date(backup.created * 1000).toLocaleString()} (v${esc(info.version)}).`
          : `<b>${esc(info.name)}</b> isn't installed. It will be installed with the data and
           settings from the snapshot (v${esc(info.version)}).`
      }</p>
      ${
        needsApproval
          ? `<div class="perms"><b>This app needs access to your computer:</b>
        <ul>${info.permissions_text.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>
        <label><input type="checkbox" class="approve"> I approve this access</label></div>`
          : ""
      }`;
    foot.innerHTML = `<button class="primary go">Restore</button>`;
    const go = foot.querySelector(".go");
    go.addEventListener("click", async () => {
      const approve = body.querySelector(".approve");
      if (approve && !approve.checked) {
        this._toast("Tick “I approve this access” first.");
        return;
      }
      go.disabled = true;
      go.textContent = "Restoring…";
      try {
        await this._callWithPassword({
          type: "appdock/backup_restore",
          name: backup.name,
          approve: info.permissions,
        });
        dialog.close();
        this._toast(`${info.name} restored.`, false);
      } catch (err) {
        go.disabled = false;
        go.textContent = "Restore";
        this._toast(`Restore failed: ${err.message || err}`);
      }
    });
  }
}
