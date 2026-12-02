FROM python:3.12-slim

# Optional PyPI mirror for air-gapped builds.
ARG PIP_INDEX_URL=""

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Runtime dependencies only (--only main skips the dev group).
COPY pyproject.toml poetry.lock ./
RUN [ -n "$PIP_INDEX_URL" ] || unset PIP_INDEX_URL; \
    pip install --no-cache-dir poetry==2.3.1 \
    && poetry config virtualenvs.create false \
    && poetry install --only main --no-root

COPY icecream ./icecream

# Default REGISTRY_DATA_DIR (./data) must be writable without a volume too.
RUN mkdir -p data && chown 1001 data

USER 1001
EXPOSE 3000
# One worker (python -m icecream runs uvicorn with workers=1): sessions are in
# process memory and only one process may use the registry file.
CMD ["python", "-m", "icecream"]
