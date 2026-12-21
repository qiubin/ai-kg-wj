import asyncio
import json

from app.db.database import Database
from app.services.graph_template_group_service import GraphTemplateGroupService
from app.services.pack_rule_policy import PackRulePolicy
from app.services.rule_generation_service import RuleGenerationService
from tests.test_rule_generation import (
    _FakeLLM, _make_settings, _seed_basis_edge,
)
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.basis_standard_service import BasisStandardService


def test_legacy_migration_and_explicit_disable_survive_restart(tmp_path):
    db = Database(tmp_path / 'old.db')
    with db.connect() as conn:
        conn.execute('CREATE TABLE graph_template_groups (id TEXT PRIMARY KEY, name TEXT, sort_order INTEGER)')
        conn.execute("INSERT INTO graph_template_groups VALUES ('disease', '旧疾病包', 10)")
    service = GraphTemplateGroupService(db)
    assert service.get_group('disease')['enabled_rule_categories'] == ['suspected', 'differential']
    assert service.get_group('tcm')['enabled_rule_categories'] == []
    before = service.get_group('disease')
    service.update_group('disease', config={'enabled_rule_categories': []})
    service._create_table()  # Simulate a new process running the idempotent bootstrap.
    after = service.get_group('disease')
    assert after == {**before, 'enabled_rule_categories': []}


def test_policy_resolves_explicit_inferred_and_batch_packs(tmp_path):
    db = Database(tmp_path / 'policy.db')
    groups = GraphTemplateGroupService(db)
    custom = groups.create_group('自定义', {'enabled_rule_categories': ['differential']})
    with db.connect() as conn:
        conn.execute('CREATE TABLE knowledge_templates (id TEXT, template_type TEXT, payload_json TEXT)')
        conn.execute("INSERT INTO knowledge_templates VALUES ('tcm_tpl', 'graph', ?)",
                     (json.dumps({'node_classes': [{'classCode': 'TcmPrescription'}]}),))
        conn.execute('CREATE TABLE knowledge_extraction_jobs ('
                     'id TEXT, doc_id TEXT, doc_ids_json TEXT, graph_template_id TEXT, '
                     'pack_id TEXT, status TEXT, created_at TEXT)')
        conn.executemany('INSERT INTO knowledge_extraction_jobs VALUES (?, ?, ?, ?, ?, ?, ?)', [
            ('old', 'a', '[]', 'other', 'disease', 'success', '2025-01-01'),
            ('inferred', 'a', '[]', 'tcm_tpl', None, 'success', '2025-01-02'),
            ('failed', 'a', '[]', 'other', 'disease', 'failed', '2025-01-03'),
            ('batch', 'b', '["b", "c"]', 'tcm_tpl', custom['id'], 'extracting', '2025-01-04'),
            ('batch:c', 'c', '[]', 'tcm_tpl', None, 'running', '2025-01-04'),
        ])
    policy = PackRulePolicy(db)
    assert not policy.allows('a', 'suspected')
    assert not policy.allows('a', 'differential')
    for doc in ('b', 'c'):
        assert policy.allows(doc, 'differential')
        assert not policy.allows(doc, 'suspected')
    assert policy.allows('legacy', 'suspected')


def test_disabling_stops_generation_and_manual_sources_but_keeps_graph_and_rules(tmp_path):
    settings = _make_settings(tmp_path)
    db = Database(settings.sqlite_path)
    KnowledgeCenterService(db, settings)
    BasisStandardService(db)
    _seed_basis_edge(db, rel_id='r1', lab_code='CTN', lab_name='肌钙蛋白')
    _seed_basis_edge(db, rel_id='r2', lab_code='MYO', lab_name='肌红蛋白', evidence='肌红蛋白超过3倍正常上限')
    llm = _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"reason":"标志物组合"}]}'])
    service = RuleGenerationService(db, llm)
    groups = GraphTemplateGroupService(db)
    assert asyncio.run(service.generate_all(rule_category='suspected'))['created'] == 1
    with db.connect() as conn:
        before_graph = [tuple(r) for r in conn.execute('SELECT * FROM kg_relationships ORDER BY id')]
        before_rules = [tuple(r) for r in conn.execute('SELECT * FROM generated_rules ORDER BY id')]
    groups.update_group('disease', config={'enabled_rule_categories': ['differential']})
    call_count = len(llm.calls)
    for generate in (
        service.generate_all(rule_category='suspected'),
        service.generate_for_doc('doc1', rule_category='suspected'),
        service.generate_for_docs_by_disease(['doc1'], rule_category='suspected'),
    ):
        assert asyncio.run(generate)['created'] == 0
    assert len(llm.calls) == call_count
    assert service.list_disease_candidates('I21.0', 'suspected') == []
    assert len(service.list_disease_candidates('I21.0', 'differential')) == 2
    with db.connect() as conn:
        assert [tuple(r) for r in conn.execute('SELECT * FROM kg_relationships ORDER BY id')] == before_graph
        assert [tuple(r) for r in conn.execute('SELECT * FROM generated_rules ORDER BY id')] == before_rules
    groups.update_group('disease', config={'enabled_rule_categories': ['suspected']})
    assert len(service.list_disease_candidates('I21.0', 'suspected')) == 2
