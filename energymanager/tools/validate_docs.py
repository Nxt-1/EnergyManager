"""Validate active EnergyManager Markdown documentation using the standard library."""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re
from urllib.parse import unquote, urlsplit


DOCS = Path("energymanager/docs")
ENTRY_POINTS = (
    "AGENTS.md", "README.md", "energymanager/README.md", "energymanager/DOCS.md",
    "energymanager/CHANGELOG.md", "energymanager-dashboard/README.md",
)
RETIRED = {
    DOCS / "SETTINGS.md",
    DOCS / "SPECIFICATION.md",
    DOCS / "FORECASTING.md",
    DOCS / "architecture/Architecture_Decisions.md",
    DOCS / "architecture/Implementation_Handoff.md",
}
PROPOSAL_STATUSES = {"Accepted", "Proposed", "Deferred"}
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
INLINE_CODE = re.compile(r"(?<![\\`])(`+)(?!`).*?(?<!`)\1(?!`)")
DESTINATION = r"<[^>\n]*>|[^\s()<>]+(?:\([^\n()]*\)[^\s()<>]*)*"
INLINE_LINK = re.compile(
    r"(?<!\\)\[(?P<label>(?:[^\[\]\n]|\[[^\[\]\n]*\])*)\]\(\s*(?P<target>"
    + DESTINATION
    + r""")(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'|\([^)\n]*\)))?\s*\)"""
)
DEFINITION = re.compile(r"^ {0,3}\[(?!\^)([^\]\n]+)\]:[ \t]*(?P<target>" + DESTINATION + r")")
REFERENCE = re.compile(r"(?<!\\)\[([^\[\]\n]+)\]\[([^\[\]\n]*)\]")
ATX = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+?)[ \t]*(?:[ \t]+#+[ \t]*)?$")
SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
HTML_ANCHOR = re.compile(r"""\b(?:id|name)=["']([^"']+)["']""", re.IGNORECASE)
REQUIREMENT = re.compile(r"Requirement:[ \t]+((?:[A-Z][A-Z0-9]*-)+[A-Z0-9]+)[ \t]*$")
WORDS = re.compile(r"\b[\w]+(?:['’-][\w]+)*\b")


@dataclass(frozen=True)
class Finding:
    level: str
    path: Path
    line: int
    message: str


@dataclass(frozen=True)
class Limits:
    overview: int = 2000
    specification: int = 3000
    model: int = 6000
    other: int = 4000

    def for_path(self, path: Path) -> int:
        if path == DOCS / "ARCHITECTURE.md":
            return self.overview
        if path == DOCS / "specifications/OPTIMIZATION_MODEL.md":
            return self.model
        if path.parent == DOCS / "specifications":
            return self.specification
        return self.other


def visible_lines(text: str) -> Iterator[tuple[int, str]]:
    fence = ""
    in_comment = False
    for number, line in enumerate(text.splitlines(), 1):
        if fence:
            match = FENCE.match(line)
            if match:
                marker, tail = match.groups()
                if marker[0] == fence[0] and len(marker) >= len(fence) and not tail.strip():
                    fence = ""
            continue
        if in_comment:
            _, end, line = line.partition("-->")
            if not end:
                continue
            in_comment = False
        while "<!--" in line:
            before, _, comment = line.partition("<!--")
            _, end, after = comment.partition("-->")
            line = before + after
            in_comment = not end
            if in_comment:
                break
        match = FENCE.match(line)
        if match:
            fence = match[1]
            continue
        if not line.startswith(("    ", "\t")):
            yield number, line


def headings(text: str) -> set[str]:
    anchors: set[str] = set()
    generated: set[str] = set()
    previous = ""
    previous_number = 0
    for number, line in visible_lines(text):
        if line.lstrip().startswith("<"):
            anchors.update(HTML_ANCHOR.findall(line))
        heading = ATX.match(line)
        title = heading[1] if heading else ""
        if SETEXT.fullmatch(line) and previous_number == number - 1:
            if previous and not previous.lstrip().startswith(("#", "-", "|", "[", "<")):
                title = previous.strip()
        if title:
            title = INLINE_LINK.sub(lambda match: match["label"], title)
            title = re.sub(r"<[^>]+>", "", title).lower()
            slug = re.sub(r"[^\w\s-]", "", title).strip().replace(" ", "-")
            if slug:
                unique = slug
                index = 1
                while unique in generated:
                    unique = f"{slug}-{index}"
                    index += 1
                generated.add(unique)
        previous, previous_number = line, number
    return anchors | generated


def documents(root: Path) -> list[Path]:
    paths = {Path(name) for name in ENTRY_POINTS if (root / name).is_file()}
    paths.update(path.relative_to(root) for path in (root / DOCS).rglob("*.md"))
    return sorted(paths)


def reference_key(label: str) -> str:
    return " ".join(label.casefold().split())


def targets(lines: list[tuple[int, str]], path: Path) -> Iterator[tuple[int, str] | Finding]:
    definitions = {reference_key(match[1]) for _, line in lines if (match := DEFINITION.match(line))}
    for number, line in lines:
        line = INLINE_CODE.sub("", line)
        if definition := DEFINITION.match(line):
            yield number, definition["target"]
        for match in INLINE_LINK.finditer(line):
            yield number, match["target"]
        for match in REFERENCE.finditer(INLINE_LINK.sub("", line)):
            label = reference_key(match[2] or match[1])
            if label not in definitions:
                yield Finding("error", path, number, f"undefined link reference: {label}")


def link_error(root: Path, path: Path, target: str, cache: dict[Path, set[str]]) -> str | None:
    target = target.removeprefix("<").removesuffix(">")
    try:
        uri = urlsplit(target)
    except ValueError:
        return f"invalid link target: {target}"
    if uri.scheme or uri.netloc:
        return None
    if not uri.path:
        local = root / path
    else:
        name = PurePosixPath(unquote(uri.path))
        local = root.joinpath(*name.parts[1:]) if name.is_absolute() else (root / path).parent / name
    local = local.resolve()
    if not local.is_relative_to(root):
        return f"link escapes the repository: {target}"
    if local.relative_to(root) in RETIRED:
        return f"link to retired specification: {target}"
    if not local.exists():
        return f"missing linked path: {target}"
    if uri.fragment and local.suffix.lower() in {".md", ".markdown"} and local.is_file():
        if local not in cache:
            cache[local] = headings(local.read_text(encoding="utf-8-sig"))
        if unquote(uri.fragment) not in cache[local]:
            return f"missing heading or anchor: {target}"
    return None


def validate(root: Path, limits: Limits = Limits()) -> list[Finding]:
    root = root.resolve()
    results: list[Finding] = []
    identifiers: dict[str, tuple[Path, int]] = {}
    cache: dict[Path, set[str]] = {}
    for path in documents(root):
        text = (root / path).read_text(encoding="utf-8-sig")
        lines = list(visible_lines(text))
        for item in targets(lines, path):
            if isinstance(item, Finding):
                results.append(item)
            else:
                number, target = item
                if error := link_error(root, path, target, cache):
                    results.append(Finding("error", path, number, error))
        statuses = []
        for number, line in lines:
            if line.startswith("Status:"):
                statuses.append((number, line.removeprefix("Status:").strip()))
            if not line.startswith("Requirement:"):
                continue
            declaration = REQUIREMENT.fullmatch(line)
            if declaration is None:
                results.append(Finding("error", path, number, "invalid requirement declaration"))
                continue
            identifier = declaration[1]
            if identifier in identifiers:
                original, original_line = identifiers[identifier]
                results.append(Finding("error", path, number,
                                       f"duplicate declaration {identifier}, first in {original}:{original_line}"))
            else:
                identifiers[identifier] = path, number
        if path.is_relative_to(DOCS / "proposals"):
            if len(statuses) != 1:
                results.append(Finding("error", path, 1, "proposal must have exactly one Status line"))
            elif statuses[0][1] not in PROPOSAL_STATUSES:
                number, value = statuses[0]
                results.append(Finding("error", path, number, f"invalid proposal status: {value}"))
        limit = limits.for_path(path)
        words = len(WORDS.findall(text))
        if limit and words > limit and path != Path("energymanager/CHANGELOG.md"):
            results.append(Finding("warning", path, 1, f"{words:,} words exceeds the {limit:,}-word guideline"))
    return results


def word_limit(value: str) -> int:
    limit = int(value)
    if limit < 0:
        raise argparse.ArgumentTypeError("word limits must be nonnegative")
    return limit


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name, limit in (
        ("overview", Limits().overview), ("spec", Limits().specification),
        ("model", Limits().model), ("doc", Limits().other),
    ):
        parser.add_argument(f"--max-{name}-words", type=word_limit, default=limit, help=f"default {limit}, 0 disables")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    if not (args.root / DOCS / "ARCHITECTURE.md").is_file():
        parser.error("the repository root must contain energymanager/docs/ARCHITECTURE.md")
    findings = validate(args.root, Limits(args.max_overview_words, args.max_spec_words,
                                         args.max_model_words, args.max_doc_words))
    for result in findings:
        print(f"{result.path.as_posix()}:{result.line}: {result.level}: {result.message}")
    errors = sum(result.level == "error" for result in findings)
    print(f"Documentation: {errors} error(s), {len(findings) - errors} warning(s)")
    return int(errors > 0)


if __name__ == "__main__":
    raise SystemExit(main())
