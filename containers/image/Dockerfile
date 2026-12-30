# syntax=docker/dockerfile:1.29
# Thin Podverse bots layer over the Plan 01 hardened org-sandbox OCI image.
# Build from the repository root:
#   docker build -f containers/image/Dockerfile \
#     --build-arg BOT_BASE_IMAGE=ghcr.io/podverse/org-sandbox:latest \
#     -t podverse-bots:local .
ARG BOT_BASE_IMAGE=ghcr.io/podverse/org-sandbox:latest
FROM ${BOT_BASE_IMAGE}

ARG BOT_UID=1000
ARG BOT_GID=1000
ARG HERMES_AGENT_VERSION=0.19.0
ARG BOTS_LAYER_VERSION=0.1.0

LABEL org.opencontainers.image.title="podverse-bots" \
      org.opencontainers.image.description="Hardened non-root Hermes runtime for Podverse bot profiles" \
      org.opencontainers.image.source="https://github.com/podverse/bots" \
      org.opencontainers.image.version="${BOTS_LAYER_VERSION}" \
      org.opencontainers.image.licenses="AGPL-3.0-only"

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

USER root

# Install the Hermes Agent runtime from the pinned PyPI package in an isolated
# virtual environment; base image already supplies Python 3.11 and venv support.
RUN python3 -m venv /opt/hermes \
    && /opt/hermes/bin/python -m pip install --no-cache-dir "hermes-agent==${HERMES_AGENT_VERSION}" \
    && ln -sf /opt/hermes/bin/hermes /usr/local/bin/hermes \
    && hermes --version

# Rename the base image non-root account to the bot account and prepare its
# private HOME directory. Each container mounts only its own profile volume.
RUN set -eux; \
    if id -u agent >/dev/null 2>&1; then \
      old_gid="$(id -g agent)"; \
      old_group="$(getent group "${old_gid}" | cut -d: -f1)"; \
      if [ "${old_group}" != "bot" ]; then groupmod -n bot "${old_group}"; fi; \
      usermod -l bot -g bot -d /home/bot -m -s /bin/bash agent; \
    elif ! id -u bot >/dev/null 2>&1; then \
      if getent group "${BOT_GID}" >/dev/null 2>&1; then \
        groupmod -n bot "$(getent group "${BOT_GID}" | cut -d: -f1)"; \
      else \
        groupadd --gid "${BOT_GID}" bot; \
      fi; \
      useradd --uid "${BOT_UID}" --gid bot --create-home --home-dir /home/bot --shell /bin/bash bot; \
    fi; \
    mkdir -p \
      /home/bot/.hermes \
      /home/bot/.cache \
      /home/bot/.config \
      /home/bot/.local/share \
      /opt/podverse-bots; \
    chown -R bot:bot /home/bot; \
    chmod 0700 /home/bot /home/bot/.hermes

COPY --chmod=0555 scripts /opt/podverse-bots/scripts
COPY --chmod=0444 docs /opt/podverse-bots/docs
COPY --chmod=0444 containers/manifest.json /opt/podverse-bots/containers/manifest.json
COPY --chmod=0755 containers/image/entrypoint.sh /usr/local/bin/bot-entrypoint.sh
COPY --chmod=0755 containers/image/guard-model-home.sh /usr/local/bin/guard-model-home.sh
COPY --chmod=0755 containers/image/model-exec.py /usr/local/bin/bot-model-exec

ENV HOME=/home/bot \
    HERMES_HOME=/home/bot/.hermes \
    XDG_CACHE_HOME=/home/bot/.cache \
    XDG_CONFIG_HOME=/home/bot/.config \
    XDG_DATA_HOME=/home/bot/.local/share \
    PATH=/opt/hermes/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

USER bot
WORKDIR /opt/podverse-bots

ENTRYPOINT ["/usr/local/bin/bot-entrypoint.sh"]
CMD ["/bin/bash"]
