"""Replay projected graph claims and stored draft decisions. No model calls or writes to the source DB."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import differential_rule_drafter as diff
from app.db.database import register_evidence_checks
from app.services.basis_standard_service import invalid_standard_ids
from app.services.dict_matcher import DictMatcher
from app.services.knowledge_center import graph_semantic_extract as graph
from app.services.recommendation_evidence import live_context_flags
from app.services.rule_evidence import execution_flags, live_link_flags, rule_evidence_flag
from app.services.rule_generation_service import RuleGenerationService


KINDS = {"HAS_SYMPTOM": "symptoms", "RECOMMEND_CHECK": "exams", "RECOMMEND_LAB_CHECK": "labs"}


class Snapshot:
    # Dictionary initialization seeds binding tables. Only allow it on the backup.
    def __init__(self, conn):
        self.path = f":memory:{id(conn)}"
        self.conn = conn

    def connect(self):
        return self.conn


def claims(edges):
    for edge in edges:
        if edge["type"] in KINDS:
            for claim in [edge, *edge.get("other_claims", [])]:
                yield (edge["type"], edge["end"], claim.get("evidence") or claim.get("quote") or "",
                       claim.get("properties") or {})


def replay_graph(conn, matcher, row, details):
    doc = row["cache_key"].split(":")[1]
    raw = json.loads(row["result_json"])
    chunks = [dict(r) for r in conn.execute(
        "SELECT content, chunk_index FROM extraction_chunks WHERE doc_id=? ORDER BY chunk_index", (doc,)
    )]
    bundle = graph.ClinicalBundle(0, "diagnosis", "", text="\n".join(c["content"] for c in chunks))
    data = defaultdict(list)
    original = list(claims(raw["relationships"]))
    for kind, name, quote, props in original:
        data[KINDS[kind]].append(dict(
            name=name, evidence_text=quote, indication=props.get("condition"),
            applicable_population=props.get("condition"), recommendation_class=props.get("recommendation_class"),
            evidence_level=props.get("evidence_level"),
        ))
    root = next((r["start"] for r in raw["relationships"] if r["type"] in KINDS), "")
    result = graph.project_clinical_facts_to_graph(
        [(bundle, data)], doc_title="", focus_disease_name=root, chunks=chunks,
        relation_templates=[], node_classes=[], dict_matcher=matcher,
    )
    out = list(claims(result["relationships"]))
    checks = [n for n in result["nodes"] if n["label"] in ("Check", "LabCheck")]
    summary = dict(doc=doc, created_at=row["created_at"],
                   input_sha256=hashlib.sha256(row["result_json"].encode()).hexdigest(),
                   input_claims=len(original), output_claims=len(out),
                   relations=len(result["relationships"]), tests=len(checks),
                   coded_tests=sum(bool(n.get("dict_term_code")) for n in checks))
    if details:
        summary["items"] = sorted((kind, name, hashlib.sha256(quote.encode()).hexdigest()[:12])
                                  for kind, name, quote, _ in out)
        summary["codes"] = sorted((n["name"], n.get("dict_term_code")) for n in checks if n.get("dict_term_code"))
    return summary


def replay_rules(conn, db):
    service = RuleGenerationService(db)
    standards = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM basis_standards")}
    results = []
    for row in conn.execute("SELECT * FROM generated_rules ORDER BY id"):
        condition = json.loads(row["condition_json"])
        leaves = condition["leaves"]
        item = dict(id=row["id"], category=row["rule_category"], inputs=len(leaves))
        if row["rule_category"] == "suspected":
            edges = []
            for leaf in leaves:
                std = standards.get(leaf.get("standard_id"), {})
                edges.append({**leaf, "doc_id": std.get("doc_id") or leaf.get("source_doc_id"),
                              "population_scope": std.get("population_scope", leaf.get("population_scope"))})
            draft = service._build_rule(
                dict(row), edges, list(range(1, len(edges) + 1)), row["min_hit"], row["llm_reason"],
                groups=[l["group_no"] for l in leaves], tier=condition.get("tier"),
            )
            item["accepted"] = draft is not None
        elif row["rule_category"] == "differential":
            texts = [r[0] for r in conn.execute(
                "SELECT content FROM extraction_chunks WHERE doc_id=? ORDER BY chunk_index", (row["doc_id"],)
            )]
            issues = Counter()
            for leaf in leaves:
                issue = diff._decision_issue(
                    leaf["lab_name"], leaf.get("source_phrase") or "", leaf.get("evidence_text") or "",
                    leaf.get("judgment") or {}, leaf["leaf_role"], row["target_disease_name"], texts,
                )
                if issue:
                    issues[issue] += 1
            item["issues"] = dict(issues)
        results.append(item)
    return results


def current_inventory(conn):
    """Report obsolete offsets, never silently relocate a reviewed source."""
    register_evidence_checks(conn)
    invalid = invalid_standard_ids(conn, [r[0] for r in conn.execute("SELECT id FROM basis_standards")])
    rules = {}
    for row in conn.execute("SELECT * FROM generated_rules ORDER BY id"):
        data = dict(row)
        condition = json.loads(row["condition_json"])
        hard = execution_flags(data, condition) + live_link_flags(conn, data, condition)
        proof = rule_evidence_flag(condition, row["rule_category"])
        rules[row["id"]] = {"blocking": sorted(set(hard)), "review": proof}
    chunks = defaultdict(list)
    for doc, index, text in conn.execute(
        "SELECT doc_id,chunk_index,content FROM extraction_chunks ORDER BY doc_id,chunk_index"
    ):
        chunks[doc].append((index, text or ""))
    stale = []
    for row in conn.execute("SELECT * FROM kg_relationships WHERE status='active' ORDER BY id"):
        doc = row["doc_id"]
        flags = live_context_flags(conn, row["relation_type"], doc, row["start_node_name"],
                                   row["end_node_name"], row["evidence_json"], row["properties_json"])
        if "relation_source_missing" not in flags:
            continue
        try:
            evidence = json.loads(row["evidence_json"] or "{}")
        except ValueError:
            evidence = {}
        if not isinstance(evidence, dict):
            evidence = {}
        quote = evidence.get("quote")
        matches = []
        if isinstance(quote, str) and quote.strip():
            for index, text in chunks[doc]:
                start = text.find(quote)
                while start >= 0:
                    matches.append([index, start, start + len(quote)])
                    start = text.find(quote, start + 1)
        stale.append(dict(id=row["id"], doc=doc, previous_chunk=evidence.get("chunk_index"),
                          exact_locations=matches))
    return {"invalid_standards": sorted(invalid), "rule_checks": rules, "stale_sources": stale}


def compare(database, details=False, cache_version="g-v12"):
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as src, \
            closing(sqlite3.connect(":memory:")) as conn:
        src.backup(conn)
        conn.row_factory = sqlite3.Row
        db = Snapshot(conn)
        matcher = DictMatcher(db)
        rows = conn.execute(
            "SELECT * FROM extraction_cache WHERE cache_key LIKE ? ORDER BY created_at, cache_key",
            (f"g:%:{cache_version}:%:strategy=semantic:%",),
        ).fetchall()
        if not rows:
            raise ValueError(f"No semantic graph caches for {cache_version}")
        inventory = current_inventory(conn)
        return {"graphs": [replay_graph(conn, matcher, r, details) for r in rows],
                "rules": replay_rules(conn, db), "inventory": inventory}


def compare_reference(graphs, reference):
    """Compare only byte-identical cached inputs, even after a new extraction job."""
    baseline = {row["input_sha256"]: row for row in reference["cache_pairs"]}
    totals = []
    for row in graphs:
        key = row["input_sha256"]
        if key not in baseline:
            continue
        old = baseline[key]["before"]
        totals.append({
            "doc": row["doc"], "created_at": row["created_at"],
            "before": old, "current": {name: row[name] for name in old},
        })
    if not totals:
        raise ValueError("No identical input hashes in the reference snapshot")
    return {"matched": totals, "unmatched": len(graphs) - len(totals)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--cache-version", default="g-v12")
    parser.add_argument("--details", action="store_true")
    parser.add_argument("--reference", type=Path, help="Saved comparison JSON containing cache_pairs")
    args = parser.parse_args()
    report = compare(args.database, args.details, args.cache_version)
    if args.reference:
        report["comparison"] = compare_reference(
            report["graphs"], json.loads(args.reference.read_text(encoding="utf-8"))
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))
