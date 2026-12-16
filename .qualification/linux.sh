#!/bin/bash
# Isolated fixture only. Linux amd64, Python 3.13, cgroup v2.
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INDEX=1 PIP_FIND_LINKS=/wheels
unset PYTHONPATH
test "$(uname -m)" = x86_64
python -c 'import sys; assert sys.version_info[:2]==(3,13)'
test "$(cat /sys/fs/cgroup/memory.max)" = 8589934592
awk '{exit !($1==2*$2)}' /sys/fs/cgroup/cpu.max
test "$(cat /sys/fs/cgroup/memory.swap.max)" = 0
for f in cpu.max memory.max memory.swap.max memory.events cpu.stat; do echo "$f"; cat "/sys/fs/cgroup/$f"; done
uname -a
python --version
node -v
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
export HOME=/tmp/user TMPDIR=/tmp ENERGYMANAGER_DEV_HOME=/tmp/isolated
mkdir -p "$HOME" "$ENERGYMANAGER_DEV_HOME"
cp -R /source /tmp/review
chmod -R u+w /tmp/review
cd /tmp/review/energymanager
python -m venv /tmp/check
source /tmp/check/bin/activate
python -m pip install --only-binary=:all: setuptools==82.0.1 build==1.4.0 wheel
python -m build --wheel --no-isolation --outdir /tmp/dist
cd /tmp
whl=(/tmp/dist/*.whl)
sha256sum "${whl[0]}" | tee /results/built.sha256
python -m zipfile -t "${whl[0]}"
python -m pip install --only-binary=:all: "${whl[0]}[dev]"
python -m pip check
python -m pip freeze | tee /results/installed.txt
python -I - <<'PY'
import importlib, importlib.metadata as m,sys,sysconfig,platform
from pathlib import Path
assert sys.prefix=='/tmp/check'
pkg=m.distribution('energymanager')
root=Path(sysconfig.get_paths()['purelib'])
names=set()
for path in pkg.files:
    if path.parts[0]!='energymanager' or path.suffix!='.py':continue
    mod='.'.join(path.with_suffix('').parts).removesuffix('.__init__')
    names.add(mod)
    assert (root/path).read_bytes() == (Path('/source/energymanager/src')/path).read_bytes(), path
    assert Path(importlib.import_module(mod).__file__).is_relative_to(root)
assert 'energymanager.v6.handover' in names
assert not {n.rsplit('.',1)[-1] for n in names}&{'milp','optimization','warm_start','deadline_guard','incumbent','charging_continuity','solar_capture'}
assert (root/'energymanager/assets/view.html').exists()
assert list((root/'energymanager/migrations').glob('*.sql'))
assert next(x for x in pkg.entry_points if x.name=='energymanager').load()
print(platform.platform(),len(names),'installed imports verified')
PY
energymanager --help
# The load harness imports the wheel outside the checkout.
for bg in 0 1024; do
    BACKGROUND_MIB=$bg python -I /checks/loadcheck.py | tee "/results/load-$bg.log"
done
cd /tmp/review/energymanager
python -m pytest -q -p no:cacheprovider --junitxml=/results/tests.xml tests
PYTHONPATH=src python -m pytest -q -p no:cacheprovider --junitxml=/results/integrity.xml /checks/test_integrity.py /checks/test_boundary.py
# Documentation validation uses the isolated full local checkout.
node --test tools/frontend.test.mjs
python tools/offline_e2e.py --artifacts-dir /tmp/plain 2>&1 | tee /results/plain.log
python tools/offline_e2e.py --routing-fixture --artifacts-dir /tmp/routed 2>&1 | tee /results/routed.log
if grep -E 'EOFError:|Traceback \(most recent call last\)|Task exception was never retrieved' /results/{plain,routed}.log; then
    exit 1
fi
cat /sys/fs/cgroup/{memory.peak,memory.events,cpu.stat}
