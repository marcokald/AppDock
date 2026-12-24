# Changelog

## Unreleased

* Snapshots smaller than 256 KB show their size in KB; before, they often showed as
  0.0 MB.

## 1.0.1

* `ALLOW_INSTALL=false` on the agent stops new apps from being installed, also from
  backups, while installed apps keep updating. Someone who gets into your Home
  Assistant account then can't install apps that give them access to your computer.
* Installing apps can be secured with a password: set `INSTALL_PASSWORD` on the agent,
  and the AppDock page asks for it when you install a new app.

## 1.0.0

* Error messages show in front of an open dialog; before, they appeared behind it,
  under the dialog's dark backdrop.

## 0.1.2

* The agent follows the integration: when you install or update the AppDock integration,
  the agent switches to the same version by itself, so you no longer update the agent
  container by hand. Your apps keep running while it switches. Agents you build
  yourself aren't switched; to turn this off, set `AGENT_SELF_UPDATE=false`.
* Needs the 0.1.2 agent: update it once more by hand with
  `docker compose pull && docker compose up -d` in the agent's folder. From then on it
  follows the integration.

## 0.1.1

* Install a specific version of an app: the app's dialog in the App store lists the
  versions that have an image for your computer.
* *Auto update* installs an available update right away when you switch it on, and
  **Check for updates** runs the automatic updates too; before, they waited for the
  next check, up to 6 hours later.
* Apps that are updating show *Updating…* with a spinner on their **Update** button,
  also for automatic updates.
* Fixed: saving files in apps such as File editor failed, because the app's web
  interface got the file without its length.
* Needs the 0.1.1 agent: update it with `docker compose pull && docker compose up -d`
  in the agent's folder.

## 0.1.0

First public version of HomeAssistant AppDock: Home Assistant apps (formerly add-ons)
for Home Assistant Container.

* App store in the sidebar: browse, search and install apps from the official,
  community and any other app repository.
* Approval for sensitive access (host network, devices, privileges, folders).
* App web interfaces inside Home Assistant (ingress), behind your HA login.
* Automatic setup of MQTT, Wyoming and other integrations through discovery.
* Snapshots per app, and apps included in Home Assistant backups.
* Updates with one click, "Update all", or automatically.
