"""A friendly page shown instead of an app's web interface while it can't be reached.

The same file is used by the agent (app states) and the integration (agent down), so
both look alike. Keep the two copies identical.
"""
from __future__ import annotations

import html
import json
import re

# kind: (title, text, icon, keeps checking by itself)
KINDS = {
    "starting": ("{name} is starting…", "This can take a minute. The app opens by itself as "
                 "soon as it's ready.", "spinner", True),
    "updating": ("{name} is being updated…", "The app opens by itself as soon as it's "
                 "ready.", "spinner", True),
    "restarting": ("{name} is restarting…", "It stopped unexpectedly and is being started "
                   "again. The app opens by itself as soon as it's ready.", "spinner", True),
    "stopped": ("{name} isn't running", "Start it to open its web interface.", "pause", True),
    "crashed": ("{name} keeps stopping", "It stopped several times in a row, so AppDock "
                "stopped restarting it. Check the log for the cause, then start it "
                "again.", "alert", True),
    "not_responding": ("{name} isn't responding", "The app is running, but its web "
                       "interface doesn't answer. Still checking…", "alert", True),
    "agent_down": ("AppDock isn't reachable", "The AppDock agent isn't running or can't be "
                   "reached. Check the homeassistant-appdock-agent container. Still "
                   "checking…", "alert", True),
}

ICONS = {
    "pause": '<svg viewBox="0 0 24 24"><path d="M14,19H18V5H14M6,19H10V5H6V19Z"/></svg>',
    "alert": '<svg viewBox="0 0 24 24"><path d="M13,13H11V7H13M13,17H11V15H13M12,2A10,10 0 0,0 '
             '2,12A10,10 0 0,0 12,22A10,10 0 0,0 22,12A10,10 0 0,0 12,2Z"/></svg>',
}
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _js(value: str) -> str:
    return json.dumps(value).replace("</", "<\\/")


def render(kind: str, name: str = "", slug: str = "", has_icon: bool = False,
           log: str = "", admin: bool = False) -> str:
    title, text, icon, polling = KINDS[kind]
    title = html.escape(title.format(name=name))
    esc_slug = html.escape(slug)
    picture = (f'<img class="app" src="/api/appdock/icon/{esc_slug}" alt="" '
               f'onerror="this.remove()">' if has_icon else "")
    badge = '<div class="spinner"></div>' if icon == "spinner" else \
        f'<div class="badge {icon}">{ICONS[icon]}</div>'
    actions = ""
    if admin and kind in ("stopped", "crashed"):
        actions += '<button id="start">Start</button>'
    if slug:
        actions += '<a class="button secondary" href="/appdock" target="_top">Open AppDock</a>'
    logs = ""
    if admin and log.strip():
        lines = ANSI.sub("", log).strip().splitlines()[-15:]
        logs = (f'<details{" open" if kind == "crashed" else ""}><summary>Last log lines'
                f'</summary><pre>{html.escape(chr(10).join(lines))}</pre></details>')
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  :root {{ color-scheme: light dark; --bg: #fafafa; --card: #fff; --text: #212121;
          --muted: #727272; --line: #e0e0e0; --accent: #03a9f4; --alert: #db4437;
          --pre: #f4f4f4; }}
  @media (prefers-color-scheme: dark) {{
    :root {{ --bg: #111; --card: #1c1c1c; --text: #e1e1e1; --muted: #9b9b9b;
            --line: #2f2f2f; --pre: #151515; }} }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 24px;
         background: var(--bg); color: var(--text);
         font: 15px/1.5 Roboto, "Segoe UI", system-ui, -apple-system, sans-serif; }}
  .card {{ width: 100%; max-width: 520px; background: var(--card); border-radius: 16px;
          border: 1px solid var(--line); padding: 32px 28px; text-align: center;
          box-shadow: 0 8px 30px rgba(0,0,0,.08); animation: in .3s ease-out; }}
  @keyframes in {{ from {{ opacity: 0; transform: translateY(8px); }} }}
  .top {{ position: relative; width: 72px; height: 72px; margin: 0 auto 20px; }}
  .app {{ width: 72px; height: 72px; object-fit: contain; border-radius: 16px; }}
  .top .spinner, .top .badge {{ position: absolute; right: -10px; bottom: -10px; }}
  .top:not(:has(.app)) .spinner, .top:not(:has(.app)) .badge {{
    position: static; width: 72px; height: 72px; }}
  .spinner {{ width: 30px; height: 30px; border-radius: 50%; border: 3px solid var(--line);
             border-top-color: var(--accent); background: var(--card);
             animation: spin .9s linear infinite; }}
  @keyframes spin {{ to {{ transform: rotate(360deg); }} }}
  .badge {{ width: 30px; height: 30px; border-radius: 50%; display: grid; place-items: center;
           background: var(--card); }}
  .badge svg {{ width: 100%; height: 100%; }}
  .badge.alert svg {{ fill: var(--alert); }}
  .badge.pause svg {{ fill: var(--muted); }}
  h1 {{ font-size: 20px; font-weight: 500; margin: 0 0 8px; }}
  p {{ margin: 0 0 20px; color: var(--muted); }}
  .actions {{ display: flex; gap: 10px; justify-content: center; flex-wrap: wrap; }}
  button, .button {{ font: inherit; font-weight: 500; border: 0; border-radius: 10px;
                    padding: 9px 20px; cursor: pointer; text-decoration: none;
                    background: var(--accent); color: #fff; }}
  .button.secondary {{ background: transparent; color: var(--accent);
                      border: 1px solid var(--line); }}
  button:disabled {{ opacity: .6; cursor: default; }}
  details {{ margin-top: 22px; text-align: left; }}
  summary {{ cursor: pointer; color: var(--muted); font-size: 13px; }}
  pre {{ background: var(--pre); border-radius: 10px; padding: 12px; margin: 8px 0 0;
        font-size: 12px; line-height: 1.45; overflow: auto; max-height: 240px;
        white-space: pre-wrap; word-break: break-word; }}
  .err {{ color: var(--alert); font-size: 13px; margin-top: 12px; }}
</style></head>
<body><main class="card">
  <div class="top">{picture}{badge}</div>
  <h1>{title}</h1>
  <p>{html.escape(text)}</p>
  <div class="actions">{actions}</div>
  <div class="err" id="err"></div>
  {logs}
</main>
<script>
  const slug = {_js(slug)};
  // Check quietly whether the app answers again; open it as soon as it does.
  async function check() {{
    try {{
      const r = await fetch(location.href, {{ cache: "no-store", credentials: "same-origin" }});
      if (!r.headers.get("X-AppDock-Status")) return location.reload();
      const kind = r.headers.get("X-AppDock-Status");
      if (kind !== {_js(kind)}) return location.reload();
    }} catch (e) {{}}
    setTimeout(check, {2500 if icon == "spinner" else 6000});
  }}
  {"setTimeout(check, 2500);" if polling else ""}
  const start = document.getElementById("start");
  if (start) start.onclick = async () => {{
    start.disabled = true; start.textContent = "Starting…";
    try {{
      const hass = window.parent.document.querySelector("home-assistant").hass;
      await hass.callWS({{ type: "appdock/action", slug, action: "start" }});
      setTimeout(() => location.reload(), 1500);
    }} catch (e) {{
      start.disabled = false; start.textContent = "Start";
      document.getElementById("err").textContent =
        "Couldn't start it from here: " + (e.message || "open AppDock to start it.");
    }}
  }};
</script>
</body></html>"""
