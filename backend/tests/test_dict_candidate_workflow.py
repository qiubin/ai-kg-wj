import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.dict_candidates import router
from app.api.dict import router as dictionary_router
from app.db.database import Database, get_db, utc_now
from app.services import dict_candidate_publication as publication, dict_candidates, dict_mirror
from app.services.dict_matcher import DictMatcher


def seed_document(db):
    now = utc_now()
    with db.connect() as conn:
        conn.execute("INSERT INTO documents(id,filename,title,status,file_path,created_at,updated_at) "
                     "VALUES ('doc','source','指南','parsed','',?,?)", (now, now))
        conn.execute("INSERT INTO chunks(id,doc_id,doc_title,content,page_no,section_title,chunk_index,metadata_json,created_at) "
                     "VALUES ('chunk','doc','指南','检查使用枸橼酸血浆。血清检测记为别写甲。',2,'检验',0,'{}',?)", (now,))


def seed_terms(db, category, *terms):
    with db.connect() as conn:
        dict_mirror.update_mirror(conn, category, [dict(business_id=i, code=c, term=n, aliases=[], metadata=m)
                                                  for i, c, n, m in terms], partial=False)


def make_client(db):
    app = FastAPI()
    app.include_router(dictionary_router)
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app)


def test_candidate_dedup_verbatim_sources_and_job_filters(tmp_path):
    db = Database(tmp_path / "test.db")
    seed_document(db)
    mentions = [dict(label="LabSample", name="枸橼酸血浆", candidate_category="lab_sample", evidence="检查使用枸橼酸血浆。"),
                dict(label="LabSample", name="脑脊液", candidate_category="lab_sample", evidence="模型编造的句子")]
    assert dict_candidates.collect_document(db, "doc", nodes=mentions, job_id="job1") == 1
    assert dict_candidates.collect_document(db, "doc", nodes=mentions, job_id="job2") == 1
    client = make_client(db)
    for job in ("job1", "job2"):
        response = client.get("/dict/candidates", params={"job_id": job}).json()
        assert response["total"] == 1
        candidate = response["items"][0]
        assert candidate["source_count"] == 1
    assert client.get(f"/dict/candidates/{candidate['id']}/sources").json()["items"][0]["page_no"] == 2
    assert client.post("/dict/candidates", json={"doc_id": "doc", "category": "term_class", "raw": "虚构术语",
                                                 "quote": "虚构术语不在原文"}).status_code == 422


def test_approved_alias_publishes_and_changes_future_matching(tmp_path):
    db = Database(tmp_path / "test.db")
    seed_document(db)
    seed_terms(db, "lab_subitem", ("TERM1", "TEST1", "指标甲", {}))
    nodes = [{"label": "LabBasis", "name": "指标甲", "dict_term_code": "TEST1",
              "evidence_json": json.dumps({"aliases": ["别写甲"], "mention": {"quote": "血清检测记为别写甲。"}})}]
    assert dict_candidates.collect_document(db, "doc", nodes=nodes) == 1
    client = make_client(db)
    item = client.get("/dict/candidates").json()["items"][0]
    target = f"/dict/candidates/{item['id']}"
    assert item["kind"] == "alias"
    assert client.post(f"{target}/publish").status_code == 409
    review = client.post(f"{target}/review", json={"action": "alias_local", "reviewer": "reviewer", "target_id": "TERM1"})
    assert review.json()["publish_status"] == "queued"
    for _ in range(2):
        assert client.post(f"{target}/publish").json()["publish_status"] == "published"
    match = DictMatcher(db).match_nodes([{"id": "match", "label": "LabBasis", "name": "别写甲"}], "")
    assert match["match"].term_code == "TEST1"


def test_identity_collision_and_specimen_resolution(tmp_path):
    db = Database(tmp_path / "test.db")
    seed_terms(db, "lab_sample", ("S1", "SER", "血清", {}), ("S2", "PLS", "血浆", {}))
    seed_terms(db, "lab_subitem", ("ID1", "A", "指标甲", {"contexts": [{"sample_id": "S1"}]}),
               ("ID2", "B", "指标甲", {"contexts": [{"sample_id": "S2"}]}))
    matcher = DictMatcher(db)
    key = "LabBasis|指标甲"
    nodes = [{"id": key, "label": "LabBasis", "name": "指标甲"}]
    matches = matcher.match_nodes(nodes, "血清检测指标甲。")
    assert matches[key].conflict and not matches[key].matched
    samples = dict_candidates.load_sample_terms(db)
    dict_candidates.resolve_lab_matches(db, matches, {("LabBasis", "指标甲"): {"evidence": "血清检测指标甲。"}},
                                       samples, "血清检测指标甲。")
    assert matches[key].term_code == "A"
    assert dict_candidates.sample_for_quote(samples, "分别检查血浆与血清") is None


def test_unique_standard_name_wins_over_subtype_alias_and_reconciles_pending_candidate(tmp_path):
    db = Database(tmp_path / "test.db")
    seed_document(db)
    standard = "急性心肌梗死"
    with db.connect() as conn:
        conn.execute("UPDATE chunks SET content=?", (f"诊断为{standard}。",))
        dict_mirror.update_mirror(conn, "disease", [
            dict(business_id="generic", code="I21.900", term=standard, aliases=[], metadata={}),
            dict(business_id="subtype", code="I21.300x004", term="急性ST段抬高型心肌梗死", aliases=[standard], metadata={}),
        ], partial=False)
        for table, key in (("kg_nodes", "id"), ("kg_node_sources", "node_id")):
            conn.execute(f"CREATE TABLE {table} ({key} TEXT, doc_id TEXT, label TEXT, name TEXT, "
                         "status TEXT, dict_term_code TEXT, evidence_json TEXT)")
            conn.execute(f"INSERT INTO {table} VALUES ('node','doc','Disease',?,'active','I21.900','{{}}')", (standard,))
        dict_candidates.ensure_tables(conn)
        candidate_id = dict_candidates.add_candidate(conn, "disease", "ambiguous", standard,
                                                     dict(doc_id="doc", quote=standard, node_id="node"))

    match = DictMatcher(db).match_nodes([{"id": "node", "label": "Disease", "name": standard}], "")["node"]
    assert match.term_code == "I21.900" and not match.conflict
    assert dict_candidates.collect_document(db, "doc") == 0
    with db.connect() as conn:
        assert conn.execute("SELECT review_status FROM dict_candidates WHERE id=?", (candidate_id,)).fetchone()[0] == "resolved"
        conn.execute("UPDATE kg_nodes SET dict_term_code='I21.300x004'")
        conn.execute("UPDATE kg_node_sources SET dict_term_code='I21.300x004'")
    assert dict_candidates.collect_document(db, "doc") == 1
    with db.connect() as conn:
        candidate = dict_candidates.candidate_view(conn.execute("SELECT * FROM dict_candidates WHERE id=?", (candidate_id,)).fetchone())
        assert candidate["review_status"] == "pending"
        assert {option["code"] for option in candidate["options"]} == {"I21.900", "I21.300x004"}


def test_business_write_is_reconciled_before_retried_mirror_refresh(tmp_path, monkeypatch):
    db = Database(tmp_path / "test.db")
    seed_document(db)
    client = make_client(db)
    created = client.post("/dict/candidates", json={"doc_id": "doc", "category": "lab_sample", "raw": "枸橼酸血浆",
                                                    "quote": "检查使用枸橼酸血浆。"}).json()
    candidate_id = created["id"]
    publication.review(db, candidate_id, {"action": "create_business", "new_code": "S001"}, "reviewer")
    calls = []

    class Oracle:
        def cursor(self):
            return self

        def close(self):
            pass

    monkeypatch.setattr(publication, "config_from_mapping", lambda _: None)
    monkeypatch.setattr(publication, "oracle_connect", lambda _: Oracle())
    monkeypatch.setattr(publication, "get_settings", lambda: SimpleNamespace(
        cdss_dict_api_url="http://cdss", cdss_dict_api_token="", cdss_term_center_refresh_url=""))
    monkeypatch.setattr(publication, "_new_business", lambda *_: calls.append("write") or
                        {"business_id": "B1", "code": "S001", "dict_code": "KNOWLEDGE_LAB_SAMPLE"})

    def interrupted_import(_):
        raise ValueError("mirror unavailable")

    failed = publication.publish(db, candidate_id, import_source=interrupted_import)
    assert failed["review_status"] == "approved" and failed["publish_status"] == "failed"
    assert failed["result"]["business_id"] == "B1"
    published = publication.publish(db, candidate_id, import_source=lambda _: calls.append("import"))
    assert published["publish_status"] == "published"
    assert calls == ["write", "import"]


def test_clinical_class_filter_and_existing_icd_mapping(tmp_path):
    db = Database(tmp_path / "test.db")
    seed_terms(db, "term_class", ("root", "R", "根分类", {}), ("child", "C", "子分类", {"parent_id": "root"}))
    seed_terms(db, "clinical_term", ("T1", "T001", "病名别写", {"class_id": "child", "icd10_ids": ["ICD1"]}))
    seed_terms(db, "disease", ("ICD1", "E00", "标准病名", {}))
    client = make_client(db)
    terms = client.get("/dict/terms", params={"category": "clinical_term", "class_id": "root"}).json()
    assert terms["total"] == 1 and terms["items"][0]["metadata"]["class_name"] == "子分类"
    match = DictMatcher(db).match_nodes([{"id": "match", "label": "Disease", "name": "病名别写"}], "")
    assert match["match"].term_code == "E00" and match["match"].business_id == "ICD1"


def test_new_business_specimen_uses_cdss_save_and_oracle_readback(monkeypatch):
    written: list[dict] = []

    class Cursor:
        def execute(self, sql, params):
            assert "ZYCDSS.K_LAB_SAMPLE_DICT" in sql and "VALID_FLAG=1" in sql
            assert params == {"name": "枸橼酸血浆"}

        def fetchmany(self, size):
            return [("B1", "S001")] if written else []

    def post(path, fields):
        assert path == "/knowledge-dict/lab-sample/save"
        written.append(fields)

    monkeypatch.setattr(publication, "_business_post", post)
    for _ in range(2):
        result = publication._new_business(Cursor(), "lab_sample", {"name": "枸橼酸血浆", "new_code": "S001"})
        assert result == {"business_id": "B1", "code": "S001", "dict_code": "KNOWLEDGE_LAB_SAMPLE"}
    assert written == [{"validFlag": "1", "name": "枸橼酸血浆", "code": "S001"}]


def test_transaction_scoped_collection_uses_only_explicit_nodes(tmp_path):
    """未入图节点被清除前，在事务内把名称落成候选；已落库的节点这一遍不重复收集。"""
    from app.services import dict_bindings

    db = Database(tmp_path / "test.db")
    seed_document(db)
    dict_bindings.ensure_table(db)
    seed_terms(db, "disease", ("D1", "I21.900", "急性心肌梗死", {}))
    with db.connect() as conn:
        conn.execute("UPDATE chunks SET content=?", ("诊断为别写病名。库里已有点。",))
        for table, key in (("kg_nodes", "id"), ("kg_node_sources", "node_id")):
            conn.execute(f"CREATE TABLE {table} ({key} TEXT, doc_id TEXT, label TEXT, name TEXT, "
                         "status TEXT, dict_term_code TEXT, evidence_json TEXT)")
            conn.execute(f"INSERT INTO {table} VALUES ('persisted','doc','Disease','库里已有点','pending','','{{}}')")
        dict_candidates.ensure_tables(conn)
        detached = [dict(id="detached", label="Disease", name="别写病名", dict_term_code="", evidence="诊断为别写病名。")]
        assert dict_candidates.collect_document(db, "doc", nodes=detached, conn=conn, include_persisted=False) == 1
    with db.connect() as conn:
        rows = [dict_candidates.candidate_view(r) for r in conn.execute("SELECT * FROM dict_candidates")]
        sources = [r[0] for r in conn.execute("SELECT node_id FROM dict_candidate_sources")]
    assert [(r["raw"], r["kind"], r["review_status"]) for r in rows] == [("别写病名", "missing", "pending")]
    assert sources == ["detached"]
    # 默认路径会并入已落库节点
    assert dict_candidates.collect_document(db, "doc") == 1
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM dict_candidates").fetchone()[0] == 2


def test_document_delete_removes_orphan_candidates(tmp_path):
    """删文档时候选的出处一起没了：没审过、没发布过的候选清掉，审过的留作记录。"""
    from app.core.config import Settings
    from app.services.knowledge_center_service import KnowledgeCenterService

    db = Database(tmp_path / "test.db")
    seed_document(db)
    kc = KnowledgeCenterService(db, Settings(sqlite_path=db.path, data_dir=tmp_path,
                                            upload_dir=tmp_path / "uploads", parsed_dir=tmp_path / "parsed"))
    with db.connect() as conn:
        dict_candidates.ensure_tables(conn)
        dict_candidates.add_candidate(conn, "disease", "missing", "有出处的候选", dict(doc_id="doc", quote="有出处的候选"))
        orphan = dict_candidates.add_candidate(conn, "disease", "missing", "无出处的候选", dict(doc_id="doc", quote="x"))
        reviewed = dict_candidates.add_candidate(conn, "disease", "missing", "审过的候选", dict(doc_id="doc", quote="y"))
        conn.execute("DELETE FROM dict_candidate_sources WHERE candidate_id IN (?, ?)", (orphan, reviewed))
        conn.execute("UPDATE dict_candidates SET review_status='approved' WHERE id=?", (reviewed,))

    stats = kc.delete_document_cascade("doc")

    assert stats["deleted_dict_candidates"] == 2
    with db.connect() as conn:
        remaining = {r[0] for r in conn.execute("SELECT raw FROM dict_candidates")}
    assert remaining == {"审过的候选"}


def test_suggested_longer_terms_become_suggest_candidates(tmp_path):
    """匹配器只提示不挂码的名称：相近词条作为「相近建议」进入候选，不能默认当绑定。"""
    from app.services import dict_bindings

    db = Database(tmp_path / "test.db")
    seed_document(db)
    dict_bindings.ensure_table(db)
    seed_terms(db, "disease", ("D1", "I61.801", "间脑出血", {}))
    with db.connect() as conn:
        conn.execute("UPDATE chunks SET content=?", ("影像提示脑出血。",))
        dict_candidates.ensure_tables(conn)
        node = dict(
            id="n1", label="Disease", name="脑出血", dict_term_code="",
            evidence={"mention": {"quote": "影像提示脑出血。"},
                      "dictionary_suggestions": [{"code": "I61.801", "term": "间脑出血",
                                                  "business_id": "D1", "dict_code": "ICD10_DICT"}]},
        )
        assert dict_candidates.collect_document(db, "doc", nodes=[node], conn=conn) == 1
        row = dict_candidates.candidate_view(conn.execute("SELECT * FROM dict_candidates").fetchone())
    assert row["kind"] == "suggest"
    assert [option["term"] for option in row["options"]] == ["间脑出血"]
    assert row["options"][0]["suggested"] is True


def test_published_bind_is_reused_for_any_document(tmp_path):
    """人定过「某写法 = 某编码」之后，别的文档里同类别同写法的无码节点直接挂上这个码。"""
    from app.services import dict_bindings
    from app.services.dict_matcher import DictMatch

    db = Database(tmp_path / "test.db")
    seed_document(db)
    dict_bindings.ensure_table(db)
    seed_terms(db, "disease", ("D1", "I61.801", "间脑出血", {}))
    with db.connect() as conn:
        dict_candidates.ensure_tables(conn)
        cand = dict_candidates.add_candidate(conn, "disease", "missing", "脑出血", dict(doc_id="doc", quote="脑出血"))
        conn.execute(
            "UPDATE dict_candidates SET review_status='approved', publish_status='published', decision_json=? "
            "WHERE id=?",
            (json.dumps({"action": "bind", "target_code": "I61.801", "target_id": "D1"}), cand),
        )
    matches = {"Disease|脑出血": DictMatch(name="脑出血")}
    dict_candidates.reuse_reviewed_matches(db, "another-doc", matches, {}, [])
    assert matches["Disease|脑出血"].matched
    assert matches["Disease|脑出血"].term_code == "I61.801"


def test_publish_rematch_recodes_active_nodes_and_releases_basis_gate(tmp_path):
    """发布候选后，已入图的无码节点也回写编码；原先只因为缺码卡在待审的节点和依据边一并放行。"""
    from app.core.config import Settings
    from app.services import dict_bindings, dict_candidate_publication, dict_mirror
    from app.services.knowledge_center_service import KnowledgeCenterService

    db = Database(tmp_path / "test.db")
    kc = KnowledgeCenterService(db, Settings(sqlite_path=db.path, data_dir=tmp_path,
                                            upload_dir=tmp_path / "uploads", parsed_dir=tmp_path / "parsed"))
    dict_bindings.ensure_table(db)
    seed_document(db)
    with db.connect() as conn:
        dict_mirror.update_mirror(conn, "exam_basis", [
            dict(business_id="ST", code="ST段抬高", term="ST段抬高", aliases=[], metadata={}),
        ], partial=False)
        dict_candidates.ensure_tables(conn)
        now = utc_now()
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, created_at, updated_at) "
            "VALUES ('n_d', 'doc', 'Disease', '急性心肌梗死', 'I21.0', '{}', 'active', ?, ?)", (now, now),
        )
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, quality_flags, "
            "created_at, updated_at) VALUES ('n_e', 'doc', 'ExamBasis', 'ST段抬高', '', '{}', 'pending', ?, ?, ?)",
            (json.dumps(["basis_no_dict_code"]), now, now),
        )
        conn.execute(
            "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
            "relation_type, relation_name, properties_json, status, quality_flags, created_at, updated_at) "
            "VALUES ('r_e', 'doc', 'n_d', '急性心肌梗死', 'n_e', 'ST段抬高', 'DISEASE_HAS_EXAM_BASIS', '检查依据', "
            "'{}', 'pending', ?, ?, ?)", (json.dumps(["basis_endpoint_no_code"]), now, now),
        )
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, created_at, updated_at) "
            "VALUES ('n_c', 'doc', 'ExamBasis', '另一个所见', '', '{}', 'active', ?, ?)", (now, now),
        )
        cand = dict_candidates.add_candidate(
            conn, "exam_basis", "missing", "ST段抬高", dict(doc_id="doc", quote="ST段抬高", node_id="n_e"),
        )
        other = dict_candidates.add_candidate(
            conn, "exam_basis", "missing", "另一个所见", dict(doc_id="doc", quote="x", node_id="n_c"),
        )
        result = dict_candidate_publication._rematch_sources(
            conn, {"id": cand}, "ST段抬高", "EXAM_BASIS", "ST", db=db,
        )
        # 已入图的无码节点也回写
        result_other = dict_candidate_publication._rematch_sources(
            conn, {"id": other}, "另一个所见", "EXAM_BASIS", "", db=db,
        )
    assert result["updated_nodes"] == 1
    assert (result["released_nodes"], result["released_relationships"]) == (1, 1)
    assert result_other["updated_nodes"] == 1
    with db.connect() as conn:
        node = dict(conn.execute(
            "SELECT status, dict_term_code, quality_flags, reviewed_by FROM kg_nodes WHERE id='n_e'",
        ).fetchone())
        rel = dict(conn.execute("SELECT status, quality_flags FROM kg_relationships WHERE id='r_e'").fetchone())
        coded = dict(conn.execute("SELECT status, dict_term_code FROM kg_nodes WHERE id='n_c'").fetchone())
    assert (node["status"], node["dict_term_code"]) == ("active", "ST段抬高")
    assert node["quality_flags"] == "[]" and node["reviewed_by"] == "human"
    assert (rel["status"], rel["quality_flags"]) == ("active", "[]")
    assert (coded["status"], coded["dict_term_code"]) == ("active", "另一个所见")


def _seed_candidates(db, *rows):
    """rows: (category, raw, kind)；返回 {raw: id}。"""
    seed_document(db)
    with db.connect() as conn:
        dict_candidates.ensure_tables(conn)
        return {raw: dict_candidates.add_candidate(conn, category, kind, raw, dict(doc_id="doc", quote=raw))
                for category, raw, kind in rows}


def _candidate_row(db, candidate_id):
    with db.connect() as conn:
        return dict(conn.execute("SELECT review_status,publish_status,decision_json FROM dict_candidates WHERE id=?",
                                 (candidate_id,)).fetchone())


def test_review_batch_reports_each_candidate_and_keeps_single_validations(tmp_path):
    """批量审核逐条沿用单条校验：合法的那条通过，非法的那条带着原因失败，互不影响。"""
    db = Database(tmp_path / "test.db")
    seed_terms(db, "exam_basis", ("ST", "ST段抬高", "ST段抬高", {}))
    ids = _seed_candidates(db, ("exam_basis", "新出现象", "missing"), ("disease", "脑出血", "missing"),
                           ("exam_basis", "缺编码", "missing"))
    client = make_client(db)

    response = client.post("/dict/candidates/review-batch", json={
        "ids": [ids["新出现象"], ids["脑出血"], "不存在"], "action": "create_local",
        "reviewer": "reviewer", "codes": {ids["新出现象"]: "NEW1"},
    })

    assert response.status_code == 200
    body = response.json()
    assert (body["ok"], body["failed"]) == (1, 2)
    assert body["results"][0] == {"id": ids["新出现象"], "ok": True}
    assert body["results"][1]["ok"] is False and body["results"][1]["error"] == "此类词条由业务字典维护"
    assert body["results"][2]["error"] == "找不到候选"
    approved = _candidate_row(db, ids["新出现象"])
    assert (approved["review_status"], approved["publish_status"]) == ("approved", "queued")
    assert json.loads(approved["decision_json"])["new_code"] == "NEW1"
    assert _candidate_row(db, ids["脑出血"])["review_status"] == "pending"
    # 批量和单条一样拦住不合规的请求
    assert client.post("/dict/candidates/review-batch", json={"ids": [], "action": "reject", "reviewer": "r"}).status_code == 422
    assert client.post("/dict/candidates/review-batch", json={
        "ids": [ids["缺编码"]], "action": "create_local", "reviewer": "r",
    }).json()["results"][0]["error"] == "请填写正式编码"


def test_publish_batch_only_publishes_approved_candidates(tmp_path):
    """批量发布只动已审核通过的；没审过、已驳回的标失败并写原因，状态不变。"""
    db = Database(tmp_path / "test.db")
    seed_terms(db, "exam_basis", ("ST", "ST段抬高", "ST段抬高", {}))
    ids = _seed_candidates(db, ("exam_basis", "新出现象", "missing"), ("exam_basis", "没审的", "missing"),
                           ("exam_basis", "被驳回", "missing"))
    client = make_client(db)
    reviewed = {**ids, "不存在": "不存在"}
    assert client.post("/dict/candidates/review-batch", json={
        "ids": [ids["新出现象"], ids["被驳回"]], "action": "create_local", "reviewer": "reviewer",
        "codes": {ids["新出现象"]: "NEW1"},
    }).json()["failed"] == 1
    assert client.post(f"/dict/candidates/{ids['被驳回']}/review",
                       json={"action": "reject", "reviewer": "reviewer"}).status_code == 200

    response = client.post("/dict/candidates/publish-batch",
                           json={"ids": [ids["新出现象"], ids["没审的"], ids["被驳回"], "不存在"]})

    assert response.status_code == 200
    body = response.json()
    assert (body["ok"], body["failed"]) == (1, 3)
    assert body["results"][0]["ok"] is True
    assert body["results"][1]["error"] == "尚未审核通过，请先审核"
    assert body["results"][2]["error"] == "尚未审核通过，请先审核"
    assert body["results"][3]["error"] == "找不到候选"
    assert _candidate_row(db, ids["新出现象"])["publish_status"] == "published"
    assert _candidate_row(db, ids["没审的"])["review_status"] == "pending"
    assert _candidate_row(db, ids["被驳回"])["publish_status"] == "none"
    # 已发布的再发一次标失败，不重复发布
    again = client.post("/dict/candidates/publish-batch", json={"ids": [ids["新出现象"]]}).json()
    assert (again["ok"], again["failed"]) == (0, 1)
    assert again["results"][0]["error"] == "已发布，无需重复发布"


def test_batch_endpoints_reject_empty_and_oversized_batches(tmp_path):
    db = Database(tmp_path / "test.db")
    client = make_client(db)
    review = {"action": "maintenance", "reviewer": "r"}
    assert client.post("/dict/candidates/review-batch", json={**review, "ids": []}).status_code == 422
    assert client.post("/dict/candidates/review-batch", json={**review, "ids": [f"id{i}" for i in range(201)]}).status_code == 422
    assert client.post("/dict/candidates/publish-batch", json={"ids": []}).status_code == 422
    assert client.post("/dict/candidates/publish-batch", json={"ids": [f"id{i}" for i in range(51)]}).status_code == 422
    assert client.post("/dict/candidates/review-batch", json={**review, "ids": ["不存在"]}).status_code == 200


def test_suggestion_only_candidate_never_defaults_to_bind(tmp_path):
    """字典里只有更长词条时（超声心动图 → 负荷超声心动图），候选是相近建议而不是待绑定。"""
    db = Database(tmp_path / "test.db")
    seed_document(db)
    seed_terms(db, "exam", ("E1", "E121006", "负荷超声心动图", {}))
    with db.connect() as conn:
        conn.execute("UPDATE chunks SET content=?", ("建议接受负荷超声心动图检查。",))
    nodes = [{
        "label": "Check", "name": "超声心动图",
        "evidence_json": json.dumps({
            "mention": {"quote": "建议接受负荷超声心动图检查。"},
            "dictionary_suggestions": [{"business_id": "E1", "code": "E121006", "term": "负荷超声心动图"}],
        }),
    }]
    assert dict_candidates.collect_document(db, "doc", nodes=nodes) == 1
    client = make_client(db)
    item = client.get("/dict/candidates").json()["items"][0]
    assert item["kind"] == "suggest"
    assert item["dict_code"] == "KNOWLEDGE_EXAM"
    assert item["can_create_business"] is True
    assert item["business_class_required"] is True
    assert item["business_class_label"] == "检查类别"
    assert item["options"] == [{"business_id": "E1", "code": "E121006", "term": "负荷超声心动图",
                                "metadata": {}, "suggested": True}]
    # 不显式指定目标时不能把建议直接当绑定发布
    review = client.post(f"/dict/candidates/{item['id']}/review",
                         json={"action": "bind", "reviewer": "reviewer"})
    assert review.status_code == 409
    approved = client.post(f"/dict/candidates/{item['id']}/review", json={
        "action": "bind", "reviewer": "reviewer", "target_code": "E121006",
    })
    assert approved.status_code == 200 and approved.json()["publish_status"] == "queued"


def test_candidate_kind_migrates_between_bind_and_suggest_without_duplicate(tmp_path):
    db = Database(tmp_path / "test.db")
    seed_document(db)
    evidence = {"doc_id": "doc", "quote": "枸橼酸血浆", "page_no": 2}
    with db.connect() as conn:
        dict_candidates.ensure_tables(conn)
        first = dict_candidates.add_candidate(conn, "exam", "bind", "超声心动图", evidence,
                                              options=[{"code": "E1", "term": "负荷超声心动图"}])
        second = dict_candidates.add_candidate(conn, "exam", "suggest", "超声心动图", evidence,
                                               options=[{"code": "E1", "term": "负荷超声心动图", "suggested": True}])
        assert second == first
        rows = conn.execute("SELECT kind FROM dict_candidates WHERE normalized='超声心动图'").fetchall()
        assert [row[0] for row in rows] == ["suggest"]


def test_list_candidates_filters_by_publish_status(tmp_path):
    db = Database(tmp_path / "test.db")
    seed_terms(db, "exam_basis", ("ST", "ST段抬高", "ST段抬高", {}))
    ids = _seed_candidates(db, ("exam_basis", "新出现象", "missing"), ("exam_basis", "另一个", "missing"))
    client = make_client(db)
    assert client.post("/dict/candidates/review-batch", json={
        "ids": [ids["新出现象"]], "action": "create_local", "reviewer": "reviewer", "codes": {ids["新出现象"]: "NEW1"},
    }).json()["ok"] == 1
    assert client.post(f"/dict/candidates/{ids['另一个']}/review",
                       json={"action": "maintenance", "reviewer": "reviewer"}).status_code == 200
    queued = client.get("/dict/candidates", params={"status": "", "publish_status": "queued"}).json()
    assert [item["raw"] for item in queued["items"]] == ["新出现象"]
    maintained = client.get("/dict/candidates", params={"status": "", "publish_status": "maintenance"}).json()
    assert [item["raw"] for item in maintained["items"]] == ["另一个"]


def test_merged_state_filter_and_candidate_delete(tmp_path):
    db = Database(tmp_path / "test.db")
    seed_terms(db, "exam_basis", ("ST", "ST段抬高", "ST段抬高", {}))
    ids = _seed_candidates(db, ("exam_basis", "待审的", "missing"), ("exam_basis", "待发布的", "missing"),
                           ("exam_basis", "转业务的", "missing"), ("exam_basis", "驳回的", "missing"))
    client = make_client(db)
    assert client.post(f"/dict/candidates/{ids['待发布的']}/review", json={
        "action": "create_local", "reviewer": "r", "new_code": "NEW1",
    }).json()["publish_status"] == "queued"
    assert client.post(f"/dict/candidates/{ids['转业务的']}/review", json={
        "action": "maintenance", "reviewer": "r",
    }).json()["publish_status"] == "maintenance"
    assert client.post(f"/dict/candidates/{ids['驳回的']}/review", json={
        "action": "reject", "reviewer": "r",
    }).json()["review_status"] == "rejected"

    def raws(state):
        return sorted(item["raw"] for item in client.get(
            "/dict/candidates", params={"status": "", "state": state}).json()["items"])

    assert raws("pending") == ["待审的"]
    assert raws("approved") == ["待发布的"]
    assert raws("maintenance") == ["转业务的"]
    assert raws("rejected") == ["驳回的"]
    assert client.delete(f"/dict/candidates/{ids['待审的']}").status_code == 200
    assert client.delete(f"/dict/candidates/{ids['待审的']}").status_code == 404
    with db.connect() as conn:
        conn.execute("UPDATE dict_candidates SET publish_status='published' WHERE id=?", (ids["待发布的"],))
    assert client.delete(f"/dict/candidates/{ids['待发布的']}").status_code == 409


def test_create_business_requires_business_class_and_generates_code(tmp_path, monkeypatch):
    db = Database(tmp_path / "test.db")
    ids = _seed_candidates(db, ("exam", "连续波多普勒", "missing"))
    client = make_client(db)
    target = f"/dict/candidates/{ids['连续波多普勒']}"
    missing_class = client.post(f"{target}/review", json={
        "action": "create_business", "reviewer": "r", "name": "连续波多普勒",
    })
    assert missing_class.status_code == 409 and "检查类别" in missing_class.json()["detail"]
    approved = client.post(f"{target}/review", json={
        "action": "create_business", "reviewer": "r", "name": "连续波多普勒", "class_id": "E020",
    })
    assert approved.status_code == 200 and approved.json()["publish_status"] == "queued"

    written: list[dict] = []

    class Cursor:
        def execute(self, sql, params):
            assert "K_EXAM_ITEM_DICT" in sql and "EXAM_CLASS = :class_id" in sql
            assert params == {"name": "连续波多普勒", "class_id": "E020"}

        def fetchmany(self, size):
            return [("B1", "E300001")] if written else []

    def post(path, fields):
        assert path == "/knowledge-dict/exam/save"
        written.append(fields)

    monkeypatch.setattr(publication, "_business_post", post)
    result = publication._new_business(Cursor(), "exam", {
        "name": "连续波多普勒", "class_id": "E020",
    })
    assert result == {"business_id": "B1", "code": "E300001", "dict_code": "KNOWLEDGE_EXAM"}
    assert written == [{"validFlag": "1", "name": "连续波多普勒", "examClass": "E020"}]


def test_business_class_options_endpoint(tmp_path, monkeypatch):
    db = Database(tmp_path / "test.db")
    client = make_client(db)
    monkeypatch.setattr(publication, "business_classes", lambda _db, category: [
        {"value": "E020", "label": "皮肤科检查"},
    ] if category == "exam" else [])
    response = client.get("/dict/candidates/business-classes", params={"category": "exam"})
    assert response.status_code == 200
    assert response.json()["items"] == [{"value": "E020", "label": "皮肤科检查"}]
    assert client.get("/dict/candidates/business-classes", params={"category": "disease"}).json()["items"] == []


def test_create_business_disease_uses_icd10_code(tmp_path, monkeypatch):
    db = Database(tmp_path / "test.db")
    ids = _seed_candidates(db, ("disease", "急性心肌梗死", "missing"))
    client = make_client(db)
    target = f"/dict/candidates/{ids['急性心肌梗死']}"
    assert client.post(f"{target}/review", json={
        "action": "create_business", "reviewer": "r", "name": "急性心肌梗死",
    }).status_code == 409
    assert client.post(f"{target}/review", json={
        "action": "create_business", "reviewer": "r", "name": "急性心肌梗死", "class_id": "I21",
    }).status_code == 409
    approved = client.post(f"{target}/review", json={
        "action": "create_business", "reviewer": "r", "name": "急性心肌梗死",
        "new_code": "I21.900", "class_id": "I21",
    })
    assert approved.status_code == 200 and approved.json()["publish_status"] == "queued"

    written: list[dict] = []

    class Cursor:
        def execute(self, sql, params):
            assert "K_ICD10_DICT" in sql and "NAME = :name" in sql and "CLASS_CODE = :class_id" in sql
            assert params == {"name": "急性心肌梗死", "class_id": "I21"}

        def fetchmany(self, size):
            return [("B1", "I21.900")] if written else []

    def post(path, fields):
        assert path == "/knowledge-dict/icd10/save-icd10"
        written.append(fields)

    monkeypatch.setattr(publication, "_business_post", post)
    result = publication._new_business(Cursor(), "disease", {
        "name": "急性心肌梗死", "new_code": "I21.900", "class_id": "I21",
    })
    assert result == {"business_id": "B1", "code": "I21.900", "dict_code": "ICD10_DICT"}
    assert written == [{"validFlag": "1", "name": "急性心肌梗死", "code": "I21.900", "classCode": "I21"}]


def test_direct_insert_generates_code_from_sequence():
    """CDSS 接口未配置时，直连 Oracle 按 P_SEQUENCE_DICT 生成编码并插入。"""
    config = json.dumps({"current": 300000, "min": 100000, "pre": 1, "step": 1, "format": "E{000000}"})
    calls = []

    class Cursor:
        def execute(self, sql, params):
            calls.append((sql, params))

        def fetchmany(self, size):
            return []

        def fetchone(self):
            return ("SEQ1", config)

    result = publication._direct_insert(Cursor(), "exam", {
        "name": "连续波多普勒", "class_id": "E020",
    })
    assert result["code"] == "E300000"
    assert result["dict_code"] == "KNOWLEDGE_EXAM"
    insert_sql, fields = calls[-1]
    assert "INSERT INTO ZYCDSS.K_EXAM_ITEM_DICT" in insert_sql
    assert fields["CODE"] == "E300000" and fields["EXAM_CLASS"] == "E020"
    assert fields["VALID_FLAG"] == 1 and fields["SOURCE"] == "知识库补充"


def test_create_business_procedure_requires_class_code_and_grade(tmp_path):
    db = Database(tmp_path / "test.db")
    ids = _seed_candidates(db, ("procedure", "室间隔减容术", "missing"))
    client = make_client(db)
    target = f"/dict/candidates/{ids['室间隔减容术']}"
    assert client.post(f"{target}/review", json={
        "action": "create_business", "reviewer": "r", "name": "室间隔减容术",
    }).status_code == 409
    approved = client.post(f"{target}/review", json={
        "action": "create_business", "reviewer": "r", "name": "室间隔减容术",
        "class_id": "0", "operation_grade": "2", "new_code": "37.3300",
    })
    assert approved.status_code == 200 and approved.json()["publish_status"] == "queued"
