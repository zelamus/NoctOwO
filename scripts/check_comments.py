"""Find comments that are not license headers or tool directives."""

from __future__ import annotations

import io
import re
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SKIP_DIRS = {
    ".git",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "imgs",
    "node_modules",
}

SKIP_FILES = {"deploy.py"}

LICENSE_MARKERS = (
    "gnu general public license",
    "copyright (c)",
    "copyright 20",
    "spdx-license-identifier",
)

DIRECTIVE = re.compile(
    r"^#\s*(?:"
    r"-\*-"
    r"|noqa\b"
    r"|type:\s*(?:ignore|check)\b"
    r"|pyright:"
    r"|pylint:"
    r"|ruff:"
    r"|fmt:"
    r"|isort:"
    r"|pragma:"
    r"|region\b"
    r"|endregion\b"
    r")"
)


def iter_files(root: Path = ROOT):
    """Yield every Python file the policy covers."""
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if rel.as_posix() in SKIP_FILES:
            continue
        yield path


def tokenize_file(path: Path):
    """Return the encoding, text, and tokens of one file."""
    data = path.read_bytes()
    encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
    text = data.decode(encoding)
    tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    return encoding, text, tokens


def license_comment_keys(tokens) -> set[tuple[int, int]]:
    """Return the positions of a top-of-file license block."""
    header = []
    for token in tokens:
        if token.type in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE):
            if token.type == tokenize.COMMENT:
                header.append(token)
            continue
        break
    text = " ".join(token.string.lower() for token in header)
    if any(marker in text for marker in LICENSE_MARKERS):
        return {(token.start[0], token.start[1]) for token in header}
    return set()


def is_allowed(token, licensed: set[tuple[int, int]]) -> bool:
    """Return True when the policy lets the comment stay."""
    if (token.start[0], token.start[1]) in licensed:
        return True
    if token.string.startswith("#!"):
        return True
    return bool(DIRECTIVE.match(token.string))


def find_violations(root: Path = ROOT):
    """Return (path, token) pairs for every comment the policy forbids."""
    violations = []
    for path in iter_files(root):
        _, _, tokens = tokenize_file(path)
        licensed = license_comment_keys(tokens)
        for token in tokens:
            if token.type != tokenize.COMMENT:
                continue
            if is_allowed(token, licensed):
                continue
            violations.append((path, token))
    return violations


def strip_file(path: Path) -> bool:
    """Remove every forbidden comment from one file. Return True on change."""
    encoding, text, tokens = tokenize_file(path)
    licensed = license_comment_keys(tokens)
    lines = text.splitlines(keepends=True)
    drop: set[int] = set()
    cut: dict[int, int] = {}
    for token in tokens:
        if token.type != tokenize.COMMENT:
            continue
        if is_allowed(token, licensed):
            continue
        row, column = token.start
        line = lines[row - 1]
        if line[:column].strip() == "":
            drop.add(row)
        else:
            cut[row] = column
    if not drop and not cut:
        return False
    out = []
    for number, raw in enumerate(lines, start=1):
        if number in drop:
            continue
        line = raw
        if number in cut:
            ending = raw[len(raw.rstrip("\r\n")):]
            line = raw[: cut[number]].rstrip() + ending
        out.append(line)
    path.write_bytes("".join(out).encode(encoding))
    return True


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if "--fix" in argv:
        changed = 0
        for path in iter_files():
            if strip_file(path):
                changed += 1
        print(f"stripped comments from {changed} file(s)")
        return 0
    violations = find_violations()
    for path, token in violations:
        rel = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
        print(f"{rel.as_posix()}:{token.start[0]}:{token.start[1]}: {token.string}")
    print(f"{len(violations)} comment(s) found")
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
