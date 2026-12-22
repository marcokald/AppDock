# <img src="custom_components/appdock/brand/icon.png" alt="" width="48" height="48" align="center"> HomeAssistant AppDock

[![Marketplace: custom repository](https://img.shields.io/badge/Marketplace-Custom_repository-41BDF5.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=marcokald&repository=AppDock&category=integration)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/marcokald/AppDock)](https://github.com/marcokald/AppDock/releases)

**Home Assistant apps (formerly add-ons) for Home Assistant Container.**

AppDock adds an app store to Home Assistant Container installs, so you can install and
manage apps such as Mosquitto, Zigbee2MQTT, Piper or AdGuard Home the same way as on
Home Assistant OS, using the official HA image unmodified.

<table>
  <tr>
    <td width="33%"><a href="docs/images/appdock-page.png"><img src="docs/images/appdock-page.png" alt="The AppDock page, opened from AppDock in the Home Assistant sidebar, showing the installed apps"></a></td>
    <td width="33%"><a href="docs/images/app-store.png"><img src="docs/images/app-store.png" alt="The App store tab of the AppDock page"></a></td>
    <td width="33%"><a href="docs/images/app-details.png"><img src="docs/images/app-details.png" alt="The details of an installed app, with Info, Documentation, Configuration and Log tabs"></a></td>
  </tr>
  <tr>
    <td align="center"><b>AppDock</b> in the sidebar: your apps</td>
    <td align="center">The <b>App store</b></td>
    <td align="center">Each app's details and settings</td>
  </tr>
</table>

> [!WARNING]
> **Use at your own risk.** Apps are Docker containers from repositories you choose,
> and AppDock's agent controls Docker on your computer. Only install apps you trust.
> See [DISCLAIMER.md](DISCLAIMER.md).

## Features

- **App store in Home Assistant**: browse, search and install apps. AppDock gets them
  from the same repository URLs as Home Assistant OS, the official
  [home-assistant/addons](https://github.com/home-assistant/addons) and the community
  [hassio-addons/repository](https://github.com/hassio-addons/repository), so all the
  apps you know are there. You can also add any other app repository by its URL.
- **Approval for sensitive access**: host network, devices, privileges and folders are
  only granted after you approve them.
- **App web interfaces** inside Home Assistant (ingress), behind your HA login.
- **Automatic setup** of MQTT, Wyoming (Piper, Whisper) and other integrations through
  discovery.
- **Snapshots** per app, and apps included in **Home Assistant backups**, restored like
  on Home Assistant OS.
- **Updates** with one click, "Update all", or automatically.

## How it works

<p align="center">
  <img src="docs/images/how-it-works.svg" alt="You manage apps from Home Assistant; the AppDock integration asks the AppDock agent, the only part with Docker access, to install, start and update apps, which run as containers next to Home Assistant." width="100%">
</p>

You use AppDock from Home Assistant. The **integration** passes your
requests to the **agent**, a small container next to Home Assistant and the only part
with access to Docker. The agent runs each app as a container, like Home Assistant OS
does, and apps show up in Home Assistant automatically.

More details in [How it works and security](docs/architecture.md).

## Requirements

- Linux with Docker and Docker Compose v2 (amd64 or aarch64)
- Home Assistant Container 2025.6 or newer
- Home Assistant's **Marketplace** (built in since 2026.11). On older versions, install
  [HACS](https://hacs.xyz/docs/use/download/download/) instead.

## Quick start

**1. Start the agent.** It runs next to Home Assistant in a container of its own and is
the only part with access to Docker. Home Assistant itself stays as it is.

> [!IMPORTANT]
> Mount **the folder that Home Assistant uses as `/config`** at `/homeassistant` in the
> agent. The agent puts its socket in that folder, and that's how Home Assistant finds
> and talks to it. With a different folder, the integration can't find the agent.
> Replace `/path/to/homeassistant/config` below with that folder.

With **Docker Compose**: create a folder for the agent, for example `~/appdock`, with
this `docker-compose.yml`:

```yaml
services:
  homeassistant-appdock-agent:
    image: ghcr.io/marcokald/homeassistant-appdock-agent:latest
    container_name: homeassistant-appdock-agent
    restart: unless-stopped
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - /path/to/homeassistant/config:/homeassistant   # HA's /config folder
      - ./apps-data:/data                              # apps and their data
      - ./share:/share
    # Recommended: set at least one of these, so someone who gets into your Home
    # Assistant account can't install apps with access to your computer.
    # environment:
    #   - INSTALL_PASSWORD=choose-a-long-password   # new apps only with this password
    #   - ALLOW_INSTALL=false                       # no new apps at all, set after installing your apps
```

You can also add this service to your Home Assistant Compose file instead. Either way,
start it in the folder with the Compose file:

```bash
docker compose up -d
```

Or with a single **`docker run`** command:

```bash
docker run -d --name homeassistant-appdock-agent --restart unless-stopped \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /path/to/homeassistant/config:/homeassistant \
  -v ~/appdock/apps-data:/data \
  -v ~/appdock/share:/share \
  ghcr.io/marcokald/homeassistant-appdock-agent:latest
```

That's all: the agent creates the Docker network for the apps itself (`appdock`, with
the same addresses as on Home Assistant OS), and apps use Home Assistant's time zone.
[`docker-compose.example.yml`](docker-compose.example.yml) has the Compose file with
comments and optional extras. Prefer to build the agent from source? See
[Building the agent yourself](docs/building-the-agent.md).

**2. Install the integration from the Marketplace.**

[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=marcokald&repository=AppDock&category=integration)

Or go to **Settings → Marketplace**, choose **Add from link** and paste
`https://github.com/marcokald/AppDock` as type **Integration**. Install
**AppDock**, then restart Home Assistant.

On Home Assistant before 2026.11, use HACS instead: **⋮ → Custom repositories**, add the
same URL as type **Integration**, download **AppDock** and restart Home Assistant.

<details>
<summary>Manual install, without the Marketplace or HACS</summary>

Copy the `custom_components/appdock` folder of a
[release](https://github.com/marcokald/AppDock/releases) into the
`custom_components` folder of your Home Assistant configuration. Replace `v0.1.0` with
the latest release, and `/path/to/homeassistant/config` with Home Assistant's `/config`
folder:

```bash
git clone --depth 1 --branch v0.1.0 https://github.com/marcokald/AppDock.git /tmp/appdock
```

```bash
cd /path/to/homeassistant/config && mkdir -p custom_components && rm -rf custom_components/appdock && cp -r /tmp/appdock/custom_components/appdock custom_components/ && rm -rf /tmp/appdock
```

```bash
docker restart homeassistant
```

You should now have `custom_components/appdock/manifest.json` in Home Assistant's config
folder. A manual install
isn't updated automatically, and Home Assistant doesn't tell you about new versions: to
upgrade, repeat these steps with the new release and restart Home Assistant; the agent
then switches to the same version by itself (see [Upgrading](docs/upgrading.md)).

</details>

**3. Add AppDock.**

[![Add integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=appdock)

Or go to **Settings → Devices & services → Add integration → AppDock**, and click
**Submit**. The agent is found and paired automatically. **AppDock** now appears in the
sidebar.

## Optional settings

Add these to the `volumes` of the agent's Compose file, then run `docker compose up -d`
in its folder. With `docker run`, add them as `-v` options instead and start the
container again (`docker rm -f homeassistant-appdock-agent`, then the same command).

| Purpose | Line to add |
|---|---|
| Sound for apps like VLC (1000 = your user ID, `id -u`) | `- /run/user/1000/pulse/native:/run/audio/pulse.sock` |
| Certificates for apps with an `ssl` option (Vaultwarden, ...) | `- ./ssl:/ssl` |
| Media folder for apps | `- ./media:/media` |

To only allow certain app repositories, set `ALLOWED_REPOSITORIES` (see the Compose file).

Once you've installed the apps you want, you can block new ones with
`ALLOW_INSTALL=false`. Your apps keep running and updating, but nothing new can be
installed, so someone who gets into your Home Assistant account can't add a (malicious)
app with access to your computer. Remove the line when you want to install an app again. Or set `INSTALL_PASSWORD` to a password of your own: the
AppDock page then asks for it whenever you install a new app. See
[SECURITY.md](SECURITY.md#limiting-what-a-home-assistant-login-can-do) for details.

## Documentation

- [User guide](docs/user-guide.md): using AppDock, snapshots and backups, updates, your
  own apps, troubleshooting
- [How it works and security](docs/architecture.md)
- [Upgrading](docs/upgrading.md)
- [Building the agent yourself](docs/building-the-agent.md)
- [Changelog](CHANGELOG.md)

## Contributing

Bug reports and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for
development and testing. Please report security issues privately, as described in
[SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE). Provided as is, without warranty; see [DISCLAIMER.md](DISCLAIMER.md).

HomeAssistant AppDock is an independent community project, not affiliated with or
endorsed by Home Assistant, the Open Home Foundation or Nabu Casa.
