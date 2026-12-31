"""Review published Python advisories without transmitting local user data."""
import importlib.metadata as metadata
import json
import urllib.request

# Pillow GHSA-rr9w-vmjp-9cg9 has no fixed release as of candidate preparation.
# TG Hub never runs ImageMath/evaluates image arithmetic. Avatar processing
# accepts only PNG/JPEG/WebP, verifies dimensions before decoding, and converts
# to a static PNG. Reassess this exact exception before every new release.
REVIEWED = {("pillow", "13.0.0", "GHSA-rr9w-vmjp-9cg9")}
queries = [
    {"package": {"name": d.metadata["Name"], "ecosystem": "PyPI"}, "version": d.version}
    for d in metadata.distributions() if d.metadata.get("Name")
]
request = urllib.request.Request(
    "https://api.osv.dev/v1/querybatch",
    data=json.dumps({"queries": queries}).encode(),
    headers={"Content-Type": "application/json"},
)
with urllib.request.urlopen(request, timeout=45) as response:
    results = json.load(response)["results"]
if len(results) != len(queries):
    raise SystemExit("Incomplete advisory response")
issues = []
for query, result in zip(queries, results):
    name, version = query["package"]["name"], query["version"]
    for advisory in result.get("vulns", []):
        entry = (name.lower(), version, advisory["id"])
        if entry in REVIEWED:
            print("Reviewed non-applicable advisory:", *entry)
        else:
            issues.append(entry)
for issue in issues:
    print("Unreviewed advisory:", *issue)
if issues:
    raise SystemExit("Review unresolved advisories before publishing")
print("Python package advisory check complete:", len(queries), "packages")
