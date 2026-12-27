# FarenAI for a server: the API and the built interface in one image.
FROM node:24-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS interface
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend ./
RUN npm run build

FROM docker:29-cli@sha256:cc8dfc3346c62e18fef4a763004e6a4a09edbe23c2796b5a531bc416fea27439 AS docker-cli

FROM ghcr.io/astral-sh/uv:python3.12-trixie-slim@sha256:fd279291e8bc9a27f105c097ecb4827625ef874b142a214bad13304dbeaaab91
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /opt/faren
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --locked --no-dev --no-install-project
COPY backend ./backend
RUN uv sync --locked --no-dev --no-editable
COPY --from=interface /src/dist ./ui
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker-cli /usr/local/libexec/docker/cli-plugins/docker-buildx /usr/local/libexec/docker/cli-plugins/docker-buildx

# UID 1000 is also the user of the engine container, so both can use the shared run directory.
RUN useradd --uid 1000 --create-home faren \
    && install -d -o faren -g faren -m 0700 /srv/faren/data /srv/faren/run
ENV PATH=/opt/faren/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    FAREN_DB_PATH=/srv/faren/data/faren.db \
    FAREN_MASTER_KEY_PATH=/srv/faren/data/master.key \
    FAREN_RUN_DIR=/srv/faren/run \
    FAREN_UI_DIR=/opt/faren/ui \
    FAREN_SANDBOX_RLIMITS=1 \
    DOCKER_HOST=unix:///srv/faren/run/docker.sock
USER faren
EXPOSE 8000
CMD ["faren", "serve"]
