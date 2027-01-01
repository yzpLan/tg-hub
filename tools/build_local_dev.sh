#!/bin/sh
# Local, offline overlay for source-only dev iterations with unchanged dependencies.
# Never builds/pushes a stable/latest image; never starts a real workspace.
set -eu
cd "$(dirname "$0")/.."
version="$(python3 tools/check_release.py)"
case "$version" in *-dev.*) ;; *) echo "Only a local -dev build is allowed" >&2; exit 1;; esac
base=ghcr.io/yzplan/tg-hub:1.1.4
docker image inspect "$base" >/dev/null
docker run --rm --network none --entrypoint cat "$base" /opt/tg-hub/requirements.txt | cmp - requirements.txt
docker build --pull=false --network none --build-arg LOCAL_BASE="$base" --build-arg VERSION="$version" -t "tg-hub:$version" -f - . <<'DOCKER'
ARG LOCAL_BASE=ghcr.io/yzplan/tg-hub:1.1.4
FROM ${LOCAL_BASE}
ARG VERSION
ENV TG_HUB_SOURCE_REVISION=local-dev
LABEL org.opencontainers.image.version="${VERSION}" org.opencontainers.image.revision="local-dev"
COPY --chown=1000:1001 app /opt/tg-hub/app
COPY --chown=1000:1001 static /opt/tg-hub/static
COPY --chown=1000:1001 tools /opt/tg-hub/tools
DOCKER
docker run --rm --network none --entrypoint python "tg-hub:$version" -c "from app.version import VERSION; assert VERSION == '$version'; print(VERSION)"
