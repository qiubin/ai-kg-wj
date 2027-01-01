from app.services.hcm_evidence import audit, supplement_graph, CLAIMS
from app.services.hcm_golden_rules import evaluate_single_golden_rule


def edge(target, quote, kind="DISEASE_HAS_DIFFERENTIAL"):
    return dict(id="r", doc_id="d", end_node_name=target, ev={"quote":quote}, relation_type=kind,
                live=True, supported=True, reviewed_by="human")


def test_target_and_quote_both_required():
    assert set(CLAIMS) == set(range(1,16))
    r = edge("法布里病", "ＰＲ 间期缩短和心室预激波，则更支持糖原贮积病或法\n布雷病")
    claims, bound = audit(5, [r], [])
    assert bound and claims[0]["passed"]
    assert not audit(6, [r], [])[1]
    assert not audit(7, [edge("高血压","每6~12个月随访")], [])[1]
    assert not audit(12, [edge("苯肾上腺素","LVOTG>100mmHg时维拉帕米可能有害","DISEASE_HAS_CONTRAINDICATED_DRUG")], [])[1]


def test_polarity_and_scope():
    kind = "DISEASE_HAS_CONTRAINDICATED_DRUG"
    r = edge("盐酸维拉帕米片","LVOTG\n＞100 mmHg，出现低血压时维拉帕米可能有害", kind)
    assert audit(12, [r], [])[1]
    for change in (dict(live=False),dict(supported=False),dict(reviewed_by=None),dict(relation_type="HAS_DRUG")):
        assert not audit(12,[{**r,**change}],[])[1]
    r = edge("合并房颤抗凝治疗","对于合并临床房颤的患者，无论\nCHA₂DS₂-VASc 评分情况，在无禁忌证时均建议抗凝治疗。")
    assert audit(13,[r],[])[1]
    r["ev"]["quote"] = r["ev"]["quote"].replace("临床","亚临床")
    assert not audit(13,[r],[])[1]


def test_supplement_only_eligible_hcm():
    nodes = [dict(label="Disease",name="肥厚型心肌病")]
    edges = []
    quote = "儿童室壁厚度Z值＞2，并除外负荷增加。"
    def project(ok):
        supplement_graph(nodes,edges,[dict(content=quote, metadata={"extraction_eligible":ok})],
                         ["Imageology"],["DISEASE_HAS_IMAGEOLOGY"],"儿童肥厚型心肌病共识")
    project(False)
    assert not edges
    project(True)
    project(True)
    assert len(edges)==1 and edges[0]["evidence"]==quote


def test_population_and_boundary():
    p = dict(confirmed_hcm=True,age_years=43,active_propafenone_order=True)
    assert evaluate_single_golden_rule("HCM-G14",p)["status"]=="INSUFFICIENT_DATA"
    p.update(long_standing_hypertension=True, symmetric_lvh_ivs_free_wall_lt_1_3=True,max_lv_wall_thickness_mm=16)
    assert evaluate_single_golden_rule("HCM-G07",p)["status"]=="NO_MATCH"


def test_scd_history_window_and_missing_primary_factors():
    from app.services.hcm_golden_rules import CLINICAL_PRESET_CASES, calculate_esc_hcm_risk_scd
    p = dict(CLINICAL_PRESET_CASES[0]["inputs"])
    del p["unexplained_syncope_6m"]
    del p["recent_arrhythmic_syncope"]
    assert p["unexplained_syncope"]
    assert "unexplained_syncope_6m" in calculate_esc_hcm_risk_scd(p)["missing_fields"]
    assert evaluate_single_golden_rule("HCM-G09",p)["status"] == "INSUFFICIENT_DATA"


def test_projection_and_persistence_pending(tmp_path):
    from test_graph_semantic_extract import _make_settings, Database, utc_now, KnowledgeCenterService
    import json
    settings = _make_settings(tmp_path)
    db = Database(settings.sqlite_path)
    svc = KnowledgeCenterService(db,settings)
    title = "儿童肥厚型心肌病共识"
    text = "肥厚型心肌病儿童室壁厚度Z值＞2，并除外负荷增加。"
    now = utc_now()
    with db.connect() as conn:
        conn.execute("INSERT INTO documents(id,filename,title,file_path,status,created_at,updated_at) VALUES('test','t.pdf',?,'t.pdf','parsed',?,?)",(title,now,now))
        conn.execute("INSERT INTO chunks(id,doc_id,doc_title,content,page_no,section_title,chunk_index,metadata_json,created_at) VALUES('c','test',?,?,2,'诊断',0,'{}',?)",(title,text,now))
    nodes = [dict(label="Disease",name="肥厚型心肌病")]
    edges = []
    supplement_graph(nodes,edges,[dict(content=text)],["Imageology"],["DISEASE_HAS_IMAGEOLOGY"],title)
    svc._persist_graph("test",dict(nodes=nodes,relationships=edges),
                       node_classes=[dict(classCode=x) for x in ("Disease","Imageology")],
                       relation_templates=[dict(sourceClassCode="Disease",relationCode="DISEASE_HAS_IMAGEOLOGY",targetClassCode="Imageology")])
    with db.connect() as conn:
        r = conn.execute("SELECT status,evidence_json FROM kg_relationships").fetchone()
        assert r and r[0]=="pending" and json.loads(r[1])["quote"]==text


def test_provocation_condition_is_not_part_of_check_name():
    nodes = [dict(label="Disease",name="肥厚型心肌病")]
    edges = []
    text = "对于静息状态下LVOTG<50 mmHg且药物治疗效果不佳的HCM患者，推荐进行激发/负荷超声心动图检查。"
    supplement_graph(nodes,edges,[dict(content=text)],["Check"],["RECOMMEND_CHECK"],"肥厚型心肌病指南")
    assert edges[0]["end"]=="激发负荷超声心动图检查"
    assert edges[0]["evidence"]==text


def test_grade_is_part_of_the_same_row():
    nodes = [dict(label="Disease",name="肥厚型心肌病")]
    edges = []
    quote = "通过CMR发现广泛LGE的患者，可以考虑植入ICD[204-205]\tⅡb\tB"
    supplement_graph(nodes,edges,[dict(content="其他推荐\tⅠ\tA\n"+quote+"\n下一行")],
                     ["TREATMENT_MANAGEMENT"],["DISEASE_HAS_TREATMENT_MANAGEMENT"],"肥厚型心肌病指南")
    assert [e["evidence"] for e in edges] == [quote]


def test_figure3_footnote_formula_and_nitrate_supplement():
    nodes = [dict(label="Disease", name="肥厚型心肌病")]
    edges = []
    fig3 = (
        "[版面关系待复核] 图3 国际上不同的HCM 危险分层模型\n"
        "注：预后指数=0.159 398 58 x 最大左心室壁厚度 (mm) - 0.002 942 71 x 最大左心室壁厚度2 (mm2) "
        "+ 0.025 908 2 x 最大左心房内径 (mm) + 0.004 461 31 x LVOTG (mmHg) + 0.458 308 2 x SCD 家族史 "
        "+ 0.826 391 95 x NSVT + 0.716 503 61 x 不明原因的晕厥 - 0.017 999 34 x 年龄 ( 岁)；"
    )
    nitrate = "某些药物，如利尿剂、硝酸甘油和血管扩张性药物会增加LVOTG，加重左心室流出道梗阻。"
    supplement_graph(
        nodes,
        edges,
        [
            dict(content=fig3, metadata={"extraction_eligible": False}),
            dict(content=nitrate, metadata={"extraction_eligible": True}),
        ],
        ["AssessmentScale", "Drug"],
        ["DISEASE_HAS_EVALUATION_FORM", "DISEASE_HAS_CONTRAINDICATED_DRUG"],
        "中国成人肥厚型心肌病诊断与治疗指南2023",
    )
    targets = {e["end"]: e["type"] for e in edges}
    assert targets["HCM Risk-SCD预后指数"] == "DISEASE_HAS_EVALUATION_FORM"
    assert targets["硝酸甘油"] == "DISEASE_HAS_CONTRAINDICATED_DRUG"


def test_g04_to_g07_without_unattested_entry_cutoffs():
    # G04/G05/G06/G07 now align with guideline criteria without unattested 12/13/15 mm cutoffs
    assert evaluate_single_golden_rule(
        "HCM-G04",
        {"age_years": 60, "max_lv_wall_thickness_mm": 11.5, "ecg_limb_low_voltage_or_mismatch": True},
    )["status"] == "HIT"
    assert evaluate_single_golden_rule(
        "HCM-G05",
        {"sex": "female", "max_lv_wall_thickness_mm": 11.5, "short_pr_without_preexcitation": True},
    )["status"] == "HIT"
    assert evaluate_single_golden_rule(
        "HCM-G06",
        {"young_population_confirmed": True, "max_lv_wall_thickness_mm": 14.0, "ventricular_preexcitation_wpw": True},
    )["status"] == "HIT"
    assert evaluate_single_golden_rule(
        "HCM-G07",
        {"age_years": 50, "max_lv_wall_thickness_mm": 12.5, "long_standing_hypertension": True, "symmetric_lvh_ivs_free_wall_lt_1_3": True},
    )["status"] == "HIT"
    assert evaluate_single_golden_rule(
        "HCM-G07",
        {"age_years": 50, "max_lv_wall_thickness_mm": 15.5, "long_standing_hypertension": True, "symmetric_lvh_ivs_free_wall_lt_1_3": True},
    )["status"] == "NO_MATCH"
