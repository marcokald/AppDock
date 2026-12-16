// Download progress bar for installs and updates, with Cancel for installs.
// Methods are mixed into AppDockManager (manager.js): `this` is the <appdock-manager> element.

import { el } from "./util.js";

const POLL_MS = 1000;

const mb = (bytes) => `${(bytes / 1048576).toFixed(1)} MB`;

/** Text and bar width (0–100, or null for "busy, amount unknown") for a progress record. */
function describe(p) {
  if (p.phase === "downloading") {
    if (p.total) {
      const pct = Math.min(100, Math.floor((p.downloaded / p.total) * 100));
      return [`Downloading: ${mb(p.downloaded)} of ${mb(p.total)} (${pct}%)`, pct];
    }
    return [p.downloaded ? `Downloading: ${mb(p.downloaded)}` : "Downloading…", null];
  }
  if (p.phase === "extracting") return ["Unpacking…", 100];
  if (p.phase === "building") return ["Building the app (this can take several minutes)…", null];
  if (p.phase === "starting") return ["Starting…", 100];
  if (p.phase === "cancelling") return ["Cancelling…", null];
  return ["Preparing…", null];
}

/**
 * Show progress record p in slot (empty when p is null). The elements are updated in
 * place, so a click on Cancel isn't lost when the next poll repaints the slot.
 */
function paint(slot, p, onCancel) {
  if (!p) {
    slot.replaceChildren();
    return;
  }
  if (!slot.querySelector(".track")) {
    const cancel = el("button", { type: "button", class: "small cancel", text: "Cancel" });
    cancel.addEventListener("click", (ev) => {
      ev.stopPropagation(); // not a click on the app's card
      onCancel();
    });
    const track = el("div", { class: "track", role: "progressbar" }, el("div", { class: "bar" }));
    slot.replaceChildren(el("div", { class: "row" }, el("div", { class: "label" }), cancel), track);
  }
  const [text, pct] = describe(p);
  const track = slot.querySelector(".track");
  const bar = slot.querySelector(".bar");
  const cancel = slot.querySelector(".cancel");
  slot.querySelector(".label").textContent = text;
  track.classList.toggle("busy", pct === null);
  track.setAttribute("aria-label", text);
  if (pct === null) {
    bar.style.width = "";
    track.removeAttribute("aria-valuenow");
  } else {
    bar.style.width = `${pct}%`;
    track.setAttribute("aria-valuenow", String(pct));
  }
  cancel.hidden = !(p.cancellable || p.phase === "cancelling");
  cancel.disabled = p.phase === "cancelling";
}

export class ProgressTracker {
  /**
   * Run work() (an install or update) while showing the download progress of the apps
   * in slugs, polled from the agent, in every progress slot of those apps.
   */
  async _withProgress(slugs, work) {
    const active = { on: true };
    for (const slug of slugs) {
      this._progress[slug] = { phase: "preparing" };
      this._paintProgress(slug);
      this._pollProgress(slug, active);
    }
    try {
      return await work();
    } finally {
      active.on = false;
      for (const slug of slugs) {
        delete this._progress[slug];
        this._paintProgress(slug);
      }
    }
  }

  async _pollProgress(slug, active) {
    while (active.on) {
      try {
        let p = await this._hass.callWS({ type: "appdock/progress", slug });
        if (!active.on) return;
        if (p && this._cancelRequested.has(slug)) p = { ...p, phase: "cancelling" };
        if (p) {
          this._progress[slug] = p;
          this._paintProgress(slug);
        }
      } catch {
        return; // agent without progress reporting: keep the plain "Preparing…" bar
      }
      await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    }
  }

  /** Ask the agent to stop installing slug; the install call then fails as "cancelled". */
  async _cancelInstall(slug) {
    if (!this._progress[slug]) return;
    this._cancelRequested.add(slug);
    this._progress[slug] = { ...this._progress[slug], phase: "cancelling" };
    this._paintProgress(slug);
    try {
      await this._hass.callWS({ type: "appdock/cancel_install", slug });
    } catch (err) {
      // Too late (the app is being set up already) or already finished.
      this._cancelRequested.delete(slug);
      this._toast(`Couldn't cancel: ${err.message || err}`);
    }
  }

  /** Whether the install of slug that just failed was cancelled by the user. */
  _wasCancelled(slug) {
    const cancelled = this._cancelRequested.has(slug);
    this._cancelRequested.delete(slug);
    return cancelled;
  }

  /** An element that shows the app's progress, now and whenever it changes. */
  _progressSlot(slug) {
    const slot = el("div", { class: "progress-slot", "data-slug": slug });
    paint(slot, this._progress[slug], () => this._cancelInstall(slug));
    return slot;
  }

  _paintProgress(slug) {
    const selector = `.progress-slot[data-slug="${CSS.escape(slug)}"]`;
    for (const slot of this.shadowRoot.querySelectorAll(selector))
      paint(slot, this._progress[slug], () => this._cancelInstall(slug));
  }

  /** Fill the progress slots of freshly rendered HTML. */
  _paintAllProgress() {
    for (const slug of Object.keys(this._progress)) this._paintProgress(slug);
  }
}
