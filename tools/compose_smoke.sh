#!/bin/sh
# Smoke test the pull-only Compose against an already available image,
# in a new throwaway project with empty mount directories and random port.
set -eu
cd "$(dirname "$0")/.."
export TG_HUB_IMAGE="${1:?Specify the tested image}"
export TG_HUB_BIND=127.0.0.1 TG_HUB_PORT=0
export TG_HUB_ADMIN_USERNAME=qa-admin TG_HUB_ADMIN_PASSWORD=qa-fresh-install
export PUID="$(id -u)" PGID="$(id -g)"
tmp="$(mktemp -d -t tg-hub-release-XXXXXX)"
project="tghubqa$(date +%s)$$"
export TG_HUB_DATA_DIR="$tmp/data" TG_HUB_DOWNLOAD_DIR="$tmp/downloads" TG_HUB_ARCHIVE_DIR="$tmp/archives"
mkdir -p "$TG_HUB_DATA_DIR" "$TG_HUB_DOWNLOAD_DIR" "$TG_HUB_ARCHIVE_DIR"
cleanup(){
  docker compose -p "$project" -f compose.release.yml down --remove-orphans >/dev/null 2>&1 || true
  case "$tmp" in /tmp/tg-hub-release-*|/var/tmp/tg-hub-release-*) rm -rf -- "$tmp";; esac
}
trap cleanup EXIT
docker compose -p "$project" -f compose.release.yml config -q
docker compose -p "$project" -f compose.release.yml up -d --pull never --wait --wait-timeout 90
docker compose -p "$project" -f compose.release.yml exec -T tg-hub python - <<'PY'
import json,urllib.request,http.cookiejar
from pathlib import Path
from app.version import VERSION
base="http://127.0.0.1:8786"
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
assert json.load(op.open(base+"/healthz"))=={"ok":True,"version":VERSION}
req=urllib.request.Request(base+"/api/login",data=json.dumps({"username":"qa-admin","password":"qa-fresh-install"}).encode(),headers={"Content-Type":"application/json"})
assert json.load(op.open(req))["username"]=="qa-admin"
assert json.load(op.open(base+"/api/dashboard"))["stats"]["messages"]==0
assert json.load(op.open(base+"/api/workspaces"))[0]["user_id"]==""
assert json.load(op.open(base+"/api/archive/info"))["directory"]=="/archives"
from app import archive_store
assert archive_store.refresh_file_presence()==0
from app import db
assert not db.rows("SELECT 1 FROM events WHERE kind='archive' AND level='warning' AND detail LIKE '%归档维护异常%'")
assert not list(Path("/downloads").iterdir()) and not list(Path("/archives").iterdir())
assert Path("/data/hub.sqlite3").is_file()
print("PASS: fresh pull-only Compose, first login, empty independent mounts, dashboard")
PY
