# How it works and security

```
┌──────────────────────── your computer ─────────────────────────┐
│                                                                │
│  homeassistant  (official image, network_mode: host)           │
│   └─ custom_components/appdock ─────┐  Unix socket in          │
│                                     │  config/.appdock/        │
│  homeassistant-appdock-agent ◄──────┘  (0700, token auth)      │
│   ├─ /var/run/docker.sock  (the only container with it)        │
│   ├─ permission policy  (what each app may touch)              │
│   └─ Supervisor API at http://supervisor ◄── apps              │
│                                                                │
│  Docker network "appdock": 172.30.32.0/23, apps in 172.30.33.x │
└────────────────────────────────────────────────────────────────┘
```

- **Agent** (`agent/`): a small Python service and the only container with access to
  Docker. It reads app repositories, turns each app's `config.yaml` into a container (or
  builds it from its Dockerfile), and provides the parts of the Supervisor API that apps
  use. Each app gets its own token and only sees its own data, unless you approved more.
  On start it joins the app network at the Supervisor's address (`172.30.32.2`, alias
  `supervisor`), and creates the network first if it doesn't exist, so the Compose file
  needs no network setup.
- **Integration** (`custom_components/appdock/`): the AppDock page, a
  device per app, sidebar panels for app web interfaces, discovery, backups and actions.

## Security model

- Home Assistant never gets the Docker socket. The agent offers a narrow API ("install
  app X") and builds every container itself.
- The agent's API is a Unix socket in `config/.appdock/` (folder 0700, socket 0600).
  Every request needs the token that Home Assistant got when it paired.
- Pairing uses a one-time code. While AppDock isn't paired, the agent writes it to
  `config/.appdock/` so the integration can pair with one click; once paired, that file
  is removed and pairing again needs the code from `docker logs`. Codes change on every
  agent start, after each use and after 5 wrong attempts. Deleting the integration
  unpairs the agent.
- Apps never see `.appdock`: in apps with access to the HA config folder, the agent
  covers it with an empty, read-only layer, so they can't reach the socket or the code.
- Host network, privileged capabilities, devices, disabled AppArmor, full access, the HA
  config folder, backups and the manager role require your approval. An update that asks
  for more access waits for you. `docker_api` is never granted.
- App web interfaces are only reachable through Home Assistant's login (admins only,
  unless the app says otherwise). App ports aren't published, except discovery ports on
  `127.0.0.1`.
- The agent talks to Home Assistant with a dedicated system user, like the Supervisor;
  removing the integration deletes it.
- `ALLOWED_REPOSITORIES` limits which repositories can be added.
- `ALLOW_INSTALL=false` refuses new apps: installing, and restoring a backup of an app
  that isn't installed. Updates of installed apps still work, and can't ask for more
  access than was approved. With this, a stolen Home Assistant login can't be used to
  install an app with access to the computer.
- `INSTALL_PASSWORD` asks for a password for the same things. The agent derives a key
  from it at startup (PBKDF2, random salt) and drops the password from its environment.
  For each install, Home Assistant gets a single-use challenge from the agent, derives
  the same key from the password the user typed, and sends HMAC(key, challenge). Wrong
  answers lock installing for a while.
- The agent only replaces itself with its own published image
  (`ghcr.io/marcokald/homeassistant-appdock-agent`), in the version Home Assistant
  asks for; an agent built from source is never replaced. `AGENT_SELF_UPDATE=false`
  turns this off.

### Limits

The agent holds the Docker socket, which is equivalent to root on your computer: keep it
up to date and don't expose its socket elsewhere. An app you allow *full access*
(privileged) can reach the whole computer, including the agent. Approvals tell you what an app *can*
do; they don't make an untrusted app safe. Apps from third-party repositories aren't
reviewed by AppDock. Treat installing an app like running software from its author on
your computer.

Anyone with an administrator login to Home Assistant can install apps. To add security,
set `INSTALL_PASSWORD` on the agent, so installing asks for a password, or
`ALLOW_INSTALL=false` once your apps are installed: then a stolen login can't install
new ones.
