"""Rule-centre source and execution regressions against isolated SQLite databases."""
import pytest

from app.db.database import Database, utc_now
from app.services.basis_standard_service import BasisStandardService
from app.services.business_sync_service import BusinessSyncService
from app.services.judgment import derived_measure
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.recommendation_evidence import source_context_flags
from app.services.rule_evidence import execution_flags
from app.services.rule_generation_service import RuleGenerationService
from tests.test_counter_evidence_gates import _settings
from tests.test_rule_generation import _seed_basis_edge


@pytest.fixture
def centre(tmp_path):
    settings = _settings(tmp_path)
    db = Database(settings.sqlite_path)
    KnowledgeCenterService(db, settings)
    standards = BasisStandardService(db)
    rules = RuleGenerationService(db)
    for item in ("甲项", "乙项"):
        _seed_basis_edge(db, rel_id=item, lab_code=item, lab_name=item, standard_status="pending",
                         evidence="必须同时满足甲项升高和乙项升高。")
    return db, standards, rules, BusinessSyncService(db, settings)


def payload():
    return dict(disease_code="I21.0", leaves=[dict(edge_id=item, standard_id="bstd_" + item)
                                              for item in ("甲项", "乙项")])


@pytest.mark.parametrize("mutation", [
    "DELETE FROM kg_relationships WHERE id='甲项'",
    "UPDATE basis_standards SET doc_id='missing' WHERE edge_id='甲项'",
    "UPDATE basis_standards SET evidence_text='过时的依据' WHERE edge_id='甲项'",
    "UPDATE kg_relationships SET status='pending' WHERE id='甲项'",
])
def test_stale_source_blocked_on_all_paths(centre, mutation):
    db, standards, rules, sync = centre
    saved = rules.save_rule(payload())
    assert saved["ok"], saved
    with db.connect() as conn:
        conn.execute(mutation)
    sid = "bstd_甲项"
    assert not standards.approve(sid)["ok"]
    assert not standards.update_judgment(sid, dict(kind="direction", direction="HIGH"), True)["ok"]
    assert not rules.approve_rule(saved["id"])["ok"]
    assert "rule_standard_invalid" in rules.list_rules()["items"][0]["quality_flags"]
    with db.connect() as conn:
        assert not conn.execute("SELECT count(*) FROM basis_standards WHERE status='active'").fetchone()[0]
        assert standards.auto_confirm(conn, None, utc_now())["blocked"] == 1
        conn.execute("UPDATE basis_standards SET status='active',human_locked=1")
        conn.execute("UPDATE generated_rules SET status='active',human_locked=1")
    assert not sync._load_active_standards([sid])
    assert not sync._load_active_rules()


def test_edit_identity_and_live_scope(centre):
    db, standards, rules, sync = centre
    with db.connect() as conn:
        conn.execute("UPDATE basis_standards SET population_scope='adult'")
        conn.execute(
            "INSERT INTO basis_standards(id,edge_id,doc_id,disease_code,disease_name,item_kind,item_code,"
            "item_name,judgment_json,evidence_text,status,content_hash,created_at,updated_at,population_scope) "
            "SELECT 'child1',edge_id,doc_id,disease_code,disease_name,item_kind,item_code,item_name,"
            "judgment_json,evidence_text,status,content_hash,created_at,updated_at,'child' "
            "FROM basis_standards WHERE edge_id='甲项'"
        )
    data = payload()
    del data["leaves"][0]["standard_id"]
    assert not rules.save_rule(data)["ok"]
    data["leaves"][0]["standard_id"] = "child1"
    assert not rules.save_rule(data)["ok"]
    saved = rules.save_rule(payload())
    assert saved["ok"], saved
    item = rules.list_rules()["items"][0]
    assert item["population_scope"] == "adult"
    assert item["condition"]["leaves"][0]["standard_id"] == "bstd_甲项"
    with db.connect() as conn:
        conn.execute("UPDATE basis_standards SET population_scope='child' WHERE edge_id='乙项'")
    assert not rules.approve_rule(saved["id"])["ok"]
    assert not rules.simulate_rule(saved["id"], item["test_case"]["findings"])["triggered"]
    assert "rule_population_mismatch" in rules.list_rules()["items"][0]["quality_flags"]
    assert all(s["status"] == "pending" for s in standards.list_standards()["items"])


def test_direction_and_premise_are_target_specific():
    def check(target, quote):
        return source_context_flags("RECOMMEND_CHECK", "甲病", target, {}, {"quote": quote})
    assert "positive_recommendation_negated" in check("甲负荷试验", "不推荐采用甲负荷试验。")
    assert not check("乙检查", "不推荐甲检查，建议行乙检查。")
    quote = "心电图异常时，建议进一步行超声检查。"
    assert "check_is_premise" in check("心电图", quote)
    assert not check("超声检查", quote)
    assert "provoked_symptom" in source_context_flags(
        "HAS_SYMPTOM", "甲病", "头晕", {"condition": "通用"}, {"quote": "给药后出现头晕。"})


def test_required_group_and_analyte_guards():
    rule = dict(llm_reason="甲项联合乙项或丙项", min_hit=2)
    cond = dict(logic_mode="k_of_n", leaves=[{}, {}, {}])
    assert "rule_required_group" in execution_flags(rule, cond)
    assert not execution_flags(rule, dict(cond, logic_mode="all_groups"))
    assert not execution_flags(dict(rule, llm_reason="三项任选两项"), cond)
    quote = "转铁蛋 白饱和度（＞60%）"
    assert derived_measure(quote, "转铁蛋白") == "saturation"
    assert not derived_measure(quote, "转铁蛋白饱和度")


def test_unchanged_edit_cannot_discard_original_evidence(centre):
    _, _, rules, _ = centre
    data = dict(disease_code="I21.0", rule_category="differential", target_disease_name="目标疾病",
                target_disease_code="X", leaves=[
                    dict(item_name=name, item_kind="exam", evidence_text="甲项出现异常。", source_phrase="甲项")
                    for name in ("甲项", "乙项")
                ])
    saved = rules.save_rule(data)
    assert saved["ok"], saved
    for leaf in data["leaves"]:
        leaf.pop("source_phrase")
    result = rules.save_rule(dict(data, approve=True), rule_id=saved["id"])
    assert not result["ok"] and "复用" in result["error"]
