# Building the agent yourself

By default the AppDock agent uses the published image
`ghcr.io/marcokald/homeassistant-appdock-agent`. If you'd rather build it from source, for
example to review the code first or to run your own changes, follow these steps.

## Requirements

- Linux with Docker and Docker Compose v2 (amd64 or aarch64)
- git

## 1. Get the source

In the agent's folder (the one with its `docker-compose.yml`):

```bash
git clone https://github.com/marcokald/AppDock.git
```

To build a specific release instead of the latest code, check out its tag:

```bash
git -C AppDock checkout v0.1.0
```

## 2. Build from the Compose file

In the `homeassistant-appdock-agent` service, replace the `image:` line with a `build:`
line pointing at the agent folder, and give the image a local name:

```yaml
  homeassistant-appdock-agent:
    build: ./AppDock/agent
    image: homeassistant-appdock-agent:local
    # ... the rest of the service stays the same
```

Then build and start it:

```bash
docker compose up -d --build homeassistant-appdock-agent
```

Keep the `image:` name local (not `ghcr.io/...`), so neither `docker compose pull` nor
the agent's own switch to the integration's version replaces your build with the
published one.

## Building without Compose

You can also build the image on its own and refer to it by name in your Compose file:

```bash
docker build -t homeassistant-appdock-agent:local AppDock/agent
```

## Upgrading a self-built agent

1. Update **AppDock** in the Marketplace (HACS before Home Assistant 2026.11) and restart
   Home Assistant. Use the same version as the agent you build.
2. Get the new source and rebuild:

   ```bash
   git -C AppDock pull
   ```

   ```bash
   docker compose up -d --build homeassistant-appdock-agent
   ```

Your apps keep running while the agent restarts.

## Switching back to the published image

Replace the `build:` and `image:` lines with:

```yaml
    image: ghcr.io/marcokald/homeassistant-appdock-agent:latest
```

Then run:

```bash
docker compose pull homeassistant-appdock-agent
```

```bash
docker compose up -d homeassistant-appdock-agent
```
