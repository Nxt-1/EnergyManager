"""Only the 201 frozen review files enter the test container."""
from pathlib import Path
import hashlib, json, sys, tomllib

out = Path(sys.argv[1])
files = json.loads(Path(__file__).with_name('result.json').read_bytes())
assert len(files) == 201
for name, expected in files.items():
    origin = Path(name)
    assert not origin.is_absolute() and '..' not in origin.parts and not origin.is_symlink()
    raw = origin.read_bytes().replace(b'\r\n', b'\n')
    assert hashlib.sha256(raw).hexdigest() == expected, name
    dest = out / 'source' / origin
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
config = tomllib.loads((out/'source/energymanager/pyproject.toml').read_text())
project = config['project']
needs = config['build-system']['requires'] + project['dependencies'] + project['optional-dependencies']['dev'] + ['wheel']
(out/'needs.txt').write_text('\n'.join(needs)+'\n')
