ARG OPENCODE_VERSION=2.4.6
ARG DOCKER_CLI_VERSION=29.10.1
ARG DOCKER_COMPOSE_VERSION=v5.8.1
ARG CODERABBIT_VERSION=0.9.8

FROM python:3.14-slim AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl ca-certificates gnupg git unzip openssl \
    && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
      | gpg --dearmor -o /usr/share/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
      | tee /etc/apt/sources.list.d/githubcli.list > /dev/null \
    && apt-get update && apt-get install -y --no-install-recommends gh \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /uvx /bin/

ARG OPENCODE_VERSION
RUN curl -fsSL https://opencode.ai/v2/install | bash -s -- --version "${OPENCODE_VERSION}"

ARG WI_VERSION=v0.2.2
RUN curl -LsSf "https://raw.githubusercontent.com/manti-by/wi/${WI_VERSION}/install.sh" | sh -s -- --version "${WI_VERSION}" --dir /usr/local/bin

ARG CODERABBIT_VERSION
RUN curl -fsSL https://cli.coderabbit.ai/install.sh | CODERABBIT_VERSION="${CODERABBIT_VERSION}" CODERABBIT_INSTALL_DIR=/usr/local/bin CI=1 sh

ARG DOCKER_CLI_VERSION
ARG DOCKER_COMPOSE_VERSION
RUN curl -fsSL "https://download.docker.com/linux/static/stable/x86_64/docker-${DOCKER_CLI_VERSION}.tgz" -o /tmp/docker.tgz \
    && tar -xzf /tmp/docker.tgz -C /tmp docker \
    && mkdir -p /tmp/docker-cli-plugins \
    && curl -fsSL "https://github.com/docker/compose/releases/download/${DOCKER_COMPOSE_VERSION}/docker-compose-linux-x86_64" \
      -o /tmp/docker-cli-plugins/docker-compose \
    && chmod +x /tmp/docker-cli-plugins/docker-compose \
    && rm /tmp/docker.tgz

WORKDIR /app/

COPY pyproject.toml uv.lock ./

ENV UV_PROJECT_ENVIRONMENT="/opt/venv"

RUN uv sync --frozen --no-dev --no-cache

FROM oven/bun:1 AS bun

FROM rust:1-slim AS rust

FROM python:3.14-slim

ARG OPENCODE_VERSION
ARG DOCKER_CLI_VERSION
ARG DOCKER_COMPOSE_VERSION
ARG CODERABBIT_VERSION

RUN apt-get update && apt-get install -y --no-install-recommends \
    git vim-tiny gnupg openssh-client gcc g++ make libc6-dev pkg-config \
    && rm -rf /var/lib/apt/lists/* \
    && ln -s /usr/bin/vim.tiny /usr/local/bin/vim

RUN useradd -m -s /bin/bash -d /home/demetra demetra

COPY --from=builder /root/.opencode/bin/opencode /usr/local/bin/opencode
RUN opencode --version | grep -qF "${OPENCODE_VERSION}"
COPY --from=builder /usr/local/bin/wi /usr/local/bin/wi
COPY --from=builder /usr/local/bin/coderabbit /usr/local/bin/coderabbit
RUN coderabbit --version | grep -qF "${CODERABBIT_VERSION}"
COPY --from=builder /usr/bin/gh /usr/bin/gh
COPY --from=bun /usr/local/bin/bun /usr/local/bin/bun
COPY --from=builder /bin/uv /bin/uvx /bin/
COPY --from=builder --chown=demetra:demetra /opt/venv /opt/venv
COPY --from=rust --chown=demetra:demetra /usr/local/cargo /usr/local/cargo
COPY --from=rust --chown=demetra:demetra /usr/local/rustup /usr/local/rustup
COPY --from=builder /tmp/docker/docker /usr/local/bin/docker
COPY --from=builder /tmp/docker-cli-plugins /usr/local/lib/docker/cli-plugins
RUN docker --version | grep -qF "${DOCKER_CLI_VERSION}" \
    && docker compose version | grep -qF "${DOCKER_COMPOSE_VERSION}"

RUN mkdir -p /home/demetra/.config/gh /home/demetra/.config/opencode/agents /home/demetra/.config/opencode/skills /home/demetra/.local/share/opencode \
    && chown -R demetra:demetra /home/demetra

# Staged outside /home/demetra: that directory is a persistent volume in every
# stack, so a copy baked straight into ~/.config would be shadowed by whatever
# the volume already holds. The entrypoint syncs these into the config at start.
COPY --chown=demetra:demetra .opencode/agents/ /opt/demetra/opencode/agents/
COPY --chown=demetra:demetra .opencode/skills/ /opt/demetra/opencode/skills/
RUN chmod 755 /opt/demetra/opencode/agents /opt/demetra/opencode/skills \
    && find /opt/demetra/opencode/agents /opt/demetra/opencode/skills -type d -exec chmod 755 {} + \
    && find /opt/demetra/opencode/agents /opt/demetra/opencode/skills -type f -exec chmod 644 {} +

RUN mkdir -p /srv/demetra/src/ /var/log/demetra/ /tmp/demetra \
    && chown -R demetra:demetra /srv/demetra/src/ /var/log/demetra/ /tmp/demetra/

COPY demetra/ /opt/demetra/src/demetra/
COPY pyproject.toml /opt/demetra/src/pyproject.toml
RUN chmod -R go-w /opt/demetra/src

COPY configs/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
COPY configs/derive-opencode-config.py /usr/local/bin/derive-opencode-config.py
RUN chmod +x /usr/local/bin/docker-entrypoint.sh /usr/local/bin/derive-opencode-config.py

ENV PATH="/usr/local/cargo/bin:/opt/venv/bin:$PATH"
ENV UV_PATH="/bin/uv"
ENV CARGO_HOME="/usr/local/cargo"
ENV RUSTUP_HOME="/usr/local/rustup"

ENTRYPOINT ["docker-entrypoint.sh"]

USER demetra
WORKDIR /srv/demetra/src/

CMD ["python", "main.py", "--help"]
