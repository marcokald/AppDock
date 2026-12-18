# Upgrading

## Regular upgrades

Update **AppDock** in the Marketplace (or under **Settings → Updates**) and restart
Home Assistant. Before Home Assistant 2026.11, update it in HACS. That's all: when Home
Assistant starts the integration, the agent switches to the same version by itself.
Installing an older version of the integration switches the agent back the same way.

How it works: the agent downloads its image for that version, points the image name in
your Compose file (for example `:latest`) at it, and starts a short-lived helper
container, `homeassistant-appdock-agent-updater`. The helper replaces the agent with one
that has the same name, folders, networks and settings. If the new agent doesn't keep
running, the helper starts the previous one again. Your apps keep running meanwhile;
the agent's log shows what happened.

## Updating the agent yourself

The agent doesn't switch by itself when you build its image yourself, when it's older
than 0.1.2, or when you set `AGENT_SELF_UPDATE=false`. Then update it after updating
the integration. With Docker Compose, in the agent's folder:

```bash
docker compose pull
```

```bash
docker compose up -d
```

Started with `docker run`? Get the new image, remove the container, and run your
`docker run` command again:

```bash
docker pull ghcr.io/marcokald/homeassistant-appdock-agent:latest
```

```bash
docker rm -f homeassistant-appdock-agent
```

Home Assistant shows a repair notice when the agent is older than the integration needs.
Your apps keep running while the agent restarts.

If you build the agent image yourself, see [Building the agent yourself](building-the-agent.md)
instead.
