# The research agent's computing environment. Build context: labs/calcofi.
# sandbox/Dockerfile.dockerignore limits the context to the files copied below.
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

COPY --from=ghcr.io/astral-sh/uv:0.10.4 /uv /usr/local/bin/uv

WORKDIR /opt/environment
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-default-groups --group research --no-install-project \
    --no-cache --compile-bytecode && rm /usr/local/bin/uv

ENV PATH=/opt/environment/.venv/bin:$PATH \
    PYTHONPATH=/opt/calcofi \
    PYTHONDONTWRITEBYTECODE=1 \
    CALCOFI_DATA_DIR=/data \
    CARTOPY_DATA_DIR=/opt/cartopy \
    MPLBACKEND=Agg \
    MPLCONFIGDIR=/tmp/matplotlib \
    HOME=/tmp \
    SOURCE_DATE_EPOCH=0

# Coastlines for maps, because the container has no network to fetch them later.
RUN python -c "import cartopy; from cartopy.io import shapereader as s; \
cartopy.config['data_dir'] = '/opt/cartopy'; \
[s.natural_earth(r, 'physical', n) for r in ('10m', '50m') for n in ('coastline', 'land')]"

COPY src/calcofi /opt/calcofi/calcofi
COPY docs/data.md /docs/data.md
COPY sandbox/session.py sandbox/helper.py /opt/sandbox/

WORKDIR /workspace
CMD ["sleep", "infinity"]
