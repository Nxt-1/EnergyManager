#!/usr/bin/env bash
# Linux CI, disposable Docker daemon. Also verify an already pulled digest without rebuilding.
set -euo pipefail
cd "$(dirname "$0")/.."
version=$(sed -n 's/^version: "\([^"]*\)"$/\1/p' config.yaml)
test -n "$version"
test "$(sed -n 's/^ARG BUILD_VERSION=//p' Dockerfile)" = "$version"
if [[ $# == 0 ]]; then
  image=energymanager:ci
  docker build --platform linux/amd64 --build-arg BUILD_VERSION="$version" \
    --build-arg BUILD_ARCH=amd64 --tag "$image" .
else
  image=$1
fi
docker image inspect "$image" --format '{{.Id}} {{.Os}}/{{.Architecture}} {{json .Config.Labels}}'
test "$(docker image inspect "$image" --format '{{.Os}}/{{.Architecture}}')" = linux/amd64
test "$(docker image inspect "$image" --format '{{index .Config.Labels "io.hass.version"}}')" = "$version"
test "$(docker image inspect "$image" --format '{{index .Config.Labels "io.hass.arch"}}')" = amd64

# Keep all runtime probes offline. No source tree or development environment on the import path.
docker run --rm --network none -i --workdir /tmp "$image" python -I - "$version" <<'PY'
from importlib import metadata, resources
import subprocess, sys, sysconfig
from pathlib import Path
import energymanager
import energymanager.v6.planning
root = resources.files("energymanager")
assert Path(energymanager.__file__).is_relative_to(sysconfig.get_path("purelib"))
assert metadata.version("energymanager") == energymanager.__version__ == sys.argv[1]
assert subprocess.check_output(["energymanager", "--version"], text=True).strip() == "EnergyManager " + sys.argv[1]
assert root.joinpath("migrations/postgresql_v1.sql").is_file()
assert root.joinpath("migrations/market_v1.sql").is_file()
assert root.joinpath("defaults/configuration.example.json").is_file()
assert root.joinpath("assets/view.html").is_file()
assert not any(root.joinpath(name + ".py").is_file() for name in ("optimization", "milp", "ev_path"))
print(energymanager.__file__, energymanager.__version__)
PY

# Use the actual image CMD, add-on options, ingress listener and default persistent paths.
scratch=$(mktemp -d)
container=
cleanup() {
  if [[ -n "$container" ]]; then docker rm -f "$container" >/dev/null; fi
  rm -f "$scratch/options.json"
  rmdir "$scratch"
}
trap cleanup EXIT
printf '%s\n' '{"mode":"demo","configuration_file":"/config/energymanager.json"}' > "$scratch/options.json"
container=$(docker run --detach --network none --mount \
  "type=bind,src=$scratch/options.json,dst=/data/options.json,readonly" "$image")
docker exec -i "$container" python -I - "$version" <<'PY' || { docker logs "$container"; exit 1; }
import json, sys, time, urllib.request, urllib.error
from pathlib import Path
deadline = time.monotonic() + 60
while True:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8099/api/state", timeout=5) as response:
            state = json.load(response)
        break
    except urllib.error.URLError as error:
        if isinstance(error, urllib.error.HTTPError) or time.monotonic() >= deadline:
            raise
        time.sleep(0.25)
assert state["version"] == sys.argv[1] and state["demo"] and not state["control_enabled"]
assert Path("/data/energymanager-v4.sqlite3").stat().st_size
assert json.loads(Path("/config/energymanager.json").read_text())["policy"]
with urllib.request.urlopen("http://127.0.0.1:8099/", timeout=5) as response:
    title = "EnergyManager " + sys.argv[1].split(".")[0]
    assert ("<title>" + title + "</title>").encode() in response.read()
print("Add-on startup, demo, disabled control, storage and dashboard passed")
PY
docker stop --time 30 "$container"
docker logs "$container"
test "$(docker inspect --format '{{.State.ExitCode}}' "$container")" = 0

# Only mount the test harness and synthetic input. Both fixtures import the installed app.
for fixture in configured routed; do
  args=()
  if [[ "$fixture" == routed ]]; then args+=(--routing-fixture); fi
  docker run --rm --network none --workdir /fixtures/energymanager \
    -e ENERGYMANAGER_DEV_HOME=/tmp/offline \
    -v "$PWD/tools:/fixtures/energymanager/tools:ro" \
    -v "$PWD/configuration.example.json:/fixtures/energymanager/configuration.example.json:ro" \
    "$image" python tools/offline_e2e.py "${args[@]}"
done
