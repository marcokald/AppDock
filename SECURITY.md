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

## Supported versions

Only the latest release receives fixes.
