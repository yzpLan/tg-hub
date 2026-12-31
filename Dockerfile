# syntax=docker/dockerfile:1
ARG BASE_IMAGE=python:3.11-slim
FROM ${BASE_IMAGE}
ARG VERSION=1.0.1
ARG REVISION=unknown
ENV TG_HUB_SOURCE_REVISION=$REVISION
LABEL org.opencontainers.image.title="TG Hub" org.opencontainers.image.description="Self-hosted Telegram management hub" org.opencontainers.image.source="https://github.com/yzpLan/tg-hub" org.opencontainers.image.version="$VERSION" org.opencontainers.image.licenses="AGPL-3.0-only" org.opencontainers.image.revision="$REVISION"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=Asia/Shanghai
USER root
WORKDIR /opt/tg-hub
COPY requirements.txt LICENSE NOTICE ./
RUN python -m pip install --no-cache-dir --upgrade pip==26.3.1 setuptools==84.2.1 wheel==0.48.0 \
 && python -m pip install --no-cache-dir -r requirements.txt \
 && python -m pip check \
 && python -m pip uninstall -y wheel setuptools pip
COPY app ./app
COPY static ./static
COPY tools ./tools
RUN mkdir -p /data /downloads /archives && chown -R 1000:1001 /data /downloads /archives /opt/tg-hub
USER 1000:1001
EXPOSE 8786
HEALTHCHECK --interval=30s --timeout=4s --start-period=10s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8786/healthz', timeout=2)"
CMD ["python","-m","uvicorn","app.multi:app","--host","0.0.0.0","--port","8786","--workers","1","--no-access-log"]
