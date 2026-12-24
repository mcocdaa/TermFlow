#!/usr/bin/env python3
"""Mechanical CI guard for the Four-Layer Repo Documentation Architecture."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_AGENTS_BYTES = 6144
LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")
SKIP_PREFIXES = ("http://", "https://", "mailto:", "file://", "#")
CORE_DESIGN_DOCS = (
    "docs/architecture.md",
    "docs/protocol.md",
    "docs/agent-broker.md",
    "docs/security.md",
)


def _iter_markdown_links(md: Path) -> list[str]:
    links: list[str] = []
    in_fence = False
    for line in md.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        links.extend(LINK_RE.findall(line))
    return links


def _resolve_links(md: Path, errors: list[str]) -> list[Path]:
    resolved: list[Path] = []
    for raw in _iter_markdown_links(md):
        href = raw.strip().split()[0].split("#", 1)[0]
        if not href or href.startswith(SKIP_PREFIXES):
            continue
        target = (md.parent / href).resolve()
        if not target.exists():
            errors.append(f"broken relative link in {md.relative_to(ROOT).as_posix()}: {raw}")
        resolved.append(target)
    return resolved


def check_docs_architecture(root: Path = ROOT) -> list[str]:
    """Return a list of documentation architecture violations (empty when valid)."""
    errors: list[str] = []
    agents = root / "AGENTS.md"
    ledger = root / "docs" / "README.md"

    if not ledger.is_file():
        return ["missing Layer 2 ledger: docs/README.md"]

    if not agents.is_file():
        errors.append("missing Layer 1 guide: AGENTS.md")
    else:
        agents_bytes = agents.stat().st_size
        if agents_bytes > MAX_AGENTS_BYTES:
            errors.append(f"AGENTS.md exceeds {MAX_AGENTS_BYTES} bytes ({agents_bytes} bytes)")
        agents_text = agents.read_text(encoding="utf-8")
        if "git rev-parse --show-superproject-working-tree" not in agents_text:
            errors.append("AGENTS.md missing upward superproject check")
        agents_links = _resolve_links(agents, errors)
        docs_root = (root / "docs").resolve()
        docs_links = [
            target for target in agents_links if target == docs_root or docs_root in target.parents
        ]
        if ledger.resolve() not in docs_links:
            errors.append("AGENTS.md does not link to docs/README.md")
        elif docs_links[0] != ledger.resolve():
            errors.append("docs/README.md must be the first docs/ link in AGENTS.md")

    ledger_text = ledger.read_text(encoding="utf-8")
    if "Authority: user-approved" not in ledger_text:
        errors.append("docs/README.md missing User-Approved Anchors section")
    if "Active Docs Routing Table" not in ledger_text:
        errors.append("docs/README.md missing Active Docs Routing Table section")
    indexed = set(_resolve_links(ledger, errors))

    tracked = sorted(
        rel
        for rel in subprocess.check_output(
            ["git", "ls-files", "--", "docs"],
            cwd=root,
            text=True,
        ).splitlines()
        if rel.endswith(".md") and rel != "docs/README.md"
    )
    for rel in tracked:
        doc = (root / rel).resolve()
        if not doc.is_file():
            continue
        if doc not in indexed:
            errors.append(f"orphan doc not linked in docs/README.md: {rel}")
        lines = doc.read_text(encoding="utf-8").splitlines()
        head = "\n".join(lines[:10])
        if "Status:" not in head or "Authority:" not in head:
            errors.append(f"missing Status:/Authority: metadata in first 10 lines: {rel}")
        _resolve_links(doc, errors)

    for rel in CORE_DESIGN_DOCS:
        doc = root / rel
        if not doc.is_file():
            errors.append(f"missing core design doc: {rel}")
            continue
        text = doc.read_text(encoding="utf-8")
        if (
            "## Part I: User Design" not in text
            or "## Part II: AI-Derived Implementation" not in text
        ):
            errors.append(f"core design doc missing Part I / Part II separation: {rel}")

    return errors


def main() -> int:
    errors = check_docs_architecture(ROOT)
    if errors:
        sys.stderr.write("FAIL:\n" + "\n".join(f"- {err}" for err in errors) + "\n")
        return 1
    tracked_count = len(
        [
            rel
            for rel in subprocess.check_output(
                ["git", "ls-files", "--", "docs"],
                cwd=ROOT,
                text=True,
            ).splitlines()
            if rel.endswith(".md") and rel != "docs/README.md"
        ]
    )
    print(f"OK: AGENTS.md, docs/README.md, and {tracked_count} tracked Layer 3 docs verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
