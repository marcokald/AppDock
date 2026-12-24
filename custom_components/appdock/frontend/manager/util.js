// Small helpers shared by the AppDock page's views.

export const esc = (s) =>
  String(s ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );

// Wording follows Home Assistant's own Apps pages.
export const STATE = {
  started: ["App is running", "var(--success-color, #43a047)"],
  stopped: ["App is stopped", "var(--secondary-text-color)"],
  missing: ["App is stopped", "var(--secondary-text-color)"],
};
export const sizeText = (bytes) =>
  bytes >= 1073741824
    ? `${(bytes / 1073741824).toFixed(1)} GB`
    : `${Math.max(1, Math.round(bytes / 1048576))} MB`;

/** A snapshot's size: KB below 256 KB (so small ones don't show as "0.0 MB"), else MB. */
export const snapshotSize = (bytes) =>
  bytes < 262144
    ? `${Math.max(1, Math.round(bytes / 1024))} KB`
    : `${(bytes / 1048576).toFixed(1)} MB`;

/** A button's content while it works: a spinner and the text, e.g. "Updating…". */
export const BUSY_HTML = (text) => `<span class="spinner" aria-hidden="true"></span>${esc(text)}`;

/** Show a button as busy (disabled, spinner and text). */
export function setBusy(button, text) {
  button.disabled = true;
  button.innerHTML = BUSY_HTML(text);
}

/** Build a DOM element: el("div", { class: "x", text: "hi" }, child, …). */
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children) if (c) node.append(c);
  return node;
}
