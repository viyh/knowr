# knowr: one image for the service, the CLI, the MCP adapter, and the vacuum.
# The last stage is the image; the dev stage is for scripts/dev.

ARG UV_IMAGE=ghcr.io/astral-sh/uv:python3.14-trixie-slim@sha256:7e6ab7c586d3c3f04c87402afbd6ff91173fc7b127f4ee76e89c57e95a7cfca6

FROM ${UV_IMAGE} AS deps

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/knowr

WORKDIR /src

# Dependencies first, so a code change doesn't reinstall them.
COPY pyproject.toml uv.lock ./
COPY knowr-mcp/pyproject.toml knowr-mcp/
COPY knowr-ui/pyproject.toml knowr-ui/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --all-packages --no-install-workspace

# DuckDB's full-text search extension, installed now so nothing downloads at run time.
RUN /opt/knowr/bin/python -c "import duckdb; duckdb.connect(config={'extension_directory': '/opt/knowr/share/duckdb'}).install_extension('fts')"


FROM ${UV_IMAGE} AS dev

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -m 1777 /cache /venv

COPY --from=deps /opt/knowr/share/duckdb /opt/duckdb
ENV KNOWR_DUCKDB_EXTENSIONS=/opt/duckdb


FROM deps AS build

COPY README.md ./
COPY src src
COPY knowr-mcp/src knowr-mcp/src
COPY knowr-ui/src knowr-ui/src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --all-packages --no-editable


FROM python:3.14-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

# Any user can write to these folders, so knowr also runs as another one with --user.
RUN groupadd --gid 10001 knowr \
    && useradd --uid 10001 --gid knowr --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin knowr \
    && install -d -m 1777 /data /run/knowr /var/cache/knowr

COPY --from=build /opt/knowr /opt/knowr

ENV PATH=/opt/knowr/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KNOWR_UI_PORT=8767 \
    KNOWR_DUCKDB_EXTENSIONS=/opt/knowr/share/duckdb

# Fails the build if the extension can't load without a network.
RUN --network=none python -c "import duckdb, os; duckdb.connect(config={'extension_directory': os.environ['KNOWR_DUCKDB_EXTENSIONS'], 'autoinstall_known_extensions': False}).load_extension('fts')"

USER knowr
VOLUME ["/data", "/run/knowr", "/var/cache/knowr"]
EXPOSE 8765 8767
CMD ["knowr", "serve"]
