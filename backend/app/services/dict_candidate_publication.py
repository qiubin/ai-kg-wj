"""Publish reviewed dictionary changes through CDSS, then reconcile the local mirror."""

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from app.core.config import get_settings
from app.db.database import utc_now
from app.db.oracle import config_from_mapping, connect as oracle_connect
from app.services import dict_candidates, dict_local_synonyms, dict_sources
from app.services.dict_matcher import _norm, invalidate_dict_matcher
from app.services.dict_synonyms import split_synonyms
from app.services.exam_basis_dict import ExamBasisDict
from app.services.sys_config_service import SysConfigService


BUSINESS_NEW = {
    "clinical_term": ("CLINICAL_TERM", "/term/save-term"),
    "term_class": ("CLINICAL_TERM_CLASS", "/term/save-term-class"),
    "lab_sample": ("KNOWLEDGE_LAB_SAMPLE", "/knowledge-dict/lab-sample/save"),
}


def _find_local(conn, category, business_id, code):
    if business_id:
        rows = conn.execute("SELECT * FROM nlp_lexicon_terms WHERE category=? AND business_id=?",
                            (category, business_id)).fetchall()
    elif code:
        rows = conn.execute("SELECT * FROM nlp_lexicon_terms WHERE category=? AND code=?",
                            (category, code)).fetchall()
    else:
        rows = []
    if len(rows) != 1:
        raise ValueError("请选择唯一有效的目标词条，可先刷新对应业务字典")
    return dict(rows[0])


def review(db, candidate_id, decision, reviewer):
    with db.connect() as conn:
        dict_candidates.ensure_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM dict_candidates WHERE id=?", (candidate_id,)).fetchone()
        if not row:
            raise KeyError(candidate_id)
        if row["review_status"] == "resolved":
            raise ValueError("现有编码已与唯一标准名一致，无需审核")
        if row["publish_status"] in {"publishing", "published", "failed"}:
            raise ValueError("发布尝试已开始，请从当前决定继续发布或对账")
        action = decision["action"]
        category = row["category"]
        if action in {"bind", "alias_local", "alias_business", "resolve_business"}:
            target = _find_local(conn, category, decision.get("target_id"), decision.get("target_code"))
            decision.update(target_id=target["business_id"], target_code=target["code"], target_term=target["term"])
        if action == "create_business" and category not in BUSINESS_NEW:
            raise ValueError("该标准主数据由业务字典维护，请选择交由业务维护")
        if action == "create_local" and category != "exam_basis":
            raise ValueError("此类词条由业务字典维护")
        if action == "create_business" and category == "clinical_term":
            category_row = _find_local(conn, "term_class", decision.get("class_id"), None)
            rule = json.loads(category_row["metadata_json"]).get("term_code_rule") or ""
            decision["term_code_rule"] = rule
            if not decision.get("new_code") and not rule:
                raise ValueError("该术语分类需要填写正式编码")
        if action == "create_business" and category == "term_class" and decision.get("class_id"):
            _find_local(conn, "term_class", decision["class_id"], None)
        if action in {"create_business", "create_local"}:
            decision["name"] = decision.get("name") or row["raw"]
            if category in {"lab_sample", "exam_basis"} and not decision.get("new_code"):
                raise ValueError("请填写正式编码")
        if action == "resolve_business" and row["publish_status"] != "maintenance":
            raise ValueError("只有待业务维护的候选才能执行业务回收")
        if action in {"alias_local", "alias_business"}:
            if not decision["target_code"]:
                raise ValueError("目标词条没有正式编码")
            if category != "clinical_term" or action == "alias_local":
                duplicates = conn.execute("SELECT COUNT(*) FROM nlp_lexicon_terms WHERE category=? AND code=?",
                                          (category, decision["target_code"])).fetchone()[0]
                if duplicates != 1:
                    raise ValueError("同一编码对应多个业务词条，请由业务字典维护归属")
            _check_alias(conn, category, row["raw"], decision["target_code"])
            if action == "alias_business" and category == "term_class":
                raise ValueError("术语分类通过分类维护流程更新")
        status = "rejected" if action == "reject" else "approved"
        publish_status = "maintenance" if action == "maintenance" else "none" if status == "rejected" else "queued"
        now = utc_now()
        conn.execute("UPDATE dict_candidates SET review_status=?, publish_status=?, decision_json=?, "
                     "reviewed_by=?, reviewed_at=?, updated_at=?, error='' WHERE id=?",
                     (status, publish_status, json.dumps(decision, ensure_ascii=False), reviewer, now, now, candidate_id))
        return dict_candidates.candidate_view(conn.execute("SELECT * FROM dict_candidates WHERE id=?", (candidate_id,)).fetchone())


def _check_alias(conn, category, alias, code):
    normalized = _norm(alias)
    if len(split_synonyms(alias)) != 1 or split_synonyms(alias)[0] != alias:
        raise ValueError("一个候选只能发布一个同义词")
    for row in conn.execute("SELECT code,term,synonyms_json FROM nlp_lexicon_terms WHERE category=?", (category,)):
        if row["code"] != code and any(_norm(name) == normalized for name in [row["term"], *json.loads(row["synonyms_json"])]):
            raise ValueError("该写法已指向同一字典中的其他编码")
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='dict_synonyms'").fetchone():
        if any(_norm(synonym) == normalized and target != code for synonym, target in conn.execute(
            "SELECT synonym,target_code FROM dict_synonyms WHERE category=? AND enabled=1", (category,),
        )):
            raise ValueError("该写法已指向同一字典中的其他编码")


def _business_post(path, fields):
    settings = get_settings()
    url = settings.cdss_dict_api_url.rstrip("/")
    if not url:
        raise ValueError("当前环境未配置 CDSS_DICT_API_URL")
    token = settings.cdss_dict_api_token
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    response = httpx.post(url + path, data=fields, headers=headers, timeout=15)
    response.raise_for_status()


def _read_unique(cur, sql, params):
    cur.execute(sql, params)
    rows = cur.fetchmany(2)
    if len(rows) > 1:
        raise ValueError("业务库有多条同名记录，无法自动确认本次发布")
    return rows[0] if rows else None


def _new_business(cur, category, decision):
    dict_code, path = BUSINESS_NEW[category]
    name, code = decision["name"], decision.get("new_code") or ""
    class_id = decision.get("class_id") or ""
    source = dict_sources.get_source(dict_code)
    fields = {"validFlag": "1"}
    match = f"{source.name_col} = :name"
    params = {"name": name}
    if category == "clinical_term":
        fields.update(termName=name, termCode=code, classId=class_id, termCodeRule=decision.get("term_code_rule", ""))
        match += " AND CLASS_ID = :class_id"
        params["class_id"] = class_id
    elif category == "term_class":
        fields.update(className=name, classCode=code, pid=class_id, termCodeRule=decision.get("term_code_rule", ""))
        match += " AND NVL(PID, ' ') = :class_id"
        params["class_id"] = class_id or " "
    else:
        fields.update(name=name, code=code)
    sql = f"SELECT ID,{source.code_col} FROM ZYCDSS.{source.table} WHERE VALID_FLAG=1 AND {match}"
    existing = _read_unique(cur, sql, params)
    if not existing:
        try:
            _business_post(path, fields)
        except httpx.HTTPError:
            existing = _read_unique(cur, sql, params)
            if not existing:
                raise
        existing = existing or _read_unique(cur, sql, params)
    if not existing:
        raise ValueError("业务库未查到生效词条，请核对 CDSS 保存结果")
    if code and str(existing[1] or "") != code:
        raise ValueError("业务库已有同名词条但编码不同，请核对")
    return {"business_id": str(existing[0]), "code": str(existing[1] or ""), "dict_code": dict_code}


def _publish_alias(cur, category, raw, decision):
    code, name = decision["target_code"], decision["target_term"]
    source = dict_sources.default_identity_for_category(category)
    if source:
        catalog = dict_sources.get_source(source["dict_code"])
        if isinstance(catalog, dict_sources.DictTableSource):
            target = _read_unique(cur, f"SELECT ID, {catalog.name_col} FROM ZYCDSS.{catalog.table} "
                                   f"WHERE VALID_FLAG=1 AND ID=:business_id AND {catalog.code_col}=:code",
                                  {"business_id": decision.get("target_id"), "code": code})
            if not target or str(target[1]) != name:
                raise ValueError("目标业务词条已变更，请刷新字典后重新确认")
    if category == "clinical_term":
        query = "SELECT ID,TERM_ID FROM ZYCDSS.K_TERM_SYNONYM WHERE SYNONYM_NAME=:name AND VALID_FLAG=1"
        row = _read_unique(cur, query, {"name": raw})
        if not row:
            _business_post("/term-synonym/save-term-synonym", {"termId": decision["target_id"], "synonymName": raw,
                                                              "validFlag": "1"})
            row = _read_unique(cur, query, {"name": raw})
        if not row or str(row[1]) != decision["target_id"]:
            raise ValueError("业务术语同义词未生效或已有其他归属")
        return dict(business_id=str(row[0]), code=code, dict_code="CLINICAL_TERM")
    dict_code = "EXAM_BASIS" if category == "exam_basis" else (source or {}).get("dict_code")
    if not dict_code:
        raise ValueError("目标字典没有业务同义词发布配置")
    word_key = code if category == "exam_basis" else name
    query = ("SELECT ID, WORD_VALUE, DICT_CODE FROM ZYCDSS.K_DICT_MAPPING_WORDS WHERE TYPE='SYNONYM_WORDS' "
             "AND VALID_FLAG=1 AND DICT_TYPE=:kind AND WORD_KEY=:word_key")
    params = {"kind": dict_code, "word_key": word_key}
    row = _read_unique(cur, query, params)
    if row and row[2] and str(row[2]) != code:
        raise ValueError("业务同义词记录的标准编码有冲突")
    aliases = split_synonyms(row[1]) if row else []
    if _norm(raw) not in {_norm(alias) for alias in aliases}:
        cur.execute("SELECT WORD_KEY,WORD_VALUE FROM ZYCDSS.K_DICT_MAPPING_WORDS WHERE TYPE='SYNONYM_WORDS' "
                    "AND VALID_FLAG=1 AND DICT_TYPE=:kind AND WORD_KEY<>:word_key", params)
        if any(_norm(raw) in {_norm(alias) for alias in split_synonyms(value)} for _, value in cur.fetchall()):
            raise ValueError("该别名在业务系统中已有其他归属")
        fields = dict(type="SYNONYM_WORDS", dictType=dict_code, wordKey=word_key, dictCode=code,
                      dictName=name, wordValue=",".join([*aliases, raw]), validFlag="1", isStart="1")
        if row:
            fields["id"] = str(row[0])
        _business_post("/dict-mapping/words/save", fields)
        row = _read_unique(cur, query, params)
    if not row or _norm(raw) not in {_norm(alias) for alias in split_synonyms(row[1])}:
        raise ValueError("业务同义词表未查到发布内容")
    return dict(business_id=str(row[0]), code=code, dict_code=dict_code)


def _rematch_sources(conn, candidate, code, dict_code, business_id, *, db=None):
    """把审核发布的编码回写到这个候选的来源节点（已入图的无码节点也回写）。

    节点原先只因为缺字典码被卡在待审的，补码后一并放行，依据边同理。
    """
    if not code or not dict_code:
        return {"updated_nodes": 0, "conflicts": []}
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "kg_nodes" not in tables:
        return {"updated_nodes": 0, "conflicts": []}
    changed, conflicts = 0, []
    identity = json.dumps({"code": code, "dict_code": dict_code, "business_id": business_id})
    now = utc_now()
    recoded: set[str] = set()
    nodes = conn.execute(
        "SELECT DISTINCT n.id, n.label, n.dict_term_code, n.status, n.quality_flags FROM kg_nodes n "
        "JOIN dict_candidate_sources s ON s.node_id = n.id "
        "WHERE s.candidate_id = ? AND n.status IN ('active', 'pending')",
        (candidate["id"],),
    ).fetchall()
    for node in nodes:
        if node["dict_term_code"] == code:
            continue
        if node["dict_term_code"] or conn.execute(
            "SELECT 1 FROM kg_nodes WHERE label=? AND dict_term_code=? AND id<>? AND status<>'rejected'",
            (node["label"], code, node["id"]),
        ).fetchone():
            conflicts.append(node["id"])
            continue
        conn.execute(
            "UPDATE kg_nodes SET dict_term_code=?, dict_code=?, updated_at=?, "
            "evidence_json=json_set(CASE WHEN json_valid(evidence_json) THEN evidence_json ELSE '{}' END, "
            "'$.dictionary', json(?)) WHERE id=?",
            (code, dict_code, now, identity, node["id"]),
        )
        if "kg_node_sources" in tables:
            conn.execute(
                "UPDATE kg_node_sources SET dict_term_code=?, dict_code=?, updated_at=?, "
                "evidence_json=json_set(CASE WHEN json_valid(evidence_json) THEN evidence_json ELSE '{}' END, "
                "'$.dictionary', json(?)) WHERE node_id=? AND dict_term_code='' "
                "AND doc_id IN (SELECT doc_id FROM dict_candidate_sources WHERE candidate_id=? AND node_id=?)",
                (code, dict_code, now, identity, node["id"], candidate["id"], node["id"]),
            )
        changed += 1
        recoded.add(str(node["id"]))
    released = {"nodes": 0, "relationships": 0}
    if recoded and db is not None:
        from app.core.config import get_settings
        from app.services.knowledge_center_service import KnowledgeCenterService

        # 不在建表：publish 已开着事务，另开连接写库会锁住
        released = KnowledgeCenterService(db, get_settings(), run_schema=False).release_basis_gate(conn, recoded)
    return {
        "updated_nodes": changed,
        "conflicts": conflicts,
        "released_nodes": released["nodes"],
        "released_relationships": released["relationships"],
    }


def publish(db, candidate_id, *, import_source):
    with db.connect() as conn:
        dict_candidates.ensure_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM dict_candidates WHERE id=?", (candidate_id,)).fetchone()
        if not row:
            raise KeyError(candidate_id)
        candidate = dict_candidates.candidate_view(row)
        if candidate["publish_status"] == "published":
            return candidate
        abandoned_before = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="seconds").replace("+00:00", "Z")
        restart = candidate["publish_status"] == "publishing" and candidate["updated_at"] < abandoned_before
        if candidate["review_status"] != "approved" or (candidate["publish_status"] not in {"queued", "failed"} and not restart):
            raise ValueError("当前候选尚不可发布，或已有发布正在进行")
        if conn.execute("SELECT 1 FROM dict_candidates WHERE category=? AND publish_status='publishing' "
                        "AND updated_at>=? AND id<>?", (candidate["category"], abandoned_before, candidate_id)).fetchone():
            raise ValueError("同类字典正在发布，请稍后重试")
        conn.execute("UPDATE dict_candidates SET publish_status='publishing',updated_at=?,error='' WHERE id=?",
                     (utc_now(), candidate_id))
    decision = candidate["decision"]
    action, category, raw = decision["action"], candidate["category"], candidate["raw"]
    result: dict[str, Any] = candidate["result"]
    try:
        if action in {"alias_local", "alias_business"}:
            with db.connect() as conn:
                _find_local(conn, category, decision.get("target_id"), decision.get("target_code"))
                _check_alias(conn, category, raw, decision["target_code"])
        if action in {"create_business", "alias_business"}:
            if not result.get("business_id"):
                config = SysConfigService(db).get_all_configs()
                oracle = oracle_connect(config_from_mapping(config))
                try:
                    cur = oracle.cursor()
                    result = (_new_business(cur, category, decision) if action == "create_business"
                              else _publish_alias(cur, category, raw, decision))
                finally:
                    oracle.close()
                with db.connect() as conn:
                    conn.execute("UPDATE dict_candidates SET result_json=? WHERE id=?",
                                 (json.dumps(result, ensure_ascii=False), candidate_id))
            if result.get("dict_code") != "EXAM_BASIS":
                import_source(result["dict_code"])
            else:
                _publish_local_alias(db, category, raw, decision)
            url = str(SysConfigService(db).get_all_configs().get("cdss_term_center_refresh_url")
                      or get_settings().cdss_term_center_refresh_url or "").strip()
            if url:
                response = httpx.post(url, timeout=5)
                response.raise_for_status()
                result["cdss_refreshed"] = True
        elif action == "alias_local":
            _publish_local_alias(db, category, raw, decision)
        elif action == "create_local":
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                matches = conn.execute("SELECT code,term FROM nlp_lexicon_terms WHERE category=? AND (code=? OR term=?)",
                                       (category, decision["new_code"], decision["name"])).fetchall()
                if any(row["code"] != decision["new_code"] or row["term"] != decision["name"] for row in matches):
                    raise ValueError("本地检查所见的名称或编码已被使用")
                if not matches:
                    now = utc_now()
                    conn.execute("INSERT INTO nlp_lexicon_terms(id,code,term,category,created_at,updated_at) "
                                 "VALUES (?,?,?,?,?,?)", (candidate_id, decision["new_code"], decision["name"], category, now, now))
            result["code"] = decision["new_code"]
        code = result.get("code") or decision.get("target_code") or ""
        if decision.get("target_id"):
            result.setdefault("target_id", decision["target_id"])
        identity = dict_sources.default_identity_for_category(category) or {}
        result.setdefault("code", code)
        invalidate_dict_matcher(db)
        ExamBasisDict.invalidate()
        with db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            dict_code = identity.get("dict_code") or ("EXAM_BASIS" if category == "exam_basis" else "")
            business_id = decision.get("target_id") or (result.get("business_id") if action == "create_business" else "")
            result.update(_rematch_sources(conn, candidate, code, dict_code, business_id, db=db))
            conn.execute("UPDATE dict_candidates SET publish_status='published',result_json=?,error='', "
                         "published_at=?,updated_at=? WHERE id=?", (json.dumps(result, ensure_ascii=False), utc_now(), utc_now(), candidate_id))
    except Exception as exc:
        detail = str(getattr(exc, "detail", exc)) if isinstance(exc, ValueError) or hasattr(exc, "detail") else type(exc).__name__
        with db.connect() as conn:
            conn.execute("UPDATE dict_candidates SET publish_status='failed',error=?,updated_at=? WHERE id=?",
                         (detail[:500], utc_now(), candidate_id))
    with db.connect() as conn:
        return dict_candidates.candidate_view(conn.execute("SELECT * FROM dict_candidates WHERE id=?", (candidate_id,)).fetchone())


def _publish_local_alias(db, category, raw, decision):
    outcome = dict_local_synonyms.add_synonyms(db, category=category, target_code=decision["target_code"],
                                              target_term=decision["target_term"], synonyms=[raw])
    if outcome["conflicts"]:
        raise ValueError("本地同义词已有其他归属")


logger = logging.getLogger("zoe-cdss")


def _batch_failure(candidate_id, exc):
    """把单条的异常转成页面能看懂的失败原因；意外异常记日志，不静默成成功。"""
    if isinstance(exc, KeyError):
        return {"id": candidate_id, "ok": False, "error": "找不到候选"}
    if isinstance(exc, ValueError):
        return {"id": candidate_id, "ok": False, "error": str(exc) or "审核未通过"}
    logger.exception("批量处理字典候选 %s 失败", candidate_id)
    return {"id": candidate_id, "ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _batch_summary(results):
    ok = sum(1 for result in results if result["ok"])
    return {"results": results, "ok": ok, "failed": len(results) - ok}


def review_batch(db, ids, decision, reviewer, codes=None):
    """批量审核：逐条调用 review，保留单条的全部校验；一条失败不影响其它条。"""
    results = []
    for candidate_id in dict.fromkeys(ids):
        item_decision = dict(decision)
        # 检查所见新增本地词条必须逐条给正式编码（review 会校验）
        if item_decision["action"] == "create_local" and (codes or {}).get(candidate_id):
            item_decision["new_code"] = codes[candidate_id]
        try:
            review(db, candidate_id, item_decision, reviewer)
            results.append({"id": candidate_id, "ok": True})
        except Exception as exc:
            results.append(_batch_failure(candidate_id, exc))
    return _batch_summary(results)


PUBLISH_BATCH_SKIP = {"published": "已发布，无需重复发布", "publishing": "已有发布正在进行"}


def publish_batch(db, ids, *, import_source):
    """批量发布：只处理已审核通过、尚未发布的候选（none / queued / failed），逐条调用 publish。"""
    results = []
    for candidate_id in dict.fromkeys(ids):
        try:
            with db.connect() as conn:
                dict_candidates.ensure_tables(conn)
                row = conn.execute("SELECT review_status,publish_status FROM dict_candidates WHERE id=?",
                                   (candidate_id,)).fetchone()
            if not row:
                results.append({"id": candidate_id, "ok": False, "error": "找不到候选"})
                continue
            if row["review_status"] != "approved":
                results.append({"id": candidate_id, "ok": False, "error": "尚未审核通过，请先审核"})
                continue
            if row["publish_status"] not in {"none", "queued", "failed"}:
                results.append({"id": candidate_id, "ok": False, "error": PUBLISH_BATCH_SKIP[row["publish_status"]]})
                continue
            # publish 内部把异常记在候选的 error 字段上，这里读出来作为失败原因
            candidate = publish(db, candidate_id, import_source=import_source)
            results.append({"id": candidate_id, "ok": True} if candidate["publish_status"] == "published"
                           else {"id": candidate_id, "ok": False, "error": candidate["error"] or "发布未成功"})
        except Exception as exc:
            results.append(_batch_failure(candidate_id, exc))
    return _batch_summary(results)
