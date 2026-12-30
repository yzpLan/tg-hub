# syntax=docker/dockerfile:1
ARG BASE_IMAGE=python:3.11-slim
FROM ${BASE_IMAGE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=Asia/Shanghai
USER root
WORKDIR /opt/tg-hub
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY static ./static
COPY tools ./tools
RUN mkdir -p /data /downloads /archives && chown -R 1000:1001 /data /downloads /archives /opt/tg-hub
USER 1000:1001
EXPOSE 8786
HEALTHCHECK --interval=30s --timeout=4s --start-period=10s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8786/healthz', timeout=2)"
CMD ["python","-m","uvicorn","app.multi:app","--host","0.0.0.0","--port","8786","--workers","1","--no-access-log"]
