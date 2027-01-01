"""Validate version and pull-only package before building an official image."""
import ast, os, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
version = ast.literal_eval(ast.parse((ROOT / "app/version.py").read_text()).body[1].value)
if not re.fullmatch(r"\d+\.\d+\.\d+(?:-(?:alpha|beta|rc|dev)\.[1-9]\d*)?", version):
    raise SystemExit("Invalid release version")
for path, text in [
    ("compose.yml", f"image: tg-hub:{version}"),
    ("compose.release.yml", "ghcr.io/yzplan/tg-hub:latest"),
    ("Dockerfile", f"ARG VERSION={version}"),
]:
    if text not in (ROOT / path).read_text():
        raise SystemExit(f"Version mismatch: {path}")
if re.search(r"(?m)^\s+build\s*:", (ROOT / "compose.release.yml").read_text()):
    raise SystemExit("The release Compose must not build source")
ref = os.getenv("GITHUB_REF_NAME", "")
if not (ROOT / "LICENSE").is_file():
    raise SystemExit("Missing project license")
if "-dev." in version and os.getenv("GITHUB_ACTIONS")=="true":raise SystemExit("Local development build must not be published")
if os.getenv("GITHUB_REF_TYPE") == "tag" and ref != "v" + version:
    raise SystemExit("Git tag and application version differ")
if len(sys.argv) > 1 and sys.argv[1] != version:
    raise SystemExit("Requested version and application version differ")
print(version)
