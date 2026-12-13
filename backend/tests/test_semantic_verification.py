"""Synthetic decision-boundary tests. No external model calls or business writes."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.clinical_support import check_source_scope
from app.services.clinical_verifier import verify_claims
from app.services.evidence_aligner import EvidenceAligner
from app.services.knowledge_center.graph_semantic_extract import build_clinical_bundles
from scripts.evaluate_clinical_scope import evaluate
from test_clinical_support import (
    CLASSES, RELATIONS, BusinessSyncService, Database, KnowledgeCenterService,
    _make_settings, drug, project, utc_now,
)
from test_recommendation_spans import chunk, complete, QUOTE


def test_subjects_must_match_even_when_values_are_identical():
    from app.services.clinical_conditions import restriction_flags
    assert "scope_bound_mismatch" in restriction_flags("指标甲>5时推荐甲药", "指标乙>5", "")
    assert restriction_flags("甲>5且(乙>6或丙>7)时推荐甲药", "乙>6且(甲>5或丙>7)", "")
    assert not restriction_flags("甲>5且(乙>6或丙>7)时推荐甲药", "甲>5且(乙>6或丙>7)", "")
    assert "scope_bound_mismatch" in restriction_flags("甲>5且乙>5时推荐甲药", "甲>5且甲>5", "")


def test_scope_regression_set():
    score = evaluate(Path(__file__).parent / "fixtures/clinical_scope.csv")
    assert not score["errors"]
    assert score["tp"] == 10 and score["tn"] == 20


def test_scoped_table_and_duplicate_context():
    header = "[TABLE] 示例\n适用人群\t推荐意见\t推荐类别\t证据水平\n"
    row = "成人\t" + QUOTE + "\tⅡa\tB"
    chunks = [chunk(header + row)]
    hit = complete(chunks)
    assert hit and hit["quote"] == row
    aligner = EvidenceAligner(chunks)
    evidence = {}
    assert not check_source_scope(aligner, hit, {"population": "成人"}, evidence)
    assert evidence["source_row"] == row
    assert "table_row_scope_unverified" in check_source_scope(aligner, hit, {}, {})
    assert not complete([chunk(header + row[2:])])
    assert EvidenceAligner([chunk(header + row + "\n儿童\t" + QUOTE + "\tⅠ\tA")]).ambiguous_context(QUOTE)
    assert EvidenceAligner([chunk(QUOTE), chunk(QUOTE, 1, title="儿童")]).ambiguous_context(QUOTE)
    assert not EvidenceAligner([chunk(QUOTE), chunk(QUOTE, 1)]).ambiguous_context(QUOTE)


def test_treatment_bundles_preserve_siblings_and_table_headers():
    header = "[TABLE] 示例\n适用人群\t推荐意见\t推荐类别\t证据水平\n"
    rows = [f"人群{i}\t{QUOTE}\tIIa\tB\n" for i in range(70)]
    data = [chunk(header + "".join(rows), title="6.1 成人治疗"),
            chunk("儿童治疗", 1, title="6.2 儿童治疗")]
    bundles = build_clinical_bundles(data, max_chars=550)
    assert len(bundles) >= 3
    assert all(header in b.text and "儿童治疗" not in b.text for b in bundles[:-1])
    assert QUOTE not in bundles[-1].text
    assert all(sum(b.text.splitlines().count(row.rstrip()) for b in bundles) == 1 for row in rows)


def setup_graph(tmp_path, text):
    settings = _make_settings(tmp_path)
    db = Database(settings.sqlite_path)
    svc = KnowledgeCenterService(db, settings)
    sync = BusinessSyncService(db, settings)
    now = utc_now()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO documents(id,filename,title,file_path,status,created_at,updated_at) "
            "VALUES('t','t.pdf','合成指南','/tmp/t.pdf','parsed',?,?)", (now, now))
        conn.execute(
            "INSERT INTO chunks(id,doc_id,doc_title,content,page_no,section_title,chunk_index,"
            "metadata_json,created_at) VALUES('ch','t','合成指南',?,1,'治疗',0,'{}',?)", (text, now))
    return svc, sync


def persist(svc, graph):
    svc._persist_graph("t", graph, node_classes=CLASSES, relation_templates=RELATIONS)
    with svc.db.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM kg_relationships")]


@pytest.mark.parametrize("prefix,flag", [
    ("若无禁忌证，", "truncated_source_scope"),
    ("[流程图] 条件分支\n[连接] 成人 [是] → ", "diagram_branch_unverified"),
    ("[TABLE] 样例\n适用人群\t推荐意见\n成人\t", "table_row_scope_unverified"),
])
def test_model_approval_cannot_bypass_context(tmp_path, prefix, flag):
    quote = "甲病患者推荐使用示例甲药。"
    svc, sync = setup_graph(tmp_path, prefix + quote)
    graph = project([drug("示例甲药", quote, "甲病")])
    graph["relationships"][0]["_verification"] = dict(verdict="SUPPORTED", reason="通过")
    row, = persist(svc, graph)
    assert flag in row["quality_flags"]
    assert row["status"] == "pending"
    assert not sync._load_graph_data(None, None, include_pending=True)[1]


def test_two_claims_reviewed_separately_and_switchable(tmp_path):
    adult, child = "成年甲病患者推荐使用示例甲药。", "儿童甲病患者推荐使用示例甲药。"
    svc, sync = setup_graph(tmp_path, adult + child)
    graph = project([drug("示例甲药", adult, "成年", "成年"), drug("示例甲药", child, "儿童", "儿童")])

    async def chat(user, **opts):
        assert opts["model"] == "second"
        assert [d["quote"] for d in json.loads(user)] == [adult, child]
        return json.dumps({"reviews": [
            dict(id=1, verdict="CONFLICT", reason="核对分组"),
            dict(id=0, verdict="SUPPORTED", reason="一致"),
        ]})

    svc.llm = SimpleNamespace(_chat=chat, _extract_json=lambda text: text)
    asyncio.run(verify_claims(svc, graph, [chunk(adult + child)], "second"))
    row, = persist(svc, graph)
    ev = json.loads(row["evidence_json"])
    assert ev["verification"]["verdict"] == "SUPPORTED"
    other, = ev["unreviewed_claims"]
    assert other["support_status"] == "CONFLICTED"
    assert other["span"]["verification"]["reason"] == "核对分组"
    assert "verifier_conflict" in other["flags"]
    assert not sync._load_graph_data(None, None, include_pending=True)[1]

    for index, quote, remaining in [(0, adult, child), (1, child, adult), (1, adult, child)]:
        item, = svc.list_kg_node_relationships(row["start_node_id"])["items"]
        selected = svc.update_kg_relationship(row["id"], status="active", confirm_claim=index,
                                              review_token=item["review_token"])
        snapshot = json.loads(selected["evidence_json"])
        assert snapshot["quote"] == quote
        other, = snapshot["other_statements"]
        assert other["quote"] == remaining and "review_history" not in other["span"]
        assert len(sync._load_graph_data(None, None)[1]) == 1
    assert len(snapshot["review_history"]) == 3


@pytest.mark.parametrize("mode", ["timeout", "duplicate", "malformed", "conflict", "partial"])
def test_negative_and_incomplete_reviews_do_not_publish(tmp_path, mode):
    quote = "甲病患者推荐使用示例甲药。"
    svc, sync = setup_graph(tmp_path, quote)
    graph = project([drug("示例甲药", quote, "甲病")])

    async def chat(*args, **kwargs):
        if mode == "timeout":
            raise TimeoutError
        if mode == "malformed":
            return "invalid"
        replies = [dict(id=9, verdict="SUPPORTED", reason="未知ID")]
        if mode == "duplicate":
            replies += [dict(id=0, verdict="SUPPORTED", reason="重复")] * 2
        else:
            replies.append(dict(id=0, verdict=mode.upper(), reason="待核查"))
        return json.dumps({"reviews": replies})

    svc.llm = SimpleNamespace(_chat=chat, _extract_json=lambda text: text)
    asyncio.run(verify_claims(svc, graph, [chunk(quote)], "second"))
    row, = persist(svc, graph)
    verdict = mode if mode in ("conflict", "partial") else "unknown"
    assert "verifier_" + verdict in row["quality_flags"]
    assert json.loads(row["evidence_json"])["verification"]["verdict"] == verdict.upper()
    assert row["status"] == "pending"
    assert not sync._load_graph_data(None, None, include_pending=True)[1]


@pytest.mark.parametrize("before,after", [("尚无证据", "。"), ("甲病患者", "，儿童除外。")])
def test_do_not_accept_truncated_negation_or_exception(tmp_path, before, after):
    quote = "推荐使用示例甲药"
    svc, _ = setup_graph(tmp_path, before + quote + after)
    row, = persist(svc, project([drug("示例甲药", quote, "")]))
    assert "truncated_source_scope" in row["quality_flags"]


def test_review_runs_on_cached_graph_without_polluting_it(tmp_path, monkeypatch):
    quote = "甲病患者推荐使用示例甲药。"
    svc, _ = setup_graph(tmp_path, quote)
    graph = project([drug("示例甲药", quote, "甲病")])
    graph["_entity_info_cache"] = {}
    graph["relationships"][0]["_verification"] = dict(verdict="SUPPORTED", reason="抽取阶段的伪造结果")
    monkeypatch.setattr(svc, "_cache_get", lambda key: graph)
    monkeypatch.setattr(svc, "_get_config", lambda key, default=None: {
        "graph_claim_review_model": "second", "graph_closure_enabled": False,
    }.get(key, default))

    async def chat(*args, **kwargs):
        return json.dumps({"reviews": [dict(id=0, verdict="CONFLICT", reason="模型提示复核")]})

    monkeypatch.setattr(svc.llm, "_chat", chat)
    asyncio.run(svc._extract_graph_with_llm(
        "t", "合成指南", quote, dict(node_classes=CLASSES, relation_templates=RELATIONS),
        "template", "hash", "first", defer_conflict_resolve=True))
    with svc.db.connect() as conn:
        row = conn.execute("SELECT status,evidence_json FROM kg_relationships").fetchone()
    assert row["status"] == "pending"
    assert json.loads(row["evidence_json"])["verification"]["verdict"] == "CONFLICT"
    assert graph["relationships"][0]["_verification"]["verdict"] == "SUPPORTED"


def test_blind_export_requires_review_and_does_not_overwrite(tmp_path):
    import csv
    from scripts.evaluate_clinical_scope import export_cases
    quote = "甲病患者推荐使用示例甲药。"
    svc, _ = setup_graph(tmp_path, quote)
    persist(svc, project([drug("示例甲药", quote, "甲病")]))
    path = tmp_path / "cases.csv"
    assert export_cases(Path(svc.settings.sqlite_path), path)["total"] == 1
    with path.open(encoding="utf-8-sig", newline="") as stream:
        row, = csv.DictReader(stream)
        assert not row["expected"] and "flags" not in row
    with pytest.raises(ValueError, match="Missing adjudication"):
        evaluate(path)
    with pytest.raises(FileExistsError):
        export_cases(Path(svc.settings.sqlite_path), path)
