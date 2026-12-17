FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS base

FROM base AS build
ENV PIP_NO_CACHE_DIR=1
WORKDIR /build

COPY docker/requirements-runtime.lock ./
RUN python -m pip install --only-binary=:all: pip==26.3.1 setuptools==84.0.0 \
 && python -m venv --without-pip /opt/venv \
 && python -m pip --python /opt/venv install --only-binary=:all: --no-deps -r requirements-runtime.lock

COPY pyproject.toml README.md ./
COPY src ./src
RUN python -m pip wheel --no-deps --no-build-isolation --wheel-dir /wheels . \
 && python -m pip --python /opt/venv install --no-index --no-deps /wheels/aekb-*.whl \
 && python -m pip --python /opt/venv check

FROM base AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AEKB_ROOT=/app \
    PATH="/opt/venv/bin:${PATH}"

WORKDIR /app

COPY --from=build /opt/venv /opt/venv
COPY skills ./skills
COPY schemas ./schemas
COPY scripts/pipeline/build_search_index.py scripts/pipeline/grounding_engine.py scripts/pipeline/registry_db.py ./scripts/pipeline/

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      libc-bin=2.41-12+deb13u6 libc6=2.41-12+deb13u6 \
      libssl3t64=3.5.10-1~deb13u1 openssl=3.5.10-1~deb13u1 openssl-provider-legacy=3.5.10-1~deb13u1 \
      libzstd1=1.5.7+dfsg-1+deb13u1 \
      login.defs=1:4.17.5-0+deb13u1 passwd=1:4.17.5-0+deb13u1 \
 && rm -rf /var/lib/apt/lists/* \
 && /usr/local/bin/python -m pip uninstall -y pip \
 && useradd --create-home --uid 10001 aekbuser \
 && install -d -o aekbuser -g aekbuser /app/data
USER aekbuser

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
    CMD ["python", "-c", "import json; from urllib.request import urlopen; from aekb.config import AEKBSettings; result = json.load(urlopen(f'http://127.0.0.1:{AEKBSettings().api_port}/ready', timeout=3)); raise SystemExit(result['status'] != 'ready' or result['degraded'])"]

CMD ["python", "-m", "aekb.cli", "health"]
