// "Apps" sidebar page for AppDock: installed apps and the app store.
// Entry point only: the page itself is split into modules under ./manager/.

import { AppDockManager } from "./manager/manager.js";

if (!customElements.get("appdock-manager")) {
  customElements.define("appdock-manager", AppDockManager);
}
