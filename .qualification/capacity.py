"""Check effective cgroup v2 host quotas. Container limits are verified separately."""
from pathlib import Path


def check(root: Path, membership: str) -> None:
    group = next(row[3:] for row in membership.splitlines() if row.startswith("0::"))
    if not group.startswith("/") or ".." in Path(group).parts:
        raise ValueError("Invalid cgroup path")
    here = root / group.lstrip("/")
    if not here.is_dir() or not (root / "cgroup.controllers").is_file():
        raise RuntimeError("Cannot establish host cgroup v2 hierarchy")
    while True:
        for name in ("cpu.max", "memory.max"):
            path = here / name
            if not path.exists():
                # The root cgroup has no quota files. A nested group may
                # also lack a delegated controller. Check its ancestors.
                print(path, "no local controller limit")
                continue
            values = path.read_text().split()
            print(path, *values)
            if values[0] == "max":
                continue
            limit = int(values[0])
            if name == "cpu.max":
                if int(values[1]) <= 0 or limit < 2 * int(values[1]):
                    raise RuntimeError("Insufficient CPU quota")
            elif limit - int((here / "memory.current").read_text()) < 8 * 1024**3:
                raise RuntimeError("Insufficient remaining memory")
        if here == root:
            break
        here = here.parent


if __name__ == "__main__":
    check(Path("/sys/fs/cgroup"), Path("/proc/self/cgroup").read_text())
