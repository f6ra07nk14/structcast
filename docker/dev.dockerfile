ARG PY_VERSION=3.13
FROM python:${PY_VERSION}-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.13.17 /uv /uvx /bin/

# Install build dependencies for compiling Python packages and Node.js
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Define Python versions variable
ARG PYTHON_VERSIONS="3.9 3.10 3.11 3.12 3.13 3.14.11 3.15.3"

# Set working directory
ENV HOME=/app
WORKDIR /app

# Configure UV cache directory (persistent across HOME changes)
ENV UV_CACHE_DIR=/app/.cache/uv
ENV UV_PYTHON_INSTALL_DIR=/app/.local/share/uv/python

# Install multiple Python versions
RUN uv python install $PYTHON_VERSIONS && \
    for version in $PYTHON_VERSIONS; do \
        interpreter="$(uv python find --managed-python "$version")" || exit 1; \
        "$interpreter" -c 'import sys; print(sys.version); sys.exit(sys.version_info.releaselevel != "final")' || exit 1; \
    done

# Install dependencies using uv sync (recommended method)
# The venv created in /app/.venv will be reused in CI via PATH
RUN --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=README.md,target=README.md \
    --mount=type=bind,source=tox.ini,target=tox.ini \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --python /usr/local/bin/python --frozen --no-install-project --dev --group tox

# Activate virtual environment and set up PATH to use installed tools
ENV PATH="/app/.venv/bin:${PATH}"

# Set Python path
ENV PYTHONPATH=/app/src

