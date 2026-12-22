// Styles and page skeleton of the AppDock page (shadow DOM).

export const STYLES = `
        :host { display: flex; flex-direction: column; height: 100vh; height: 100dvh;
                background: var(--primary-background-color); color: var(--primary-text-color);
                font-family: var(--ha-font-family-body, Roboto, sans-serif); }
        header { display: flex; align-items: center; gap: 12px; flex: none;
                 height: var(--header-height, 56px); padding: 0 12px;
                 background: var(--app-header-background-color, var(--primary-color));
                 color: var(--app-header-text-color, white);
                 border-bottom: var(--app-header-border-bottom, none); }
        header .title { font-size: 20px; }
        .tabs { display: flex; gap: 4px; flex: 1; margin-left: 16px; }
        .tabs button { color: inherit; opacity: 0.7; border-radius: 0;
                       border-bottom: 2px solid transparent; height: 56px; }
        .tabs button.active { opacity: 1; border-bottom-color: currentColor; }
        .menu { display: none; }
        :host([narrow]) .menu { display: inline-flex; }
        :host([narrow]) .title { display: none; }
        button { font: inherit; cursor: pointer; border-radius: 8px; border: 0;
                 padding: 6px 12px; background: transparent; color: var(--primary-color); }
        button:hover { background: rgba(127,127,127,0.15); }
        button:disabled { opacity: 0.5; cursor: default; }
        button.icon { width: 40px; height: 40px; padding: 0; border-radius: 50%;
                      color: inherit; align-items: center; justify-content: center; }
        button.primary { background: var(--primary-color); color: var(--text-primary-color, white); }
        main { flex: 1; overflow: auto; padding: 16px; }
        .toolbar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center;
                   max-width: 1100px; margin: 0 auto 16px; }
        .toolbar input[type=search], .toolbar select, .toolbar input[type=url] {
          font: inherit; padding: 8px 12px; border-radius: 8px; color: var(--primary-text-color);
          border: 1px solid var(--divider-color, #ccc); background: var(--card-background-color, white); }
        .toolbar input[type=search] { flex: 1; min-width: 200px; }
        .toolbar .info { color: var(--secondary-text-color); font-size: 13px; }
        .grid { display: grid; gap: 16px; max-width: 1100px; margin: 0 auto;
                grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); }
        .card { background: var(--card-background-color, white); border-radius: 12px;
                border: 1px solid var(--divider-color, rgba(0,0,0,0.12));
                padding: 16px; display: flex; flex-direction: column; gap: 8px; }
        .card.dim { opacity: 0.55; }
        .top { display: flex; align-items: center; gap: 12px; }
        .top img { width: 40px; height: 40px; object-fit: contain; border-radius: 8px; }
        ha-icon { --mdc-icon-size: 36px; color: var(--primary-color); }
        .name { font-size: 17px; font-weight: 500; }
        .version { color: var(--secondary-text-color); font-size: 13px; }
        .version select { font: inherit; padding: 2px 6px; border-radius: 6px;
          color: var(--primary-text-color); border: 1px solid var(--divider-color, #ccc);
          background: var(--card-background-color, white); }
        .desc { color: var(--secondary-text-color); font-size: 14px; min-height: 2.4em; }
        .meta { display: flex; gap: 6px; align-items: center; font-size: 13px; flex-wrap: wrap; }
        .dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
        .badge { border-radius: 10px; padding: 1px 8px; font-size: 12px;
                 background: var(--secondary-background-color); color: var(--primary-text-color); }
        .badge.update { background: var(--primary-color); color: var(--text-primary-color, white); }
        .badge.warn { background: var(--warning-color, #ffa600); color: black; }
        .badge.bad { background: var(--error-color, #db4437); color: white; }
        .actions { display: flex; flex-wrap: wrap; gap: 4px; margin-top: auto; }
        .empty, .error { max-width: 600px; margin: 48px auto; text-align: center; }
        .error { color: var(--error-color, #db4437); }
        dialog { width: min(860px, 94vw); max-height: 90vh; border: 0; border-radius: 12px; padding: 0;
                 background: var(--card-background-color, white); color: var(--primary-text-color); }
        dialog::backdrop { background: rgba(0,0,0,0.5); }
        dialog .bar { display: flex; align-items: center; gap: 12px; padding: 12px 12px 12px 16px;
                      border-bottom: 1px solid var(--divider-color, #ddd); }
        dialog .bar img { width: 40px; height: 40px; object-fit: contain; }
        dialog h2 { flex: 1; margin: 0; font-size: 18px; font-weight: 500; }
        dialog .body { padding: 12px 16px; overflow: auto; max-height: 60vh; }
        dialog pre { margin: 0; font-size: 12px; white-space: pre-wrap; word-break: break-all; }
        dialog.password { width: min(420px, 94vw); }
        dialog.password input { width: 100%; box-sizing: border-box; padding: 8px 10px;
          font-size: 16px; border: 1px solid var(--divider-color, #ccc); border-radius: 6px;
          background: var(--card-background-color, #fff); color: var(--primary-text-color); }
        dialog .foot { display: flex; gap: 8px; justify-content: flex-end; flex-wrap: wrap;
                       padding: 12px 16px; border-top: 1px solid var(--divider-color, #ddd); }
        .perms { background: var(--secondary-background-color); border-radius: 8px;
                 padding: 8px 12px; margin-bottom: 12px; }
        .perms ul { margin: 4px 0 8px; padding-left: 20px; }
        .warning { background: var(--warning-color, #ffa600); color: black; border-radius: 8px;
                   padding: 8px 12px; margin-bottom: 12px; }
        .form { display: flex; flex-direction: column; gap: 12px; }
        .form .field { display: flex; flex-direction: column; gap: 4px; }
        .form label { font-weight: 500; font-size: 14px; }
        .form label.check { font-weight: 400; display: flex; align-items: center; gap: 8px; }
        .form input:not([type=checkbox]), .form select, .form textarea {
          font: inherit; padding: 8px 10px; border-radius: 8px; color: var(--primary-text-color);
          border: 1px solid var(--divider-color, #ccc); background: var(--card-background-color, white); }
        .form .help { font-size: 12px; color: var(--secondary-text-color); }
        .form fieldset { border: 1px solid var(--divider-color, #ddd); border-radius: 8px;
                         padding: 8px 12px 12px; display: flex; flex-direction: column; gap: 10px; }
        .form fieldset.row { position: relative; }
        .form legend { font-weight: 500; padding: 0 4px; }
        .form .rows { display: flex; flex-direction: column; gap: 8px; }
        button.small { align-self: flex-start; padding: 4px 10px; font-size: 13px; }
        h3 { font-size: 16px; font-weight: 500; margin: 16px 0 8px; }
        .errorbox { background: var(--error-color, #db4437); color: white; border-radius: 8px;
                    padding: 8px 12px; margin-bottom: 12px; }
        button.danger { color: var(--error-color, #db4437); }
        .card.click { cursor: pointer; }
        .actions .spacer { flex: 1; }
        .autoupd { font-size: 13px; color: var(--secondary-text-color); display: flex; align-items: center; gap: 6px; }
        button.more { width: 36px; height: 36px; font-size: 20px; color: var(--secondary-text-color); }
        .popup { position: fixed; z-index: 20; min-width: 230px; display: flex; flex-direction: column;
                 background: var(--card-background-color, white); border-radius: 14px; padding: 6px;
                 border: 1px solid var(--divider-color, rgba(0,0,0,0.08));
                 box-shadow: 0 12px 32px rgba(0,0,0,0.22), 0 2px 6px rgba(0,0,0,0.12);
                 opacity: 0; transform: scale(0.94) translateY(-4px);
                 transition: opacity 120ms ease-out, transform 140ms cubic-bezier(.2,.8,.3,1); }
        .popup.open { opacity: 1; transform: none; }
        .popup-head { display: flex; align-items: center; gap: 10px; padding: 8px 10px 10px; }
        .popup-head img { width: 32px; height: 32px; object-fit: contain; border-radius: 8px; }
        .popup-head ha-icon { --mdc-icon-size: 28px; }
        .popup-title { font-weight: 500; font-size: 15px; }
        .popup-sub { font-size: 12px; color: var(--secondary-text-color); }
        .popup-sep { height: 1px; background: var(--divider-color, rgba(0,0,0,0.12)); margin: 4px 6px; }
        .popup button { display: flex; align-items: center; gap: 14px; text-align: left;
                        border-radius: 10px; color: var(--primary-text-color); padding: 9px 12px; font-size: 14px; }
        .popup button ha-icon { --mdc-icon-size: 20px; color: var(--secondary-text-color); }
        .popup button:hover, .popup button:focus-visible {
          background: rgba(var(--rgb-primary-color, 3, 169, 244), 0.12); outline: none; }
        .popup button:hover ha-icon, .popup button:focus-visible ha-icon { color: var(--primary-color); }
        .card.click:hover { border-color: var(--primary-color); }
        .dtabs { display: flex; gap: 4px; border-bottom: 1px solid var(--divider-color, #ddd);
                 margin: -12px -16px 12px; padding: 0 8px; position: sticky; top: -12px;
                 background: var(--card-background-color, white); z-index: 1; }
        .dtabs button { border-radius: 0; color: var(--secondary-text-color);
                        border-bottom: 2px solid transparent; padding: 10px 14px; }
        .dtabs button.active { color: var(--primary-color); border-bottom-color: var(--primary-color); }
        dialog .foot .left { margin-right: auto; }
        .repo-row { display: flex; align-items: center; justify-content: space-between; gap: 8px;
                    border-bottom: 1px solid var(--divider-color, #eee); padding: 4px 0; word-break: break-all; }
        .toast { position: fixed; inset: auto; bottom: 16px; left: 50%; transform: translateX(-50%);
                 z-index: 10; margin: 0; border: 0; overflow: visible;
                 background: var(--error-color, #db4437); color: white; padding: 10px 16px;
                 border-radius: 8px; max-width: 90vw; box-shadow: 0 2px 8px rgba(0,0,0,0.3); }
        .toast.ok { background: var(--success-color, #43a047); }
        .progress-slot:empty { display: none; }
        .progress-slot { display: flex; flex-direction: column; gap: 4px; }
        dialog .foot .progress-slot { flex: 1 1 100%; }
        .progress-slot .row { display: flex; align-items: center; gap: 8px; }
        .progress-slot .label { font-size: 13px; color: var(--secondary-text-color); flex: 1; }
        .progress-slot .cancel { color: var(--error-color, #db4437); }
        .progress-slot .track { height: 6px; border-radius: 3px; overflow: hidden; position: relative;
                                background: var(--secondary-background-color, rgba(127,127,127,0.2)); }
        .progress-slot .bar { height: 100%; background: var(--primary-color);
                              transition: width 400ms ease-out; }
        .progress-slot .track.busy .bar { position: absolute; width: 30%;
                                          animation: appdock-busy 1.4s ease-in-out infinite; }
        @keyframes appdock-busy { from { left: -30%; } to { left: 100%; } }
        .spinner { display: inline-block; width: 0.9em; height: 0.9em; margin-right: 6px;
                   vertical-align: -0.1em; border: 2px solid currentColor;
                   border-right-color: transparent; border-radius: 50%;
                   animation: appdock-spin 0.8s linear infinite; }
        @keyframes appdock-spin { to { transform: rotate(360deg); } }
        @media (prefers-reduced-motion: reduce) {
          .progress-slot .track.busy .bar { animation: none; left: 0; width: 100%; opacity: 0.4; }
          .spinner { animation-duration: 2.4s; }
        }
`;

export const SHELL = `
      <header>
        <button class="icon menu" title="Menu" aria-label="Menu">
          <svg viewBox="0 0 24 24" width="24" height="24" fill="currentColor">
            <path d="M3,6H21V8H3V6M3,11H21V13H3V11M3,16H21V18H3V16Z"/></svg></button>
        <div class="title">AppDock</div>
        <div class="tabs">
          <button data-tab="installed" class="active">Installed</button>
          <button data-tab="store">App store</button>
          <button data-tab="backups">Snapshots</button>
        </div>
      </header>
      <main><div class="content"><div class="empty">Loading…</div></div></main>
      <dialog><div class="bar"><img hidden><h2></h2><button class="close">Close</button></div>
        <div class="body"></div><div class="foot"></div></dialog>`;
