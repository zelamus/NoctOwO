"""Enforce the no-comment policy across the codebase."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import check_comments

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_codebase_has_no_comments() -> None:
    violations = check_comments.find_violations()
    details = "\n".join(
        f"{path.relative_to(REPO_ROOT)}:{token.start[0]}:{token.start[1]}: {token.string}"
        for path, token in violations
    )
    assert not violations, details
