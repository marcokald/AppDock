# Disclaimer

**HomeAssistant AppDock is provided "as is", without warranty of any kind. You use it
entirely at your own risk.** This applies to this version and to any copy or modified
version shared by others.

## What AppDock can do on your computer

AppDock installs and runs software ("apps") in Docker containers on your computer. To do
that, its agent container has access to the Docker socket, which gives it the same power
as the root user of your system. The apps themselves can:

* read and change your data and settings, including your Home Assistant configuration if
  you approve that access;
* use your network, devices (USB, Zigbee, Bluetooth, ...), sound and, when you approve
  it, run with elevated privileges or on your host network;
* download and run code from the internet when they are installed or updated.

**An app can be malicious, contain bugs or security holes, or be taken over later.**
AppDock asks for your approval before an app gets sensitive access, but it cannot tell
whether an app or its author can be trusted, and it cannot make an untrusted app safe.

## Your responsibility

* Only add app repositories and install apps from sources you trust.
* Review the access an app asks for before approving it, and again when an update asks
  for more.
* Keep backups of your data, and test restores.
* Keep AppDock, Docker, your operating system and your apps up to date.
* If you share or modify AppDock, you are responsible for your version; the original
  authors are not.

## No liability

To the maximum extent permitted by law, the authors and contributors of HomeAssistant
AppDock are not liable for any damage or loss arising from its use or misuse, including
data loss, security incidents, downtime, damage to hardware, or harm caused by apps or
containers started through it. See the [LICENSE](LICENSE) (MIT) for the full terms.

## Not affiliated

HomeAssistant AppDock is an independent community project. It is not affiliated with,
endorsed by or supported by Home Assistant, the Open Home Foundation or Nabu Casa.
"Home Assistant" is a trademark of its respective owner and is used here only to
describe what this project works with. App repositories and apps are made by their own
authors, who are responsible for them.
