"""Evidence-backed proposals. Review decisions and publication state are independent."""

import json
import re
import uuid
from collections import defaultdict
from contextlib import nullcontext
from typing import Any

from app.db.database import utc_now
from app.services import dict_bindings, dict_mirror, dict_sources
from app.services.dict_matcher import (
    DictMatch,
    _norm,
    _strip_lab_direction_suffix,
    filter_preferred_standard_codes,
)


def _tables_ready(conn: Any, tables: set[str] | None = None) -> bool:
    """Pure read-only check so read paths skip DDL and never acquire write locks."""
    if tables is None:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"nlp_lexicon_terms", "dict_candidates", "dict_candidate_sources"} <= tables:
        return False
    cols = {r[1] for r in conn.execute("PRAGMA table_info(nlp_lexicon_terms)")}
    return {"business_id", "metadata_json"} <= cols


def ensure_tables(conn: Any) -> None:
    dict_mirror.ensure_mirror(conn)
    conn.execute("""CREATE TABLE IF NOT EXISTS dict_candidates (
        id TEXT PRIMARY KEY, raw TEXT NOT NULL, normalized TEXT NOT NULL, category TEXT NOT NULL,
        kind TEXT NOT NULL, scope TEXT NOT NULL DEFAULT '', options_json TEXT NOT NULL DEFAULT '[]',
        review_status TEXT NOT NULL DEFAULT 'pending', publish_status TEXT NOT NULL DEFAULT 'none',
        decision_json TEXT NOT NULL DEFAULT '{}', reviewed_by TEXT NOT NULL DEFAULT '', reviewed_at TEXT,
        result_json TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT '', published_at TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        UNIQUE(category, normalized, kind, scope))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS dict_candidate_sources (
        candidate_id TEXT NOT NULL REFERENCES dict_candidates(id) ON DELETE CASCADE,
        doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
        quote TEXT NOT NULL, page_no INTEGER NOT NULL DEFAULT 0, section TEXT NOT NULL DEFAULT '',
        node_id TEXT NOT NULL DEFAULT '', label TEXT NOT NULL DEFAULT '',
        job_ids_json TEXT NOT NULL DEFAULT '[]',
        PRIMARY KEY(candidate_id, doc_id, page_no, section, quote))""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_dict_candidate_doc ON dict_candidate_sources(doc_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_dict_candidate_review ON dict_candidates(review_status, updated_at)")


def add_candidate(conn, category, kind, raw, evidence, *, options=(), scope="", job_id="") -> str:
    now = utc_now()
    normalized = _norm(raw)
    # 同一个词的「可绑定」与「相近建议」互斥：重扫时旧行改 kind，
    # 避免同一写法定语重复出现两条候选（旧行为把子串建议存成 bind）。
    if kind in {"bind", "suggest"}:
        already = conn.execute(
            "SELECT 1 FROM dict_candidates WHERE category=? AND normalized=? AND scope=? AND kind=? LIMIT 1",
            (category, normalized, scope, kind),
        ).fetchone()
        previous = None if already else conn.execute(
            "SELECT id, kind FROM dict_candidates WHERE category=? AND normalized=? AND scope=? "
            "AND review_status='pending' AND publish_status='none' AND kind IN ('bind','suggest') "
            "AND kind<>? ORDER BY updated_at DESC LIMIT 1",
            (category, normalized, scope, kind),
        ).fetchone()
        if previous:
            conn.execute("UPDATE dict_candidates SET kind=?, updated_at=? WHERE id=?",
                         (kind, now, previous["id"]))
    key = (category, normalized, kind, scope)
    row = conn.execute(
        "INSERT INTO dict_candidates(id, raw, category, normalized, kind, scope, options_json, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(category,normalized,kind,scope) DO UPDATE SET "
        "options_json=CASE WHEN review_status IN ('pending','resolved') THEN excluded.options_json ELSE options_json END, "
        "updated_at=CASE WHEN review_status IN ('pending','resolved') THEN excluded.updated_at ELSE updated_at END, "
        "decision_json=CASE WHEN review_status='resolved' THEN '{}' ELSE decision_json END, "
        "review_status=CASE WHEN review_status='resolved' THEN 'pending' ELSE review_status END RETURNING id",
        (uuid.uuid4().hex, raw, *key, json.dumps(options, ensure_ascii=False), now, now),
    ).fetchone()
    candidate_id = row["id"]
    source_key = (candidate_id, evidence["doc_id"], evidence.get("page_no") or 0,
                  evidence.get("section") or "", evidence["quote"])
    previous = conn.execute(
        "SELECT job_ids_json FROM dict_candidate_sources WHERE candidate_id=? AND doc_id=? "
        "AND page_no=? AND section=? AND quote=?", source_key,
    ).fetchone()
    jobs = json.loads(previous[0]) if previous else []
    if job_id and job_id not in jobs:
        jobs.append(job_id)
    conn.execute(
        "INSERT INTO dict_candidate_sources(candidate_id,doc_id,page_no,section,quote,node_id,label,job_ids_json) "
        "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT DO UPDATE SET job_ids_json=excluded.job_ids_json, "
        "node_id=CASE WHEN excluded.node_id<>'' THEN excluded.node_id ELSE node_id END",
        (*source_key, evidence.get("node_id", ""), evidence.get("label", ""), json.dumps(jobs)),
    )
    return candidate_id


def _find_source(chunks, raw, preferred=""):
    from app.services.evidence_aligner import EvidenceAligner

    def locate(chunk, quote):
        if "_source_index" not in chunk:
            chunk["_source_index"] = EvidenceAligner([dict(chunk)])
        match = chunk["_source_index"].locate(quote)
        if not match or match.status == "fuzzy":
            return None
        if raw.isascii() and re.fullmatch(r"[A-Za-z0-9]+", raw):
            if not re.search(r"(?<![A-Za-z0-9])" + re.escape(raw) + r"(?![A-Za-z0-9])", match.quote, re.I):
                return None
        return dict(page_no=match.page_no, section_title=chunk.get("section_title", "")), match.quote

    sought = _norm(raw)
    preferred_key = _norm(preferred)
    if len(sought) < 2:
        return None
    if preferred_key and sought in preferred_key:
        for chunk in chunks:
            if "_search_text" not in chunk:
                chunk["_search_text"] = _norm(chunk["content"])
            if preferred_key in chunk["_search_text"]:
                found = locate(chunk, preferred)
                if found:
                    return found
    for chunk in chunks:
        if "_search_text" not in chunk:
            chunk["_search_text"] = _norm(chunk["content"])
        if sought not in chunk["_search_text"]:
            continue
        for sentence in re.split(r"(?<=[。！？；])|\n", chunk["content"]):
            if sought in _norm(sentence):
                found = locate(chunk, sentence.strip()[:1200])
                if found and sought in _norm(found[1]):
                    return found
    return None


def load_sample_terms(db):
    with db.connect() as conn:
        if not _tables_ready(conn):
            ensure_tables(conn)
        return [dict(row) for row in conn.execute(
            "SELECT business_id,code,term,synonyms_json FROM nlp_lexicon_terms WHERE category='lab_sample'"
        )]


def sample_for_quote(rows, quote):
    normalized = _norm(quote)
    hits = []
    for row in rows:
        for name in (row["term"], *json.loads(row["synonyms_json"])):
            key = _norm(name)
            if len(key) >= 2 and key in normalized:
                hits.append((key, row))
    # A general name (血浆) inside a longer name (抗凝血浆) is one mention. Separate specimens are ambiguous.
    distinct = {row["business_id"] or row["code"]: row for key, row in hits
                if not any(key != other and key in other for other, _ in hits)}
    if len(distinct) != 1:
        return None
    row = next(iter(distinct.values()))
    return {key: row[key] for key in ("business_id", "code", "term")}


def resolve_lab_matches(db, matches, evidence_info, samples, doc_text):
    """Resolve same-name indicator codes when the explicit specimen singles one out."""
    conflicts = {key: match for key, match in matches.items() if key.startswith("LabBasis|") and match.conflict}
    if not conflicts or not samples or not doc_text:
        return
    with db.connect() as conn:
        rows = conn.execute("SELECT code,term,business_id,synonyms_json,metadata_json FROM nlp_lexicon_terms "
                            "WHERE category='lab_subitem'").fetchall()
    normalized_doc = _norm(doc_text)
    for key, match in conflicts.items():
        name = key.partition("|")[2]
        info = evidence_info.get(("LabBasis", name)) or evidence_info.get(("LabBasis", re.sub(r"\s+", "", name))) or {}
        quote = info.get("evidence") or ""
        if not quote or _norm(quote) not in normalized_doc:
            continue
        sample = sample_for_quote(samples, quote)
        if not sample:
            continue
        normalized = _norm(_strip_lab_direction_suffix(name) or name)
        options = [row for row in rows
                   if normalized in {_norm(row["term"]), *map(_norm, json.loads(row["synonyms_json"]))}]
        options = [row for row in options if _norm(row["term"]) == normalized] or options
        options = [row for row in options if any(context.get("sample_id") == sample["business_id"]
                   for context in json.loads(row["metadata_json"]).get("contexts", []))]
        if len(options) == 1 and options[0]["code"]:
            row = options[0]
            matches[key] = DictMatch(name=match.name, matched=True, exact=True,
                                     dict_code="KNOWLEDGE_LAB_SUBITEM", term_code=row["code"],
                                     standard_term=row["term"], business_id=row["business_id"])


def reuse_reviewed_matches(db, doc_id, matches, evidence_info, samples, categories=None):
    """复用已发布的明确绑定：任何文档里同类别、同写法、同标本作用域的无码节点都直接挂上人定的编码。"""
    if not any(not match.matched for match in matches.values()):
        return
    bindings = dict_bindings.load_bindings(db)
    with db.connect() as conn:
        if not _tables_ready(conn):
            ensure_tables(conn)
        reviewed = conn.execute(
            "SELECT DISTINCT c.category,c.normalized,c.scope,t.business_id,t.code,t.term FROM dict_candidates c "
            "JOIN nlp_lexicon_terms t ON t.category=c.category "
            "AND t.code=json_extract(c.decision_json,'$.target_code') "
            "AND t.business_id=json_extract(c.decision_json,'$.target_id') "
            "WHERE c.publish_status='published' "
            "AND json_extract(c.decision_json,'$.action') IN ('bind','resolve_business')",
        ).fetchall()
    if not reviewed:
        return
    targets = defaultdict(list)
    for row in reviewed:
        targets[(row["category"], row["normalized"], row["scope"])].append(row)
    for key, match in matches.items():
        label, _, name = key.partition("|")
        binding = bindings.get(label)
        if match.matched or not binding or not binding.enabled or (categories and binding.category not in categories):
            continue
        scope = ""
        if binding.category == "lab_subitem":
            info = evidence_info.get((label, name)) or evidence_info.get((label, re.sub(r"\s+", "", name))) or {}
            scope = (sample_for_quote(samples, info.get("evidence") or "") or {}).get("business_id", "")
            name = _strip_lab_direction_suffix(name) or name
        options = targets[(binding.category, _norm(name), scope)]
        if len(options) == 1 and options[0]["code"]:
            row = options[0]
            matches[key] = DictMatch(name=match.name, matched=True, exact=True, dict_code=binding.dict_code,
                                     term_code=row["code"], standard_term=row["term"], business_id=row["business_id"])


def resolve_standard_name_conflict(conn, candidate_id, standard):
    """Close an old conflict only when all linked occurrences already use the unique standard code."""
    code = standard["code"]
    if not code:
        return False
    decision = {"target_code": code, "target_term": standard["term"],
                "note": f"唯一标准名命中 {code}，现有来源均已使用该编码。"}
    result = conn.execute(
        "UPDATE dict_candidates SET review_status='resolved', decision_json=?, updated_at=? "
        "WHERE id=? AND kind='ambiguous' AND review_status='pending' AND publish_status='none' "
        "AND EXISTS (SELECT 1 FROM dict_candidate_sources s WHERE s.candidate_id=dict_candidates.id) "
        "AND NOT EXISTS (SELECT 1 FROM dict_candidate_sources s LEFT JOIN kg_nodes n ON n.id=s.node_id "
        "LEFT JOIN kg_node_sources ns ON ns.doc_id=s.doc_id AND ns.node_id=s.node_id "
        "WHERE s.candidate_id=dict_candidates.id AND (COALESCE(n.dict_term_code,'')<>? "
        "OR (ns.node_id IS NOT NULL AND COALESCE(ns.dict_term_code,'')<>?)))",
        (json.dumps(decision, ensure_ascii=False), utc_now(), candidate_id, code, code),
    )
    return result.rowcount == 1


def _bindings_from_conn(conn: Any) -> dict[str, str]:
    """在已打开的连接上读「节点类 → 字典类别」（事务内不再另开连接）。"""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if dict_bindings.TABLE not in tables:
        return {}
    return {
        str(row["class_code"]): str(row["category"] or "")
        for row in conn.execute(f"SELECT class_code, category FROM {dict_bindings.TABLE} WHERE enabled=1")
    }


def collect_document(
    db, doc_id, *, nodes=(), job_id="", categories=None, conn=None, include_persisted=True,
) -> int:
    """收集一份文档的字典候选。

    nodes 是带证据的显式条目；默认再并入该文档已落库的节点。
    事务内调用可传入 conn 并置 include_persisted=False，只收集显式条目
    （例如未入图节点被清除前，把名称落成候选）。
    """
    bindings = dict_bindings.category_map(db) if conn is None else _bindings_from_conn(conn)
    # 阶段 1（只读）：一次性读完切片、节点和全量字典快照，立即释放读连接，
    # 避免在 10 万词条索引构建和正则定位期间占着连接或发生读转写死锁。
    with (db.connect() if conn is None else nullcontext(conn)) as read_conn:
        tables = {r[0] for r in read_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        tables_ready = _tables_ready(read_conn, tables)
        chunks = [dict(r) for r in read_conn.execute(
            "SELECT * FROM extraction_chunks WHERE doc_id=? ORDER BY chunk_index", (doc_id,),
        )]
        for chunk in chunks:
            chunk["metadata"] = json.loads(chunk.get("metadata_json") or "{}")
        if not chunks:
            return 0
        rows = list(nodes)
        if include_persisted and "kg_node_sources" in tables:
            rows += [dict(r) for r in read_conn.execute(
                "SELECT *, node_id AS id FROM kg_node_sources WHERE doc_id=? AND status IN ('active','pending')",
                (doc_id,),
            )]
        if include_persisted and "kg_nodes" in tables:
            source_exclusion = (" AND NOT EXISTS (SELECT 1 FROM kg_node_sources s WHERE s.node_id=kg_nodes.id "
                                "AND s.doc_id=kg_nodes.doc_id)" if "kg_node_sources" in tables else "")
            rows += [dict(r) for r in read_conn.execute(
                "SELECT * FROM kg_nodes WHERE doc_id=? AND status IN ('active','pending')" + source_exclusion,
                (doc_id,),
            )]
        lexicon_rows = []
        if "nlp_lexicon_terms" in tables:
            lex_cols = {r[1] for r in read_conn.execute("PRAGMA table_info(nlp_lexicon_terms)")}
            biz_expr = "business_id" if "business_id" in lex_cols else "'' AS business_id"
            meta_expr = "metadata_json" if "metadata_json" in lex_cols else "'{}' AS metadata_json"
            lexicon_rows = [dict(r) for r in read_conn.execute(
                f"SELECT code, term, category, {biz_expr}, synonyms_json, {meta_expr} FROM nlp_lexicon_terms"
            )]
        synonym_rows = (
            [dict(r) for r in read_conn.execute("SELECT * FROM dict_synonyms WHERE enabled=1")]
            if "dict_synonyms" in tables else []
        )
        pending_conflicts = {}
        if {"dict_candidates", "dict_candidate_sources", "kg_nodes", "kg_node_sources"} <= tables:
            pending_conflicts = {
                (row["category"], row["normalized"]): row["id"] for row in read_conn.execute(
                    "SELECT DISTINCT c.id,c.category,c.normalized FROM dict_candidates c "
                    "JOIN dict_candidate_sources s ON s.candidate_id=c.id WHERE s.doc_id=? "
                    "AND c.kind='ambiguous' AND c.scope='' AND c.review_status='pending'", (doc_id,),
                )
            }

    # 阶段 2（纯内存计算，零 SQLite 锁）：建索引、逐节点比对与原文句定位。
    term_index = defaultdict(lambda: defaultdict(list))
    code_index = defaultdict(list)
    bigram_mirror = defaultdict(list)
    sample_terms = []
    for row in lexicon_rows:
        data = {key: row[key] for key in ("code", "term", "business_id")}
        data["metadata"] = json.loads(row["metadata_json"])
        if row["category"] == "lab_sample":
            sample_terms.append(row)
        code_index[(row["category"], row["code"])].append(data)
        norm_term = _norm(row["term"])
        if norm_term and row["code"]:
            grams = {norm_term[i:i + 2] for i in range(len(norm_term) - 1)} if len(norm_term) >= 2 else {norm_term}
            bigram_mirror[row["category"]].append((data, norm_term, grams))
        for surface in {row["term"], *json.loads(row["synonyms_json"])}:
            term_index[row["category"]][_norm(surface)].append(data)
    for syn in synonym_rows:
        term_index[syn["category"]][_norm(syn["synonym"])].extend(
            code_index[(syn["category"], syn["target_code"])])

    def _recall_similar_options(category: str, raw_term: str, top_k: int = 3) -> list[dict[str, Any]]:
        """纯内存 2-gram 相似度召回：为未精确命中的候选补齐 Top-K 推荐标准词，减少人工翻字典成本。"""
        entries = bigram_mirror.get(category)
        if not entries:
            return []
        qnorm = _norm(raw_term)
        if len(qnorm) < 2:
            return []
        qgrams = {qnorm[i:i + 2] for i in range(len(qnorm) - 1)}
        scored: list[tuple[float, int, dict[str, Any]]] = []
        for data, tnorm, tgrams in entries:
            if not tnorm or tnorm == qnorm:
                continue
            score = 0.0
            if qnorm in tnorm or tnorm in qnorm:
                shorter, longer = min(len(qnorm), len(tnorm)), max(len(qnorm), len(tnorm))
                if shorter >= 2 and shorter / longer >= 0.4:
                    score = 0.65 + 0.30 * (shorter / longer)
            else:
                inter = len(qgrams & tgrams)
                if inter:
                    union = len(qgrams | tgrams)
                    dice = (2.0 * inter) / max(1, len(qgrams) + len(tgrams))
                    jaccard = inter / max(1, union)
                    if dice >= 0.42:
                        score = 0.55 * dice + 0.45 * jaccard
            if score >= 0.36:
                scored.append((score, len(tnorm), data))
        if not scored:
            return []
        scored.sort(key=lambda item: (-item[0], item[1], item[2]["code"]))
        picked: list[dict[str, Any]] = []
        seen_codes: set[str] = set()
        for _score, _tlen, data in scored:
            if data["code"] in seen_codes:
                continue
            seen_codes.add(data["code"])
            picked.append({
                "business_id": str(data.get("business_id") or ""),
                "code": str(data.get("code") or ""),
                "term": str(data.get("term") or ""),
                "metadata": {},
                "suggested": True,
            })
            if len(picked) >= top_k:
                break
        return picked

    conflicts_to_resolve = []
    pending_adds = []
    for node in rows:
        label = node.get("label", "")
        category = node.get("candidate_category") or bindings.get(label) or (
            "exam_basis" if label == "ExamBasis" else "")
        if not category or (categories and category not in categories and category not in {"lab_sample", "clinical_term"}):
            continue
        if not term_index[category] and category not in {"lab_sample", "clinical_term", "exam_basis"}:
            continue  # An unimported dictionary cannot establish a vocabulary gap.
        evidence = node.get("evidence") or json.loads(node.get("evidence_json") or "{}")
        if isinstance(evidence, str):
            evidence = {"mention": {"quote": evidence}}
        suggested = evidence.get("dictionary_suggestions") or [] if isinstance(evidence, dict) else []
        preferred = (evidence.get("mention") or {}).get("quote", "")
        name = node.get("name", "")
        for raw in dict.fromkeys([name, *(evidence.get("aliases") or [])]):
            if not isinstance(raw, str) or not raw.strip() or len(raw) > 160:
                continue
            if category == "lab_subitem":
                raw = _strip_lab_direction_suffix(raw) or raw
            normalized = _norm(raw)
            hits = list({(t["business_id"], t["code"]): t for t in term_index[category][normalized]}.values())
            standard_hits = [hit for hit in hits if _norm(hit["term"]) == normalized]
            hits = standard_hits or hits
            # 与 DictMatcher._prefer_standard_codes 同口径：统一 4 类标准编码优先级
            # （ICD-10 > 剑星组合 > 形态学；E* > VJC*；L* > JC* > 纯数字；S* > 纯数字）。
            hits = filter_preferred_standard_codes(category, hits, lambda h: h.get("code") or "")
            code = node.get("dict_term_code") or ""
            if len(hits) == 1 and (hits[0]["code"] == code or label in {"LabSample", "ClinicalTerm"}):
                conflict_id = pending_conflicts.get((category, normalized))
                if conflict_id and _norm(hits[0]["term"]) == normalized and code:
                    conflicts_to_resolve.append((conflict_id, hits[0]))
                continue
            located = _find_source(chunks, raw, preferred)
            if not located:
                continue
            chunk, quote = located
            source = dict(doc_id=doc_id, page_no=chunk["page_no"], section=chunk["section_title"],
                          quote=quote, node_id=node.get("id", ""), label=label)
            # 字典里有包含该名称的更长词条（匹配器只提示、不自动挂码）：
            # 只作为「相近建议」展示，不能当作待绑定项默认选中。
            direct_options = hits or code_index[(category, code)]
            suggested_options = [
                {"business_id": str(s.get("business_id") or ""), "code": str(s.get("code") or ""),
                 "term": str(s.get("term") or ""), "metadata": {}, "suggested": True}
                for s in suggested if isinstance(s, dict) and s.get("code")
            ]
            if not direct_options and not suggested_options:
                suggested_options = _recall_similar_options(category, raw, top_k=3)
            options = direct_options or suggested_options
            if code and hits and all(hit["code"] != code for hit in hits):
                direct_options = [*hits, *code_index[(category, code)]]
                options = direct_options
            kind = ("ambiguous" if len(direct_options) > 1 or (code and hits and hits[0]["code"] != code)
                    else "alias" if code and direct_options and not hits
                    else "bind" if direct_options
                    else "suggest" if suggested_options
                    else "missing")
            scope = code if kind == "alias" else ""
            if category == "lab_subitem" and not scope:
                specimen = (sample_for_quote(sample_terms, quote) or {}).get("business_id", "")
                scope = specimen
                if specimen and len(options) > 1:
                    matching = [option for option in options if any(
                        context["sample_id"] == specimen for context in option["metadata"].get("contexts", []))]
                    options = matching or options
            pending_adds.append((category, kind, raw, source, options, scope))

    if not conflicts_to_resolve and not pending_adds:
        return 0

    # 阶段 3（极短写事务）：只做纯 SQL 落盘，把持锁时间压到毫秒级。
    candidate_ids = set()
    with (db.connect() if conn is None else nullcontext(conn)) as write_conn:
        if not tables_ready:
            ensure_tables(write_conn)
        for conflict_id, standard in conflicts_to_resolve:
            resolve_standard_name_conflict(write_conn, conflict_id, standard)
        for category, kind, raw, source, options, scope in pending_adds:
            candidate_ids.add(add_candidate(write_conn, category, kind, raw, source,
                                            options=options, scope=scope, job_id=job_id))
    return len(candidate_ids)


def candidate_view(row):
    item = dict(row)
    for key in ("options", "decision", "result"):
        item[key] = json.loads(item.pop(f"{key}_json"))
    item["category_label"] = dict_sources.category_labels().get(item["category"], item["category"])
    identity = dict_sources.default_identity_for_category(item["category"]) or {}
    item["dict_code"] = identity.get("dict_code") or ("EXAM_BASIS" if item["category"] == "exam_basis" else "")
    item["dict_name"] = identity.get("dict_name") or item["category_label"]
    item["source_kind"] = dict_sources.source_kind_for(item["category"], item["dict_code"])
    item.update(dict_sources.business_meta(item["category"]))
    return item


def delete_candidate(db, candidate_id: str) -> dict[str, str]:
    """删除候选及其出处；已发布/发布中的候选保留审计痕迹，不允许删除。"""
    with db.connect() as conn:
        ensure_tables(conn)
        row = conn.execute("SELECT review_status,publish_status FROM dict_candidates WHERE id=?",
                           (candidate_id,)).fetchone()
        if not row:
            raise KeyError(candidate_id)
        if row["publish_status"] in {"published", "publishing"}:
            raise ValueError("已发布或正在发布的候选不能删除")
        conn.execute("DELETE FROM dict_candidate_sources WHERE candidate_id=?", (candidate_id,))
        conn.execute("DELETE FROM dict_candidates WHERE id=?", (candidate_id,))
    return {"deleted": candidate_id}
