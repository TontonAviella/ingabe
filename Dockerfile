# Dockerfile — Mundi.ai application image
# Uses pre-built base image with GDAL, tippecanoe, LAStools, MapLibre.
#
# To rebuild the base image (only needed when native deps change):
#   docker build -f Dockerfile.base -t ghcr.io/tontonaviella/mundi-base:latest .
#   docker push ghcr.io/tontonaviella/mundi-base:latest

# ── ARG for base image (override from local builds or CI) ──
ARG BASE_IMAGE=ghcr.io/tontonaviella/mundi-base:latest

# ── Python dependencies ──
FROM ${BASE_IMAGE} AS python-builder
COPY --from=ghcr.io/astral-sh/uv:0.8.14 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

# Install development headers for building Python packages + gfortran for DSSAT.
# No git: no requirement is a git+ URL (add git back if one ever is).
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3-dev build-essential gfortran \
        libdbus-1-dev libdbus-glib-1-dev pkg-config \
        libgirepository1.0-dev libcairo2-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt /app/
# Install CPU-only torch before the rest of the Python stack so the image does
# not pull default CUDA wheels. CI runners have no GPU, so CUDA torch is wasted
# bytes and can exhaust disk/memory.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv venv && \
    grep -Ev '^(torch|torchvision|triton|nvidia-[^=]*|cuda-(bindings|pathfinder|toolkit))==' requirements.txt > /tmp/requirements-cpu.txt && \
    uv pip install \
        --index-strategy unsafe-best-match \
        --index-url https://download.pytorch.org/whl/cpu \
        --extra-index-url https://pypi.org/simple \
        "torch==2.12.1+cpu" "torchvision==0.27.1+cpu" && \
    uv pip install -r /tmp/requirements-cpu.txt

# ── Frontend build ──
FROM node:20-bookworm-slim AS frontend-builder
WORKDIR /app/frontendts
COPY frontendts/package*.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --legacy-peer-deps
ARG VITE_WEBSITE_DOMAIN
ARG VITE_AUTH_PROVIDER
ARG VITE_NOZA_SITE_URL
ARG VITE_POSTHOG_KEY=phc_W7tOZXWc5oPtpiYyyINii49GodL1NgyS6z30pNW8aTP
ARG VITE_POSTHOG_HOST=https://us.i.posthog.com
COPY frontendts/ ./
ENV VITE_WEBSITE_DOMAIN=$VITE_WEBSITE_DOMAIN \
    VITE_AUTH_PROVIDER=$VITE_AUTH_PROVIDER \
    VITE_NOZA_SITE_URL=$VITE_NOZA_SITE_URL \
    VITE_POSTHOG_KEY=$VITE_POSTHOG_KEY \
    VITE_POSTHOG_HOST=$VITE_POSTHOG_HOST \
    NODE_OPTIONS=--max-old-space-size=4096
RUN npm run build

# ── Final stage ──
FROM ${BASE_IMAGE} AS final
WORKDIR /app

# The user comes first so every COPY below can set the owner itself. Never
# `chown -R /app` after the copies: that stores the whole virtual environment
# (gigabytes) a second time in a new layer, on every build.
#
# /home/appuser must be appuser-owned: compose sets HOME there, and the app
# reads ~/.cache (src/services/pipeline_evidence.py) and ~/.cdsapirc
# (src/services/weather_service.py) from it. The `-m` flag to useradd creates
# /home/appuser in the first place; `-r` alone (system user) skips it.
RUN useradd -r -m -s /bin/false appuser \
    && chown appuser:appuser /app /home/appuser \
    && chmod 755 /home/appuser \
    && mkdir -p /cache/matplotlib /cache/torch /cache/ultralytics /cache/ingabe /tmp/ingabe_cache \
    && chown -R appuser:appuser /cache /tmp/ingabe_cache

# Copy Python virtual environment from builder
COPY --chown=appuser:appuser --from=python-builder /app/.venv /app/.venv
COPY --from=ghcr.io/astral-sh/uv:0.8.14 /uv /bin/uv
ENV PATH="/app/.venv/bin:$PATH"

# Pre-install DuckDB extensions so they don't need network access at runtime
RUN /app/.venv/bin/python -c "import duckdb; con = duckdb.connect(':memory:'); con.install_extension('spatial'); con.close()"

# Copy application files
COPY --chown=appuser:appuser . /app/
COPY --chown=appuser:appuser --from=frontend-builder /app/frontendts/dist /app/frontendts/dist
RUN find /app -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null; true
RUN chmod -R u+rwX,go+rX /app/src

# Setup environment
ENV PYTHONDONTWRITEBYTECODE=1 \
    DISPLAY=:99 \
    LANG=en_US.UTF-8 \
    PYTHONPATH="/app:/usr/local/lib/python3.11/dist-packages:/usr/lib/python3/dist-packages" \
    LD_LIBRARY_PATH="/usr/local/lib:/usr/lib" \
    GDAL_DATA="/usr/local/share/gdal" \
    GDAL_DRIVER_PATH="/usr/local/lib/gdalplugins" \
    XDG_CACHE_HOME="/cache" \
    MPLCONFIGDIR="/cache/matplotlib" \
    TORCH_HOME="/cache/torch" \
    YOLO_CONFIG_DIR="/cache/ultralytics"

USER appuser

ENTRYPOINT []
CMD ["bash", "/app/scripts/start-services.sh"]
