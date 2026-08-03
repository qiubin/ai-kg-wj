"""Validate that AGENTS.md and docs-ai/ are in sync with the project.

This is a lightweight self-check with no external dependencies beyond stdlib.
"""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
REQUIRED_DOCS = [
    "AGENTS.md",
    "docs-ai/project-overview.md",
    "docs-ai/sensitive-areas.yml",
    "docs-ai/context-map.yml",
]


def fail(message: str) -> None:
    print(f"FAIL: {message}")


def validate_file_exists(path: Path) -> bool:
    if not path.exists():
        fail(f"{path.relative_to(ROOT)} does not exist")
        return False
    if not path.stat().st_size:
        fail(f"{path.relative_to(ROOT)} is empty")
        return False
    return True


def validate_agents_content(content: str) -> bool:
    ok = True
    if "TODO" in content:
        fail("AGENTS.md still contains TODO placeholders")
        ok = False
    if "[ ] available" in content or "[ ] not available" in content:
        fail("AGENTS.md has unchecked tool availability boxes")
        ok = False
    return ok


def validate_doc_references(content: str) -> bool:
    ok = True
    for line in content.splitlines():
        if not line.strip().startswith("- **`"):
            continue
        if "docs-ai/" not in line:
            continue
        # Extract doc path like docs-ai/project-overview.md
        start = line.find("docs-ai/")
        end = line.find("`", start)
        if end == -1:
            end = len(line)
        doc_path = line[start:end]
        full_path = ROOT / doc_path
        if not full_path.exists():
            fail(f"AGENTS.md references missing file: {doc_path}")
            ok = False
    return ok


def main() -> int:
    ok = True

    for rel_path in REQUIRED_DOCS:
        path = ROOT / rel_path
        if not validate_file_exists(path):
            ok = False
            continue
        if rel_path == "AGENTS.md":
            content = path.read_text(encoding="utf-8")
            if not validate_agents_content(content):
                ok = False
            if not validate_doc_references(content):
                ok = False

    if ok:
        print("AI docs validation passed.")
        return 0
    print("AI docs validation failed.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
