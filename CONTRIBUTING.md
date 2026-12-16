# Contributing

Thanks for helping improve HomeAssistant AppDock! Bug reports, ideas and pull requests
are welcome.

## Reporting bugs

Open an issue with your AppDock, Home Assistant and Docker versions, the app involved,
and relevant logs (`docker logs homeassistant-appdock-agent` and the app's **Log** tab).
Remove personal data such as tokens and passwords first. Report security issues
privately; see [SECURITY.md](SECURITY.md).

## Development

```bash
# Agent
cd agent && pip install -r requirements.txt pytest pytest-aiohttp && pytest

# Integration (runs a real Home Assistant test instance against the real agent API;
# only Docker and git are faked)
pip install -r requirements_test.txt && pytest tests
```

The frontend (`custom_components/appdock/frontend/`) is plain JavaScript, loaded as ES
modules without a build step.

Please add tests for new behavior, keep changes focused, and update the
[changelog](CHANGELOG.md).

## Releasing (maintainers)

1. Set the new version in `custom_components/appdock/manifest.json` and
   `agent/appdock_agent/__init__.py`, and add it to the [changelog](CHANGELOG.md).
2. Tag and push, for example `git tag v0.1.0 && git push --tags`. The **Release**
   workflow (`.github/workflows/release.yml`) checks that the tag matches both versions,
   builds the agent image for amd64 and aarch64, pushes it to
   `ghcr.io/marcokald/homeassistant-appdock-agent` as `0.1.0`, `0.1` and `latest`, and
   creates a GitHub release with that version's changelog.
3. Only for the very first release: make the image **public** under GitHub → your
   profile → Packages → homeassistant-appdock-agent → Package settings. Until then,
   nobody else can pull the agent.
