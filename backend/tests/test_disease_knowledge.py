import pytest
from fastapi import HTTPException

from app.api.knowledge import get_disease_knowledge
from app.core.config import Settings
from app.db.database import Database
from app.services.basis_standard_service import BasisStandardService
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.rule_generation_service import RuleGenerationService


def test_disease_knowledge_groups_documents_by_code_and_keeps_provenance(tmp_path):
    db = Database(tmp_path / "kb.db")
    settings = Settings(
        _env_file=None, data_dir=tmp_path, sqlite_path=db.path,
        upload_dir=tmp_path / "uploads", parsed_dir=tmp_path / "parsed",
    )
    graph = KnowledgeCenterService(db, settings)
    standards = BasisStandardService(db)
    rules = RuleGenerationService(db)
    with db.connect() as conn:
        conn.executemany(
            "INSERT INTO kg_nodes (id, doc_id, label, name, dict_term_code, properties_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, '2026-01-01', '2026-01-01')",
            [
                ("d1", "guide-1", "Disease", "Disease A", "A01", "{}"),
                ("d2", "guide-2", "Disease", "Alias of A", "", '{"icd10":"A01"}'),
                ("d3", "guide-3", "Disease", "Disease A", "B02", "{}"),
                ("d4", "guide-4", "Disease", "Disease A", "", "{}"),
                ("s1", "guide-1", "Symptom", "Finding 1", "", "{}"),
                ("s2", "guide-2-node", "ExamBasis", "Finding 2", "", "{}"),
                ("s3", "guide-3", "Symptom", "Finding 3", "", "{}"),
                ("s4", "guide-4", "Symptom", "Finding 4", "", "{}"),
            ],
        )
        conn.executemany(
            "INSERT INTO kg_relationships "
            "(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
            "relation_type, relation_name, properties_json, status, evidence_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'related', 'Related', '{}', ?, ?, '2026-01-01', '2026-01-01')",
            [
                ("r1", "guide-1", "d1", "Disease A", "s1", "Finding 1", "active", '["Quote 1"]'),
                ("r2", "guide-2", "s2", "Finding 2", "d2", "Alias of A", "active", '{"quote":"Quote 2","page_no":3}'),
                ("r3", "guide-3", "d3", "Disease A", "s3", "Finding 3", "active", "{}"),
                ("r4", "guide-4", "d4", "Disease A", "s4", "Finding 4", "active", "{}"),
                ("r5", "guide-1", "d1", "Disease A", "s3", "Finding 3", "pending", "{}"),
            ],
        )
        conn.execute(
            "INSERT INTO basis_standards "
            "(id, edge_id, doc_id, disease_code, disease_name, item_kind, item_code, item_name, "
            "judgment_json, content_hash, created_at, updated_at) "
            "VALUES ('st2', 'r2', 'guide-2', 'A01', 'Alias of A', 'exam', 'ex2', 'Finding 2', "
            "'{}', 'hash', '2026-01-01', '2026-01-01')"
        )
        conn.executemany(
            "INSERT INTO generated_rules "
            "(id, doc_id, disease_code, disease_name, condition_json, dedup_key, source_edge_ids, evidence_texts, "
            "status, content_hash, created_at, updated_at) "
            "VALUES (?, 'guide-1', ?, 'Disease A', ?, ?, '[\"r1\",\"r2\"]', '[]', ?, "
            "'hash', '2026-01-01', '2026-01-01')",
            [
                ("rule-1", "A01", '{"leaves":[]}', "key-1", "pending"),
                ("rule-2", "A01", '{"leaves":[]}', "key-2", "rejected"),
                ("rule-3", "B02", '{"leaves":[]}', "key-3", "active"),
            ],
        )

    data = get_disease_knowledge("d1", graph, rules, standards)
    assert data["disease_code"] == "A01"
    assert [(node["id"], node["doc_id"]) for node in data["disease_nodes"]] == [
        ("d1", "guide-1"), ("d2", "guide-2"),
    ]
    assert [(row["id"], row["doc_id"], row["direction"]) for row in data["related"]] == [
        ("r1", "guide-1", "outbound"), ("r2", "guide-2", "inbound"),
    ]
    assert data["related"][0]["evidence"]["quote"] == "Quote 1"
    assert data["related"][1]["evidence"]["page_no"] == 3
    assert data["related"][1]["node_doc_id"] == "guide-2-node"
    assert [item["id"] for item in data["standards"]] == ["st2"]
    assert [item["id"] for item in data["rules"]] == ["rule-1"]

    uncoded = get_disease_knowledge("d4", graph, rules, standards)
    assert [node["id"] for node in uncoded["disease_nodes"]] == ["d4"]
    assert [row["id"] for row in uncoded["related"]] == ["r4"]
    assert uncoded["standards"] == uncoded["rules"] == []
    with pytest.raises(HTTPException) as exc:
        get_disease_knowledge("s1", graph, rules, standards)
    assert exc.value.status_code == 404
