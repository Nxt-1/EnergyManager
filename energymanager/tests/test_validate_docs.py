"""Focused checks for the Markdown conventions supported by the documentation gate."""

from pathlib import Path
import subprocess
import sys

from tools import validate_docs as validator


def write(root: Path, name: str, content: str) -> Path:
    path = root / validator.DOCS / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_links_and_anchors(tmp_path: Path) -> None:
    write(tmp_path, "Topic name (test).md",
          "# Topic\n\nRésumé & clocks\n--------------\n\n## Repeat\n\n## Repeat\n\n<a id='stable'></a>\n")
    write(tmp_path, "ARCHITECTURE.md", """
[Setext](<Topic name (test).md#r%C3%A9sum%C3%A9--clocks>)
[Duplicate heading](Topic%20name%20(test).md#repeat-1)
[Link by reference][target]
[target]: <Topic name (test).md#stable>
[Bad fragment](<Topic name (test).md#typo>)
[Absent](missing.md)
[Undefined][unknown]
""")
    findings = validator.validate(tmp_path)
    assert [(result.level, result.message.split(":")[0]) for result in findings] == [
        ("error", "missing heading or anchor"),
        ("error", "missing linked path"),
        ("error", "undefined link reference"),
    ]


def test_retired_link_is_reported_even_if_file_remains(tmp_path: Path) -> None:
    write(tmp_path, "SETTINGS.md", "# Old\n")
    write(tmp_path, "ARCHITECTURE.md", """
[Retired](SETTINGS.md)
[Historical](https://github.com/org/project/blob/51fe8c6/energymanager/docs/SETTINGS.md)
ARCH-030 describes the work. `SETTINGS.md` is an old name.
[Outside](../../../outside.md)
""")
    assert [result.message.split(":")[0] for result in validator.validate(tmp_path)] == [
        "link to retired specification", "link escapes the repository",
    ]


def test_code_and_comments_do_not_declare_or_link(tmp_path: Path) -> None:
    write(tmp_path, "ARCHITECTURE.md", """
# Scope

Requirement: ARCH-030

Mention ARCH-030, [ARCH-030], and `[snippet](missing.md)`.
<!-- [Hidden](missing.md)
Requirement: ARCH-030
-->
    [Indented](missing.md)

~~~~md
[Example](missing.md)
Requirement: ARCH-030
~~~
[Still fenced](missing.md)
<!-- an example of an unclosed multiline comment
~~~~
[Valid](#scope)
""")
    assert validator.validate(tmp_path) == []


def test_duplicate_ids_and_proposal_statuses(tmp_path: Path) -> None:
    write(tmp_path, "ARCHITECTURE.md", "# Routing\n\nRequirement: ARCH-001\n")
    write(tmp_path, "proposals/GOOD.md", "# Good\n\nStatus: Accepted\n")
    write(tmp_path, "proposals/DUPLICATE.md", "# Duplicate\n\nStatus: Proposed\nRequirement: ARCH-001\n")
    write(tmp_path, "proposals/MISSING.md", "# Missing\n\n```\nStatus: Accepted\n```\n")
    write(tmp_path, "proposals/BAD.md", "# Invalid\n\nStatus: Unknown\n")
    assert [result.message.split(":")[0].split(",")[0] for result in validator.validate(tmp_path)] == [
        "invalid proposal status", "duplicate declaration ARCH-001", "proposal must have exactly one Status line",
    ]


def test_size_is_configurable_and_never_fails_cli(tmp_path: Path) -> None:
    path = write(tmp_path, "ARCHITECTURE.md", "# Routing\n\nTwo more words here.\n")
    command = [sys.executable, str(validator.__file__), "--root", str(tmp_path), "--max-overview-words", "1"]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 0
    assert "1 warning" in result.stdout
    with path.open("a", encoding="utf-8") as handle:
        handle.write("\n[Missing](absent.md)\n")
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 1
    assert "1 error" in result.stdout
