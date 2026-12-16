# Multi-arch Python base (amd64, aarch64). Override with --build-arg BASE=... if needed.
ARG BASE=python:3.13-alpine
FROM ${BASE}

RUN apk add --no-cache git tini

WORKDIR /opt/agent
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY appdock_agent ./appdock_agent

ENV PYTHONUNBUFFERED=1
LABEL org.opencontainers.image.title="AppDock agent" \
      org.opencontainers.image.description="Runs Home Assistant apps on Home Assistant Container" \
      org.opencontainers.image.licenses="MIT"
# Some base images start an init system; the agent is a single process, so use tini.
ENTRYPOINT ["/sbin/tini", "--"]
CMD ["python", "-m", "appdock_agent"]
