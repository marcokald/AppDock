// Forms built from an app's options schema, and the port fields.

import { el } from "./util.js";

const TYPE_RE =
  /^(str|password|bool|int|float|port|email|url|match|list|device)(?:\((.*)\))?(\?)?$/;
const pretty = (k) =>
  String(k)
    .replace(/_/g, " ")
    .replace(/^\w/, (c) => c.toUpperCase());

function parseSpec(spec) {
  if (Array.isArray(spec)) {
    const inner = spec[0];
    return { type: "array", inner, optional: true };
  }
  if (spec && typeof spec === "object") return { type: "object", fields: spec, optional: false };
  const m = String(spec).match(TYPE_RE);
  if (!m) return { type: "str", optional: true };
  return { type: m[1], args: m[2], optional: Boolean(m[3]) };
}

function convert(p, raw) {
  if (raw === "" || raw === undefined || raw === null) return undefined;
  if (p.type === "int" || p.type === "port") return parseInt(raw, 10);
  if (p.type === "float") return parseFloat(raw);
  return raw;
}

function scalarInput(p, value) {
  if (p.type === "bool") {
    const input = el("input", { type: "checkbox" });
    input.checked = Boolean(value);
    return { el: input, get: () => input.checked, inline: true };
  }
  if (p.type === "list") {
    const select = el("select");
    if (p.optional) select.append(el("option", { value: "", text: "—" }));
    for (const choice of (p.args || "").split("|"))
      select.append(el("option", { value: choice, text: choice }));
    select.value = value ?? (p.optional ? "" : (p.args || "").split("|")[0]);
    return { el: select, get: () => convert(p, select.value) };
  }
  const attrs = { type: "text" };
  if (["int", "float", "port"].includes(p.type)) {
    attrs.type = "number";
    attrs.step = p.type === "float" ? "any" : "1";
    const [lo, hi] = p.type === "port" ? ["1", "65535"] : (p.args || ",").split(",");
    if (lo) attrs.min = lo.trim();
    if (hi) attrs.max = hi.trim();
  } else if (p.type === "password") {
    attrs.type = "password";
    attrs.autocomplete = "new-password";
  } else if (p.type === "email" || p.type === "url") {
    attrs.type = p.type;
  } else if (p.type === "device") {
    attrs.placeholder = "/dev/serial/by-id/…";
  }
  const input = el("input", attrs);
  input.value = value ?? "";
  return { el: input, get: () => convert(p, input.value.trim()) };
}

function fieldFor(key, spec, value, info = {}) {
  const p = parseSpec(spec);
  const name = info.name || pretty(key);
  const help = info.description ? el("div", { class: "help", text: info.description }) : null;

  if (p.type === "object") {
    const fs = el("fieldset", {}, el("legend", { text: name }), help);
    const getters = {};
    for (const [k, s] of Object.entries(p.fields)) {
      const f = fieldFor(k, s, (value || {})[k], (info.fields || {})[k] || {});
      getters[k] = f.get;
      fs.append(f.el);
    }
    return { el: fs, get: () => collect(getters) };
  }

  if (p.type === "array") {
    const inner = parseSpec(p.inner);
    const wrap = el("div", { class: "field" }, el("label", { text: name }), help);
    if (inner.type === "object") {
      const list = el("div", { class: "rows" });
      const items = [];
      const addRow = (v) => {
        const getters = {};
        const row = el("fieldset", { class: "row" });
        for (const [k, s] of Object.entries(inner.fields)) {
          const f = fieldFor(k, s, (v || {})[k], (info.fields || {})[k] || {});
          getters[k] = f.get;
          row.append(f.el);
        }
        const item = { getters };
        const remove = el("button", { type: "button", class: "small", text: "Remove" });
        remove.addEventListener("click", () => {
          row.remove();
          items.splice(items.indexOf(item), 1);
        });
        row.append(remove);
        items.push(item);
        list.append(row);
      };
      (Array.isArray(value) ? value : []).forEach(addRow);
      const add = el("button", { type: "button", class: "small", text: "+ Add" });
      add.addEventListener("click", () => addRow({}));
      wrap.append(list, add);
      return { el: wrap, get: () => items.map((i) => collect(i.getters)) };
    }
    const area = el("textarea", { rows: "3", placeholder: "One per line" });
    area.value = (Array.isArray(value) ? value : []).join("\n");
    wrap.append(area);
    return {
      el: wrap,
      get: () =>
        area.value
          .split("\n")
          .map((l) => l.trim())
          .filter(Boolean)
          .map((l) => convert(inner, l)),
    };
  }

  const input = scalarInput(p, value);
  const label = el("label", { text: name + (p.optional ? "" : " *") });
  const wrap = input.inline
    ? el(
        "div",
        { class: "field" },
        el("label", { class: "check" }, input.el, document.createTextNode(" " + name)),
        help,
      )
    : el("div", { class: "field" }, label, input.el, help);
  return { el: wrap, get: input.get };
}

function collect(getters) {
  const out = {};
  for (const [k, get] of Object.entries(getters)) {
    const v = get();
    if (v !== undefined) out[k] = v;
  }
  return out;
}

/** The whole settings form for an app; .value() returns the options object. */
export function optionsForm(schema, values, translations) {
  const root = el("div", { class: "form" });
  const getters = {};
  const info = (translations || {}).configuration || {};
  if (!schema || typeof schema !== "object" || !Object.keys(schema).length) {
    root.append(el("p", { class: "info", text: "This app has no settings." }));
    return { el: root, value: () => ({}) };
  }
  for (const [key, spec] of Object.entries(schema)) {
    const f = fieldFor(key, spec, (values || {})[key], info[key] || {});
    getters[key] = f.get;
    root.append(f.el);
  }
  return { el: root, value: () => collect(getters) };
}

/** Port fields: number = published on that host port, empty = closed. */
export function portsForm(ports, translations) {
  const root = el("div", { class: "form" });
  const inputs = {};
  const help = (translations || {}).network || {};
  for (const [key, value] of Object.entries(ports || {})) {
    const input = el("input", { type: "number", min: "1", max: "65535", placeholder: "closed" });
    input.value = value ?? "";
    inputs[key] = input;
    root.append(
      el(
        "div",
        { class: "field" },
        el("label", { text: key }),
        input,
        help[key] ? el("div", { class: "help", text: help[key] }) : null,
      ),
    );
  }
  return {
    el: root,
    empty: !Object.keys(inputs).length,
    value: () =>
      Object.fromEntries(
        Object.entries(inputs).map(([k, i]) => [k, i.value.trim() ? parseInt(i.value, 10) : null]),
      ),
  };
}
