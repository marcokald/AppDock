# Upgrading

## Regular upgrades

1. Update **AppDock** in the Marketplace (or under **Settings → Updates**) and restart
   Home Assistant. Before Home Assistant 2026.11, update it in HACS.
2. Update the agent. With Docker Compose, in the agent's folder:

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
