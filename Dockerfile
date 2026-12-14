# syntax=docker/dockerfile:1
FROM python:3.11-slim

ARG SUPERCRONIC_VERSION=v0.2.33
ARG TARGETARCH
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl libpq5 \
    && curl -fsSLo /usr/local/bin/supercronic \
       "https://github.com/aptible/supercronic/releases/download/${SUPERCRONIC_VERSION}/supercronic-linux-${TARGETARCH}" \
    && chmod +x /usr/local/bin/supercronic \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 10001 etl
WORKDIR /app
# Source edits should not reinstall the browser or third-party dependencies.
COPY pyproject.toml docker-constraints.txt ./
RUN --mount=type=cache,id=dw-korea-rental-pip,target=/root/.cache/pip \
    python -c 'import tomllib; print(*tomllib.load(open("pyproject.toml", "rb"))["project"]["dependencies"], sep="\n")' > /tmp/etl-requirements.txt \
    && pip install -c docker-constraints.txt -r /tmp/etl-requirements.txt \
    && rm /tmp/etl-requirements.txt
RUN patchright install --with-deps chromium \
    && chown -R etl:etl /ms-playwright

COPY README.md ./
COPY src src
COPY config config
COPY scheduler/crontab /etc/korean-rental-etl/crontab

RUN --mount=type=cache,id=dw-korea-rental-pip,target=/root/.cache/pip pip install --no-deps . \
    && pip check \
    && mkdir -p /var/lib/korean-rental-etl /var/log/korean-rental-etl \
    && chown -R etl:etl /app /var/lib/korean-rental-etl /var/log/korean-rental-etl

USER etl
HEALTHCHECK CMD ["etl-runner", "healthcheck"]
ENTRYPOINT ["supercronic", "-passthrough-logs", "/etc/korean-rental-etl/crontab"]
