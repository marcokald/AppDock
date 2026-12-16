// The ⋮ popup menu on an installed app's card.
// Methods are mixed into AppDockManager (manager.js): `this` is the <appdock-manager> element.

import { el, STATE } from "./util.js";

export class AppMenu {
  /** The ⋮ menu: everything that isn't on the card, grouped, with icons. */
  _menu(app, anchor) {
    this.shadowRoot.querySelector(".popup")?.remove();
    const running = app.state === "started";
    const primary = (this._primary(app) || [])[0];
    const groups = [
      [
        !running && primary !== "start" ? ["start", "Start", "mdi:play"] : null,
        running ? ["restart", "Restart", "mdi:restart"] : null,
        running ? ["stop", "Stop", "mdi:stop"] : null,
      ],
      [
        ["configuration", "Configuration", "mdi:cog-outline"],
        ["log", "Log", "mdi:text-box-outline"],
        ["documentation", "Documentation", "mdi:book-open-variant"],
      ],
      [["backup", "Take snapshot", "mdi:camera-outline"]],
    ]
      .map((g) => g.filter(Boolean))
      .filter((g) => g.length);

    const menu = el("div", { class: "popup", role: "menu" });
    const head = el("div", { class: "popup-head" });
    head.append(
      app.has_icon
        ? el("img", { src: `/api/appdock/icon/${app.slug}`, alt: "" })
        : Object.assign(document.createElement("ha-icon"), { icon: "mdi:puzzle" }),
    );
    head.append(
      el(
        "div",
        {},
        el("div", { class: "popup-title", text: app.name }),
        el("div", { class: "popup-sub", text: (STATE[app.state] || [app.state])[0] }),
      ),
    );
    menu.append(head);
    const buttons = [];
    for (const group of groups) {
      menu.append(el("div", { class: "popup-sep" }));
      for (const [what, label, icon] of group) {
        const b = el("button", { role: "menuitem" });
        b.append(
          Object.assign(document.createElement("ha-icon"), { icon }),
          el("span", { text: label }),
        );
        b.addEventListener("click", () => {
          close();
          this._cardAction(app, what);
        });
        menu.append(b);
        buttons.push(b);
      }
    }
    this.shadowRoot.append(menu);

    // Place it under the ⋮ button, or above it when there's no room below.
    const r = anchor.getBoundingClientRect();
    const h = menu.offsetHeight;
    const below = r.bottom + 6 + h < window.innerHeight;
    menu.style.top = `${below ? r.bottom + 6 : Math.max(8, r.top - h - 6)}px`;
    menu.style.left = `${Math.min(window.innerWidth - menu.offsetWidth - 8, Math.max(8, r.right - menu.offsetWidth))}px`;
    menu.style.transformOrigin = below ? "top right" : "bottom right";
    requestAnimationFrame(() => menu.classList.add("open"));
    buttons[0]?.focus();

    const onClick = (ev) => {
      if (!ev.composedPath().includes(menu) && !ev.composedPath().includes(anchor)) close();
    };
    const onKey = (ev) => {
      const i = buttons.indexOf(this.shadowRoot.activeElement);
      if (ev.key === "Escape") {
        close();
        anchor.focus();
      } else if (ev.key === "ArrowDown") {
        ev.preventDefault();
        buttons[(i + 1) % buttons.length].focus();
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        buttons[(i - 1 + buttons.length) % buttons.length].focus();
      }
    };
    const close = () => {
      menu.remove();
      document.removeEventListener("click", onClick, true);
      document.removeEventListener("keydown", onKey, true);
      window.removeEventListener("resize", close);
      this.shadowRoot.querySelector("main").removeEventListener("scroll", close);
    };
    setTimeout(() => {
      document.addEventListener("click", onClick, true);
      document.addEventListener("keydown", onKey, true);
      window.addEventListener("resize", close);
      this.shadowRoot.querySelector("main").addEventListener("scroll", close, { passive: true });
    });
  }
}
