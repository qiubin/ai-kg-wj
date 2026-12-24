"""Read-only SQLite rollout inventory. Outputs counts only, no source text."""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.clinical_support import support_status, therapeutic
from app.services.publish_service import PublishService


def audit(path):
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        rows = [r for r in conn.execute(
            "SELECT id, reviewed_by, evidence_json, relation_type FROM kg_relationships WHERE status='active'"
        ) if therapeutic(r["relation_type"])]
        blocked = [r for r in rows if support_status(r["evidence_json"], r["relation_type"]) != "SUPPORTED"]
        legacy = []
        for r in blocked:
            try:
                evidence = json.loads(r["evidence_json"] or "{}")
            except ValueError:
                evidence = None
            if not isinstance(evidence, dict) or "support_status" not in evidence:
                legacy.append(r["id"])
        published = set()
        for i in range(0, len(legacy), 500):
            published.update(PublishService.published_entity_ids(conn, "kg_relationship", legacy[i:i+500]))
        human = {r["id"] for r in blocked if r["reviewed_by"] == "human"}.intersection(legacy)
        has_log = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='business_sync_log'").fetchone()
        mapped = {r[0] for r in conn.execute(
            "SELECT local_id FROM business_sync_log WHERE entity_type='kg_relationship'"
        )} if has_log else set()
        return dict(active_therapy=len(rows), evidence_blocked=len(blocked), legacy=len(legacy),
                    legacy_human=len(human), legacy_published=len(published), legacy_locked=len(human | published),
                    legacy_with_sync_mapping=len(mapped.intersection(legacy)) if has_log else None)
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", type=Path, required=True)
    print(json.dumps(audit(parser.parse_args().database), indent=2))
