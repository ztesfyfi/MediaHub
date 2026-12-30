FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /opt/mediahub

RUN apt-get update \
    && apt-get install -y --no-install-recommends openjdk-21-jre-headless \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml alembic.ini ./
COPY migrations ./migrations
COPY app ./app
COPY provider_runner ./provider_runner
RUN pip install --no-cache-dir .

RUN groupadd --system --gid 10001 mediahub \
    && useradd --system --uid 10001 --gid mediahub --home-dir /opt/mediahub mediahub \
    && groupadd --system --gid 10002 provider-runner \
    && useradd --system --uid 10002 --gid provider-runner --home-dir /nonexistent --shell /usr/sbin/nologin provider-runner \
    && mkdir -p /data /providers \
    && chown -R mediahub:mediahub /opt/mediahub /data /providers \
    && chmod 755 /providers

USER mediahub
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
