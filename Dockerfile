# knowr: one image for the service, the CLI, the MCP server, and the vacuum.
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

# The model for searching by meaning, at one revision (Apache 2.0).
ARG MODEL_URL=https://huggingface.co/MongoDB/mdbr-leaf-ir/resolve/4262131b32c3182bd06e67e92ae69d7bd66e0c5c
ADD --checksum=sha256:258407cfa27c7e1e502a9c312abebb4f5241bf226972ffc366287f370a3567f1 ${MODEL_URL}/config.json /opt/knowr/share/model/config.json
ADD --checksum=sha256:da0e79933b9ed51798a3ae27893d3c5fa4a201126cef75586296df9b4d2c62a0 ${MODEL_URL}/tokenizer.json /opt/knowr/share/model/tokenizer.json
ADD --checksum=sha256:46ac231e9b955a8af80fc7f23a0ecc65b524f1df84a02c2c82cbca354fb207b4 ${MODEL_URL}/tokenizer_config.json /opt/knowr/share/model/tokenizer_config.json
ADD --checksum=sha256:5aa43c2f985a25296d5a5ce621c2f77376ca8091a47993c492fd5460b895b140 ${MODEL_URL}/special_tokens_map.json /opt/knowr/share/model/special_tokens_map.json
ADD --checksum=sha256:8c08cb4ecc00bad721b117a85738c537ceb9b85b3eedc52d9c6906fddaa55718 ${MODEL_URL}/onnx/model_quantized.onnx /opt/knowr/share/model/onnx/model_quantized.onnx
ADD --checksum=sha256:e77ea96a124230e23e5bac8e26c3ffe5410154973d8635673fa0220b06c13f8b ${MODEL_URL}/onnx/model_quantized.onnx_data /opt/knowr/share/model/onnx/model_quantized.onnx_data
RUN chmod -R a+rX /opt/knowr/share/model


# The secret scanner's rules, compiled once here for the tests.
FROM deps AS rules

RUN /opt/knowr/bin/python -c "from kingfisher_sdk import Rules; Rules([], cache_dir='/opt/kingfisher')" \
    && chmod -R a+rX /opt/kingfisher


FROM ${UV_IMAGE} AS dev

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -m 1777 /cache /venv

COPY --from=deps /opt/knowr/share/duckdb /opt/duckdb
COPY --from=deps /opt/knowr/share/model /opt/model
COPY --from=rules /opt/kingfisher /opt/kingfisher
ENV KNOWR_DUCKDB_EXTENSIONS=/opt/duckdb \
    KNOWR_SEARCH_MODEL=/opt/model \
    KNOWR_COMPILED_RULES=/opt/kingfisher


FROM deps AS build

COPY README.md ./
COPY src src
COPY knowr-mcp/src knowr-mcp/src
COPY knowr-ui/src knowr-ui/src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --all-packages --no-editable

# Adds the commit to each package's version, such as 0.1.0+1a2b3c4.
ARG COMMIT=
RUN [ -z "$COMMIT" ] || sed -i "s/^Version: .*/&+$(echo "$COMMIT" | cut -c 1-7)/" /opt/knowr/lib/python*/site-packages/knowr*.dist-info/METADATA


FROM python:3.14-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

# Any user can write to these folders, so knowr also runs as another one with --user.
RUN groupadd --gid 10001 knowr \
    && useradd --uid 10001 --gid knowr --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin knowr \
    && install -d -m 1777 /data /run/knowr /var/cache/knowr /var/cache/knowr/copies

COPY --from=build /opt/knowr /opt/knowr

# The scripts that run on the host, which knowr install and the knowr command read from here.
COPY scripts/knowr scripts/knowr-distill scripts/knowr-vacuum /opt/knowr/share/scripts/

ENV PATH=/opt/knowr/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KNOWR_UI_PORT=8767 \
    KNOWR_DUCKDB_EXTENSIONS=/opt/knowr/share/duckdb \
    KNOWR_SEARCH_MODEL=/opt/knowr/share/model

# Fails the build if the extension can't load without a network.
RUN --network=none python -c "import duckdb, os; duckdb.connect(config={'extension_directory': os.environ['KNOWR_DUCKDB_EXTENSIONS'], 'autoinstall_known_extensions': False}).load_extension('fts')"

USER knowr

# Fails the build if knowr's user can't load the search model without a network.
RUN --network=none python -m knowr.meaning

VOLUME ["/data", "/run/knowr", "/var/cache/knowr"]
EXPOSE 8765 8767
CMD ["knowr", "serve"]
