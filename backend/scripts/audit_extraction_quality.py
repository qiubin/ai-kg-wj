"""Read-only audit of local PDF extraction and existing knowledge snapshots.

Run with --books DIR --database DB --output FILE.json. Only the throwaway
snapshot is opened by services that may create tables. No external API calls.
"""
import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import Settings
from app.db.database import Database
from app.parsing.router import ParseRouter
from app.services.chunk_service import ChunkService
from app.services.dict_local_synonyms import normalize_synonym
from app.services.dict_matcher import DictMatcher
from app.services.evidence_aligner import EvidenceAligner, _compact_with_map, align_in_text
from app.services.judgment import evaluate_judgment, validate_judgment
from app.services.knowledge_center.graph_schema import GraphSchemaMixin
from app.services.recommendation_evidence import recommendation_markers, relation_support_flags
from app.services.rule_generation_service import RuleGenerationService


def compact(text):
    return _compact_with_map(str(text or ""))[0]


def rows(conn, table):
    return [dict(r) for r in conn.execute("SELECT * FROM " + table)]


def extract(files, work):
    settings = Settings(_env_file=None, data_dir=work, parsed_dir=work/"parsed",
                        sqlite_path=work/"audit.db", upload_dir=work/"uploads")
    router = ParseRouter(settings)
    for path in files:
        parsed = router.parse(path)
        chunks = ChunkService(settings).build_chunks(parsed, path.stem)
        yield path, dict(quality=parsed["quality"], sha=parsed["source_pdf"]["sha256"],
                         chunks=[dict(asdict(c), chunk_index=i) for i, c in enumerate(chunks)])


def _rules(db, rules, edges, standards):
    service = RuleGenerationService(db)
    for r in rules:
        rid = r["id"]
        leaves = json.loads(r["condition_json"])["leaves"]
        baseline = json.loads(r["test_case_json"] or "{}").get("findings", [])
        probes = {"empty": [], "example": baseline,
                  "unavailable": [dict(f, available=False) for f in baseline]}
        flags, details = [], []
        for index, leaf in enumerate(leaves):
            label = leaf.get("lab_name") or ""
            edge_id = leaf.get("edge_id")
            judgment = leaf.get("judgment") or {}
            error = validate_judgment(dict(judgment), leaf.get("item_kind"))
            if error:
                flags.append(error)
            if edge_id and edge_id not in edges:
                flags.append("missing_edge")
            if leaf.get("standard_id") and leaf["standard_id"] not in standards:
                flags.append("missing_standard")
            quote = leaf.get("evidence_text") or ""
            if quote and label and compact(label) not in compact(quote):
                flags.append("leaf_name_not_literal")
            if label and leaf.get("lab_code") == label:
                flags.append("name_as_code")
            bounds = []
            if not error and judgment.get("kind") == "absolute":
                value = float(judgment["value"])
                for delta in (-.01, 0, .01):
                    finding = {"value": value+delta, "unit": judgment.get("unit")}
                    bounds.append(evaluate_judgment(judgment, finding)["matched"])
                if judgment.get("unit") and evaluate_judgment(
                        judgment, {"value": value, "unit": "different"})["matched"] is not None:
                    flags.append("unit_not_checked")
            details.append(dict(name=label, quote=quote, bounds=bounds, judgment=judgment, edge=edge_id))
        cases = {k: service.simulate_rule(rid, v)["triggered"] for k,v in probes.items()}
        if r["rule_category"] != "differential" and (cases["empty"] or cases["unavailable"]):
            flags.append("trigger_without_findings")
        yield dict(id=rid, category=r["rule_category"], disease=r["disease_name"],
                   target=r["target_disease_name"], status=r["status"], cases=cases,
                   flags=sorted(set(flags)), leaves=details)


def mutation_probes(chunks):
    """Change one operator or quantity per short sentence, keeping a positive control."""
    inverse = {"<": ">", ">": "<", "≤": "≥", "≥": "≤"}
    for chunk in chunks:
        if chunk["content_type"] != "text":
            continue
        for part in re.split(r"[。！？；;]", chunk["content"]):
            text = re.sub(r"\s+", " ", part).strip()
            if not 16 <= len(text) <= 80:
                continue
            m = re.search(r"[<>≤≥]|\d+(?:\.\d+)?(?=\s*(?:mm|mg|%|h|min|岁|天|周|年|个月|次))", text)
            if not m:
                continue
            changed = text[:m.start()] + inverse.get(m[0], "9" + m[0]) + text[m.end():]
            yield dict(chunk=chunk["chunk_index"], text=text, changed=changed,
                       original_found=align_in_text(text, text) is not None,
                       changed_found=align_in_text(text, changed) is not None)


def audit(conn, db, documents):
    report = {}
    classes = rows(conn, "kg_node_classes")
    templates = rows(conn, "kg_relation_templates")
    labels = {c["class_code"] for c in classes}
    expected = GraphSchemaMixin._class_expected_props([json.loads(c["payload_json"]) for c in classes])
    triples = [(t["source_class_code"], t["relation_code"], t["target_class_code"]) for t in templates]
    report["templates"] = dict(classes=len(classes), relations=len(templates),
        missing_endpoints=[t for t in triples if t[0] not in labels or t[2] not in labels],
        duplicates=[t for t, n in Counter(triples).items() if n>1],
        no_required_fields=sorted(k for k in labels if not expected.get(k)))
    matcher = DictMatcher(db)
    aligners, sources, files = {}, {}, []
    known = {r["id"]: r for r in rows(conn, "documents")}
    for path, result in documents:
        if hashlib.sha256(path.read_bytes()).hexdigest() != result["sha"]:
            raise ValueError(f"Source changed: {path.name}")
        q = result["quality"]
        chunks = [c for c in result["chunks"] if c["metadata"].get(
            "extraction_eligible", not q.get("extraction_blocked"))]
        hits = matcher.scan_chunks(chunks)
        grades = []
        for c in chunks:
            text = c["content"]
            for m in recommendation_markers(text):
                page = c["page_no"]
                for offset, p in c["metadata"].get("source_page_offsets", []):
                    if offset <= m["start"]:
                        page = p
                grades.append(dict(m, page=page, chunk=c["chunk_index"],
                                   context=text[max(0,m["start"]-75):m["end"]]))
        # Same title may refer to a revised PDF. Never replay against different bytes.
        doc = None
        for k, v in known.items():
            if v["title"] != path.stem and Path(v["filename"]).stem != path.stem:
                continue
            uploaded = Path(v["file_path"] or "")
            if uploaded.is_file() and hashlib.sha256(uploaded.read_bytes()).hexdigest() == result["sha"]:
                doc = k
                break
        if doc:
            aligners[doc] = EvidenceAligner(chunks)
        sources[path.name] = [compact(c["content"]) for c in chunks]
        files.append(dict(file=path.name, doc=doc, sha=result["sha"], pages=q["source_page_count"],
                          processed=q["processed_page_count"], reviews=q["review_block_count"],
                          issues=q["issues"], total=len(result["chunks"]), eligible=len(chunks),
                          characters=sum(len(c["content"]) for c in chunks),
                          hits=[dict(asdict(h), page=chunks[h.first_chunk]["page_no"]) for h in hits],
                          markers=grades, probes=list(mutation_probes(chunks))))
    report["files"] = files

    def located(doc, text, name=None):
        if name and doc in aligners:
            match = aligners[doc].locate_mention(name, text)
        else:
            match = aligners[doc].locate(text) if doc in aligners else None
        if match:
            src = aligners[doc].chunk_at(match.chunk_index)["content"]
            assert src[match.start:match.end] == match.quote
            return asdict(match)
        return {"status":"unmatched" if doc in aligners else "not_tested"}

    lex = defaultdict(set)
    by_name = defaultdict(set)
    for cat, code, term in conn.execute("SELECT category,code,term FROM nlp_lexicon_terms"):
        lex[cat,code].add(term)
        by_name[cat,normalize_synonym(term)].add(code)
    syns = []
    for s in rows(conn, "dict_synonyms"):
        if not s["enabled"]:
            continue
        cat, code, term, name = s["category"], s["target_code"], s["target_term"], s["synonym"]
        dest = lex.get((cat,code), set())
        key = normalize_synonym(name)
        flags = []
        if not dest:
            flags.append("missing_code")
        elif normalize_synonym(term) not in {normalize_synonym(t) for t in dest}:
            flags.append("target_name_mismatch")
        if key != s["norm_synonym"]:
            flags.append("normalization_mismatch")
        if by_name.get((cat,key), set()) - {code}:
            flags.append("alias_is_other_term")
        if key and key in normalize_synonym(term) and key != normalize_synonym(term):
            flags.append("target_more_specific_check")
        if re.fullmatch("[a-z]{1,2}",key):
            flags.append("short_alias")
        # Whole English tokens only, avoiding e.g. STE inside STEMI.
        pattern = re.compile(r"(?<![a-z0-9])"+re.escape(compact(name))+r"(?![a-z0-9])"
                             if name.isascii() else re.escape(compact(name)))
        seen = [f for f, texts in sources.items() if any(pattern.search(t) for t in texts)]
        syns.append(dict(category=cat, name=name, term=term, code=code, source=s["source"], flags=flags, files=seen))
    report["synonyms"] = syns
    candidates = []
    refs = defaultdict(list)
    for s in rows(conn, "dict_candidate_sources"):
        refs[s["candidate_id"]].append(s)
    for c in rows(conn, "dict_candidates"):
        cat, name = c["category"], c["raw"]
        proofs = [dict(doc=r["doc_id"], quote=r["quote"], page=r["page_no"],
                       match=located(r["doc_id"], r["quote"])) for r in refs[c["id"]]]
        candidates.append(dict(name=name, category=cat, review=c["review_status"],
            publication=c["publish_status"], codes=sorted(by_name.get((cat,normalize_synonym(name)), set())),
            sources=proofs))
    report["candidates"] = candidates
    ns = {r["id"]:r for r in rows(conn,"kg_nodes")}
    es = {r["id"]:r for r in rows(conn,"kg_relationships")}
    nodes = []
    for n in rows(conn,"kg_node_sources"):
        label = n["label"]
        quote = (json.loads(n["evidence_json"] or "{}").get("mention") or {}).get("quote","")
        values = json.loads(n["properties_json"] or "{}")
        nodes.append(dict(id=n["node_id"], doc=n["doc_id"], label=label, name=n["name"],
            code=n["dict_term_code"], status=n["status"], declared=label in labels,
            missing=[k for k in expected.get(label,[]) if values.get(k) in (None,"",[])],
            quote=quote, match=located(n["doc_id"],quote,n["name"])))
    report.update(node_count=len(ns), edge_count=len(es), nodes=nodes)
    edges = []
    for r in rows(conn, "kg_rel_sources"):
        e = es[r["rel_id"]]
        start = ns.get(e["start_node_id"],{}).get("label")
        end = ns.get(e["end_node_id"],{}).get("label")
        props = json.loads(r["properties_json"] or "{}")
        quote = json.loads(r["evidence_json"] or "{}").get("quote") or props.get("evidence_text","")
        match = located(r["doc_id"], quote)
        flags = relation_support_flags(e["relation_type"], quote, e["start_node_name"], e["end_node_name"], props)
        if match["status"] not in ("exact","exact_ws","citation"):
            flags.append(match["status"])
        edges.append(dict(id=e["id"], doc=r["doc_id"], status=r["status"], start=e["start_node_name"],
                          end=e["end_node_name"], type=e["relation_type"], flags=flags, quote=quote,
                          declared=(start,e["relation_type"],end) in triples, match=match))
    report["edges"] = edges
    standards = {r["id"] for r in rows(conn,"basis_standards")}
    report["rules"] = list(_rules(db, rows(conn,"generated_rules"),es,standards))
    return report


def run(database, documents, work):
    snapshot = work/"snapshot.db"
    with sqlite3.connect(database.resolve().as_uri()+"?mode=ro", uri=True) as src, sqlite3.connect(snapshot) as dest:
        src.backup(dest)
    src.close()
    dest.close()
    db = Database(snapshot)
    with db.connect() as conn:
        return audit(conn, db, documents)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--books", required=True, type=Path, action="append")
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="extraction_audit_") as folder:
        work = Path(folder)
        files = sorted({p.resolve() for folder in args.books for p in folder.rglob("*.pdf")})
        if not files:
            parser.error("No PDF files in the selected directories")
        result = run(args.database, extract(files,work), work)
        with args.output.open("x", encoding="utf8") as out:
            json.dump(result,out,ensure_ascii=False,indent=2)
