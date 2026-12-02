FROM python:3.12-slim

# Optional PyPI mirror for air-gapped builds.
ARG PIP_INDEX_URL=""

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Runtime dependencies only. Poetry runs in a throwaway venv just to turn the lock into pinned
# requirements (poetry export reads the lock and downloads nothing); pip then installs them, so
# PIP_INDEX_URL covers every download. Neither Poetry nor its dependencies stay in the image.
# The export keeps the lock's hashes, so pip verifies every file: a mirror must serve PyPI's
# files byte-for-byte. The shared library is a wheel in vendor/ (see vendor/SHA256SUMS); the
# export names it by path, so vendor/ must be in place first.
COPY pyproject.toml poetry.lock ./
COPY vendor ./vendor
RUN [ -n "$PIP_INDEX_URL" ] || unset PIP_INDEX_URL; \
    python -m venv /tmp/poetry-venv \
    && /tmp/poetry-venv/bin/pip install --no-cache-dir poetry==2.3.1 poetry-plugin-export==1.10.2 \
    && /tmp/poetry-venv/bin/poetry export -f requirements.txt --only main \
        -o /tmp/runtime-requirements.txt \
    && pip install --no-cache-dir -r /tmp/runtime-requirements.txt \
    && rm -rf /tmp/poetry-venv /tmp/runtime-requirements.txt

COPY icecream ./icecream

# Default REGISTRY_DATA_DIR (./data) must be writable without a volume too.
RUN mkdir -p data && chown 1001 data

USER 1001
EXPOSE 3000
# One worker (python -m icecream runs uvicorn with workers=1): the SQLite session and
# registry files must not be shared between processes.
CMD ["python", "-m", "icecream"]
