# Security policy

## Reporting a vulnerability

Please **don't open a public issue** for security problems. Use GitHub's
[private vulnerability reporting](https://github.com/marcokald/AppDock/security/advisories/new)
instead, with a description, the steps to reproduce and the affected version. You'll get
a reply as soon as possible; this is a volunteer project, so there's no guaranteed
response time.

## Scope

In scope: the agent, the integration, and how they isolate and approve apps (for example
an app getting access it wasn't approved for, or reaching the agent's API).

Out of scope: vulnerabilities in apps themselves or in their repositories (report those
to the app's authors), and risks that come from approving access for an app you don't
trust. See [How it works and security](docs/architecture.md) and the
[disclaimer](DISCLAIMER.md).

## Limiting what a Home Assistant login can do

Anyone with an administrator login to your Home Assistant can install apps, and an app
you approve access for can reach your computer. To limit what a stolen login can do, set
these under the agent's `environment` (see `docker-compose.example.yml`):

- `ALLOW_INSTALL=false`: no new apps, not even from a backup. Installed apps can still
  be updated, started, stopped and uninstalled, and updates can't ask for more access
  than you approved.
- `ALLOWED_REPOSITORIES`: only these app repositories can be added.

These are set on the computer, not in Home Assistant, so they can't be changed from a
Home Assistant login. Remove `ALLOW_INSTALL=false` when you want to install an app.

## Supported versions

Only the latest release receives fixes.
