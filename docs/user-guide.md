# User guide

## The AppDock page

Open **AppDock** in the sidebar. It has three tabs:

- **Installed**: your apps. Each card has **Open** (the app's web interface), **Info**,
  **Uninstall** and **Auto update**, plus **Start** or **Update** when relevant. The **⋮**
  menu has Restart, Stop, Configuration, Log, Documentation and Take snapshot.
  **Check for updates** and **Update all** are at the top.
- **App store**: search and filter apps, see download sizes and badges for apps that
  need approval or can't run here. **Install** uses the default settings; **Customize &
  install…** lets you set options and ports first. To install an older version, pick it
  next to **Version** in the app's dialog: the list only has versions with an image for
  your computer (up to the newest the repository offers). An older version shows up as
  an update afterwards. **Repositories** adds or removes app repositories.
- **Snapshots**: restore, download or delete app snapshots.

Clicking an app opens its details with the tabs **Info** (start/stop, update and the
switches *Start on boot*, *Watchdog*, *Auto update* and *Show in sidebar*),
**Documentation**, **Configuration** (options and network ports) and **Log**.

Each app also appears as a device under **Settings → Devices & services → AppDock**, with
a *Running* switch and an *Update* entity you can use in automations. **Add app** and an
app's **Reconfigure** on that page open the AppDock page (the App store, or the app's
Configuration tab) in a new tab; the dialog closes by itself once you're done.

![The AppDock integration page in Home Assistant, with an entry per installed app](images/integration-page.png)

## Snapshots and Home Assistant backups

- **Snapshots** are manual and per app: **⋮ → Take snapshot** saves the app's data,
  configuration and settings to `apps-data/backups`. Restore them from the Snapshots tab.
- **Home Assistant backups include all apps.** Right before HA makes a backup, AppDock
  snapshots every app so it ends up inside HA's backup.
- **Restoring an HA backup restores the apps** like Home Assistant OS does: every app
  from the backup comes back with its version, settings, data and running state, and
  apps that weren't in the backup are removed. Each app's previous state is first saved
  as a *before-restore* snapshot, so you can undo this per app. A notification shows
  what was restored.

## Updates

AppDock checks for app updates every 6 hours (set `UPDATE_CHECK_HOURS` on the agent).
Updates appear on the AppDock page and under **Settings → Updates**. With *Auto update*
on, an app updates by itself, unless the new version asks for more access than you
approved. Switching *Auto update* on, or **Check for updates**, installs an available
update right away; the app's **Update** button shows *Updating…* while it runs.

## Your own apps

Put an app folder (`config.yaml`, `Dockerfile` and optionally `build.yaml`) in
`apps-data/local_apps/<name>/`. It appears in the store under **Local** and is built on
install, with the same build arguments as on Home Assistant OS.

## Actions

For scripts and automations: `appdock.list_store`, `appdock.app_details`,
`appdock.install`, `appdock.uninstall`, `appdock.set_options`, `appdock.logs`,
`appdock.add_repository`, `appdock.remove_repository` and `appdock.reload_store`.

## Troubleshooting

| Problem | Solution |
|---|---|
| AppDock isn't found when adding the integration | Check that `homeassistant-appdock-agent` is running and has your HA config folder mounted at `/homeassistant`. The pairing code is in `docker logs homeassistant-appdock-agent`. |
| "SSL certificate missing" on an app | Turn the app's `ssl` option off, or mount a folder with `fullchain.pem` and `privkey.pem` at `/ssl` (see the README). |
| No sound from VLC or similar apps | Add the sound line from the README. After logging in to your desktop again, run `docker restart homeassistant-appdock-agent`. |
| Tailscale: "TUN device tailscale0 is busy" | Tailscale is also installed on the computer itself. Use that instead, stop it (`sudo systemctl disable --now tailscaled`), or turn on the app's `userspace_networking` option. |
| An app's web page says it isn't reachable | The app isn't running or is still starting: check its **Log** tab. |

## What's supported

| | |
|---|---|
| ✅ | Official, community and other repositories; prebuilt images and local builds |
| ✅ | App options, ports, folders, devices, capabilities and host network (with approval) |
| ✅ | Services (`mqtt`), discovery, `auth_api` and the Home Assistant API for apps |
| ✅ | App web interfaces (ingress), including websockets and streaming |
| ✅ | Snapshots, HA backups and restore, updates and auto-update |
| ⏳ | Supervisor features without an equivalent here: OS, host D-Bus, AppArmor profiles, mounts, jobs |
| ❌ | `docker_api` (on purpose) |
