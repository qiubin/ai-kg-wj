"""检验检查依据标准（basis_standards）：一条依据边的判定规格。

判定口径的识别/展示/校验统一走 app.services.judgment（单一实现）。
生命周期：抽取后自动起草 → pending → 人审/编辑 → active；边语义变化 → stale。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
import uuid
from typing import Any

from app.db.schema import ensure_once
from app.services.judgment import (
    FLAG_DERIVED_MEASURE, FLAG_SOURCE_INVALID, STANDARD_FLAG_LABELS, standard_requires_context, derived_measure,
    STANDARD_HARD_FLAGS,
    infer_lab_reference_range,
    infer_population_scope,
    judge_from_quote,
    judgment_text,
    norm_text,
    normalize_population_scope,
    population_scope_label,
    standard_quality_flags,
    validate_judgment,
)

logger = logging.getLogger("zoe-cdss")


def _quote_key(text: str) -> str:
    # Preserve decimal separators, signs and comparators in quantitative claims.
    return "".join(unicodedata.normalize("NFKC", text or "").split())


def invalid_standard_ids(conn, ids) -> set[str]:
    """Check current per-document evidence in bulk, including human-locked rows.

    Legacy edges may store only a canonical document. Never borrow another
    document's quote, or fall back when the actual source was rejected.
    """
    ids = set(ids)
    if not ids:
        return set()
    rows = conn.execute(
        "SELECT b.id, b.evidence_text, r.id AS edge, r.doc_id AS canonical_doc, b.doc_id, "
        "r.properties_json AS canonical_props, s.rel_id, s.status, s.properties_json, "
        "kg_supported(s.evidence_json, r.relation_type, s.doc_id, r.start_node_name, "
        "r.end_node_name, s.properties_json) AS supported "
        "FROM basis_standards b LEFT JOIN kg_relationships r ON r.id=b.edge_id "
        "AND r.status='active' AND kg_supported(r.evidence_json, r.relation_type, r.doc_id, "
        "r.start_node_name, r.end_node_name, r.properties_json) "
        "LEFT JOIN kg_rel_sources s ON s.rel_id=r.id AND s.doc_id=b.doc_id "
        "WHERE b.id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(ids)),)
    )
    invalid = set()
    for row in rows:
        if not row["edge"]:
            invalid.add(row["id"])
            continue
        if row["rel_id"]:
            valid = row["status"] == "active" and row["supported"]
            raw = row["properties_json"]
        else:
            valid = row["canonical_doc"] == row["doc_id"]
            raw = row["canonical_props"]
        props = json.loads(raw or "{}")
        row_key = _quote_key(row["evidence_text"])
        edge_key = _quote_key(props.get("evidence_text"))
        quote_ok = bool(row_key and edge_key and (
            row_key == edge_key or (len(row_key) >= 15 and row_key in edge_key)
        ))
        if not valid or not quote_ok:
            invalid.add(row["id"])
    return invalid


def _utc_now() -> str:
    from app.db.database import utc_now

    return utc_now()


def _judgment_hash(judgment: dict[str, Any], evidence_text: str = "") -> str:
    """标准内容指纹 = 判定口径 + 引句。

    引句是判定的出处：引句变了（即使口径值不变），审核人必须重新核对
    "指南是否还这么写"——所以引句纳入指纹，变化即置 stale。多篇文档共享
    同一条依据边时，口径没变就不改写引句（见 generate_from_edges），
    不会因为后处理的那篇文档而反复置 stale。
    """
    payload = {"judgment": judgment, "evidence": str(evidence_text or "").strip()}
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:32]


def _source_hash(evidence_text: str = "", direction: str = "") -> str:
    """上游依据边指纹 = 引句 + 方向（区分人工改口径与指南原文变更）。"""
    raw = f"{str(evidence_text or '').strip()}|{str(direction or '').strip().upper()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _load_flags(value: Any) -> list[str]:
    if isinstance(value, str):
        try:
            value = json.loads(value or "[]")
        except (TypeError, ValueError):
            return []
    return [str(flag) for flag in (value or []) if flag]


def _alias_list(props: dict[str, Any]) -> list[str]:
    """节点上记录的别名（properties.aliases 或模板属性 aliasSynonym）；逗号分隔的字符串也认。"""
    found: list[str] = []
    for key in ("aliases", "aliasSynonym"):
        aliases = props.get(key)
        if isinstance(aliases, str):
            aliases = re.split(r"[,，、;；|]", aliases)
        if isinstance(aliases, list):
            found.extend(str(alias).strip() for alias in aliases)
    return [alias for alias in found if alias]


def _backfill_fields(
    row: dict[str, Any], src_hash: str, ref_range: str, flags_json: str
) -> dict[str, Any]:
    """起草不覆盖已有标准时仍要补的字段：出处指纹、缺失的参考区间、变化的质量标记。"""
    fields: dict[str, Any] = {}
    if not row.get("source_hash") or row["source_hash"] != src_hash:
        fields["source_hash"] = src_hash
    if not row.get("reference_range") and ref_range:
        fields["reference_range"] = ref_range
    if set(_load_flags(row.get("quality_flags"))) != set(_load_flags(flags_json)):
        fields["quality_flags"] = flags_json
    return fields


def _apply_backfill(conn: Any, standard_id: str, fields: dict[str, Any]) -> None:
    if not fields:
        return
    assignments = ", ".join(f"{key} = ?" for key in fields)
    conn.execute(
        f"UPDATE basis_standards SET {assignments} WHERE id = ?", (*fields.values(), standard_id)
    )


def _rule_derived_fields(
    conn: Any, rule: Any, cond: dict[str, Any]
) -> tuple[list[str], dict[str, Any], str]:
    """按叶子当前的出处重算规则的引句、试算基线和内容指纹（口径变了它们必须跟着变）。"""
    from app.services.rule_generation_service import RuleGenerationService, _content_hash

    leaves = cond.get("leaves") or []
    std_quotes: dict[str, str] = {}
    edge_quotes: dict[str, str] = {}
    std_ids = [str(lf.get("standard_id")) for lf in leaves if lf.get("standard_id")]
    edge_ids = [str(lf.get("edge_id")) for lf in leaves if lf.get("edge_id")]
    if std_ids:
        ph = ",".join("?" * len(std_ids))
        std_quotes = {
            r[0]: str(r[1] or "") for r in conn.execute(
                f"SELECT id, evidence_text FROM basis_standards WHERE id IN ({ph})", std_ids
            )
        }
    has_edges = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='kg_relationships'"
    ).fetchone()
    if edge_ids and has_edges:
        ph = ",".join("?" * len(edge_ids))
        for row in conn.execute(
            f"SELECT id, properties_json, evidence_json FROM kg_relationships WHERE id IN ({ph})", edge_ids
        ):
            try:
                props = json.loads(row[1] or "{}")
                ev = json.loads(row[2] or "{}") if row[2] else {}
            except (TypeError, ValueError):
                props, ev = {}, {}
            quote = str(props.get("evidence_text") or "").strip()
            if not quote and isinstance(ev, dict):
                quote = str(ev.get("quote") or "").strip()
            edge_quotes[row[0]] = quote
    evidence_texts = []
    for lf in leaves:
        quote = std_quotes.get(str(lf.get("standard_id") or "")) or edge_quotes.get(str(lf.get("edge_id") or ""), "")
        if quote:
            evidence_texts.append(quote)
    test_case = RuleGenerationService._build_test_case(
        {"disease_code": rule["disease_code"], "disease_name": rule["disease_name"]}, leaves
    )
    content = _content_hash(
        leaves, int(rule["min_hit"] or cond.get("min_hit") or 2), evidence_texts,
        cond.get("logic_mode") or "k_of_n",
    )
    return evidence_texts, test_case, content


class _DiseaseLexicon:
    """疾病词典里出现过的写法（标准名 + 别名），用来判断引句里的「X 患者」是不是另一种病。"""

    def __init__(self, conn: Any) -> None:
        self.surfaces: set[str] = set()
        self.by_code: dict[str, set[str]] = {}
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "nlp_lexicon_terms" not in tables:
            return
        for code, term, synonyms in conn.execute(
            "SELECT code, term, synonyms_json FROM nlp_lexicon_terms WHERE category = 'disease'"
        ):
            try:
                surfaces = json.loads(synonyms or "[]")
            except (TypeError, ValueError):
                surfaces = []
            keys = {key for key in (norm_text(text) for text in (term, *surfaces)) if len(key) >= 2}
            self.surfaces |= keys
            if code:
                self.by_code.setdefault(str(code), set()).update(keys)

    def own(self, disease_name: str, disease_code: str = "", disease_aliases=()) -> set[str]:
        """当前病种自己的全部写法：名称、节点别名、词典里同一编码的别名。"""
        keys = {norm_text(text) for text in (disease_name, *disease_aliases)}
        keys |= self.by_code.get(str(disease_code or ""), set())
        return {key for key in keys if len(key) >= 2}


def _edge_disease_aliases(conn: Any, edge_id: str) -> list[str]:
    """依据边起点疾病的别名（人工改口径时归属判断要用）。"""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not edge_id or "kg_relationships" not in tables or "kg_nodes" not in tables:
        return []
    row = conn.execute(
        "SELECT s.properties_json FROM kg_relationships r JOIN kg_nodes s ON s.id = r.start_node_id "
        "WHERE r.id = ?",
        (edge_id,),
    ).fetchone()
    return _alias_list(json.loads(row[0] or "{}")) if row else []


class BasisStandardService:
    """Per-edge judgment standards: draft from quotes, human-edit, review."""

    def __init__(self, db):
        self.db = db
        self._ensure_tables()

    def _ensure_tables(self) -> None:
        ensure_once(self.db.path, "basis-standards", self._create_tables)

    def _create_tables(self) -> None:
        with self.db.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS basis_standards (
                    id TEXT PRIMARY KEY,
                    edge_id TEXT NOT NULL,
                    population_scope TEXT NOT NULL DEFAULT '',
                    doc_id TEXT,
                    disease_code TEXT NOT NULL,
                    disease_name TEXT NOT NULL,
                    item_kind TEXT NOT NULL,
                    item_code TEXT NOT NULL,
                    item_name TEXT NOT NULL,
                    judgment_json TEXT NOT NULL,
                    reference_range TEXT NOT NULL DEFAULT '',
                    evidence_text TEXT,
                    source_name TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    content_hash TEXT NOT NULL,
                    source_hash TEXT NOT NULL DEFAULT '',
                    human_locked INTEGER NOT NULL DEFAULT 0,
                    quality_flags TEXT NOT NULL DEFAULT '[]',
                    reviewed_by TEXT NOT NULL DEFAULT '',
                    reviewed_at TEXT,
                    reject_reason TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(edge_id, population_scope)
                );
                CREATE INDEX IF NOT EXISTS idx_basis_standards_disease
                    ON basis_standards(disease_code);
                CREATE INDEX IF NOT EXISTS idx_basis_standards_status
                    ON basis_standards(status);
                CREATE INDEX IF NOT EXISTS idx_basis_standards_edge
                    ON basis_standards(edge_id);
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(basis_standards)").fetchall()}
            if "reference_range" not in cols:
                conn.execute("ALTER TABLE basis_standards ADD COLUMN reference_range TEXT NOT NULL DEFAULT ''")
            if "source_hash" not in cols:
                conn.execute("ALTER TABLE basis_standards ADD COLUMN source_hash TEXT NOT NULL DEFAULT ''")
            if "human_locked" not in cols:
                conn.execute("ALTER TABLE basis_standards ADD COLUMN human_locked INTEGER NOT NULL DEFAULT 0")
            for column, decl in (
                ("population_scope", "TEXT NOT NULL DEFAULT ''"),
                ("quality_flags", "TEXT NOT NULL DEFAULT '[]'"),
                ("reviewed_by", "TEXT NOT NULL DEFAULT ''"),
                ("reviewed_at", "TEXT"),
            ):
                if column not in cols:
                    conn.execute(f"ALTER TABLE basis_standards ADD COLUMN {column} {decl}")
            self._migrate_edge_scope_unique(conn)

    @staticmethod
    def _migrate_edge_scope_unique(conn: Any) -> None:
        """Upgrade legacy UNIQUE(edge_id) schema to UNIQUE(edge_id, population_scope) losslessly."""
        single_edge_unique = False
        for idx in conn.execute("PRAGMA index_list(basis_standards)").fetchall():
            if not idx["unique"]:
                continue
            idx_cols = [
                r["name"] for r in conn.execute(f"PRAGMA index_info('{idx['name']}')").fetchall()
            ]
            if idx_cols == ["edge_id"]:
                single_edge_unique = True
                break
        if not single_edge_unique:
            return
        conn.executescript(
            """
            CREATE TABLE basis_standards_v2 (
                id TEXT PRIMARY KEY,
                edge_id TEXT NOT NULL,
                population_scope TEXT NOT NULL DEFAULT '',
                doc_id TEXT,
                disease_code TEXT NOT NULL,
                disease_name TEXT NOT NULL,
                item_kind TEXT NOT NULL,
                item_code TEXT NOT NULL,
                item_name TEXT NOT NULL,
                judgment_json TEXT NOT NULL,
                reference_range TEXT NOT NULL DEFAULT '',
                evidence_text TEXT,
                source_name TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                content_hash TEXT NOT NULL,
                source_hash TEXT NOT NULL DEFAULT '',
                human_locked INTEGER NOT NULL DEFAULT 0,
                quality_flags TEXT NOT NULL DEFAULT '[]',
                reviewed_by TEXT NOT NULL DEFAULT '',
                reviewed_at TEXT,
                reject_reason TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(edge_id, population_scope)
            );
            INSERT INTO basis_standards_v2(
                id, edge_id, population_scope, doc_id, disease_code, disease_name,
                item_kind, item_code, item_name, judgment_json, reference_range,
                evidence_text, source_name, status, content_hash, source_hash,
                human_locked, quality_flags, reviewed_by, reviewed_at,
                reject_reason, created_at, updated_at
            )
            SELECT
                id, edge_id, COALESCE(population_scope, ''), doc_id, disease_code, disease_name,
                item_kind, item_code, item_name, judgment_json, COALESCE(reference_range, ''),
                evidence_text, source_name, status, content_hash, COALESCE(source_hash, ''),
                COALESCE(human_locked, 0), COALESCE(quality_flags, '[]'), COALESCE(reviewed_by, ''),
                reviewed_at, reject_reason, created_at, updated_at
            FROM basis_standards;
            DROP TABLE basis_standards;
            ALTER TABLE basis_standards_v2 RENAME TO basis_standards;
            CREATE INDEX IF NOT EXISTS idx_basis_standards_disease ON basis_standards(disease_code);
            CREATE INDEX IF NOT EXISTS idx_basis_standards_status ON basis_standards(status);
            CREATE INDEX IF NOT EXISTS idx_basis_standards_edge ON basis_standards(edge_id);
            """
        )

    # ── 口径识别（引句 → 判定口径）────────────────────────────────────

    def _judge_from_quote(self, edge: dict[str, Any]) -> dict[str, Any]:
        """从引句识别判定口径（共享实现，禁止本地另写一套）；阈值只认含指标名的分句。"""
        return judge_from_quote(
            edge.get("evidence_text") or "",
            edge.get("direction") or "",
            item_name=edge.get("lab_name") or "",
            item_kind=edge.get("item_kind") or "",
            aliases=edge.get("item_aliases") or (),
        )

    @staticmethod
    def _cascade_to_rules(
        conn: Any,
        standard_id: str,
        new_judgment: dict[str, Any] | None,
        mark_stale: bool,
        new_item_code: str | None = None,
    ) -> int:
        """同步更新引用该标准的组合规则叶子快照（含编码纠正）；上游回退待审/拒绝时置关联规则为 stale。

        叶子口径真的变了，已生效的规则一律退回待审（哪怕标准是被「保存即通过」改的）；
        规则的引句、试算基线和内容指纹一并重算，避免叶子已是新口径而基线还是旧模板。
        """
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='generated_rules'"
        ).fetchone()
        if not has_table:
            return 0
        now = _utc_now()
        affected = 0
        # 回归：规则量增长后全表扫描变慢；先用 LIKE 预过滤疑似行再在内存精确判断
        # （standard_id 以独立 JSON 字段存于 condition_json，LIKE 只是粗筛，行为不变）。
        rows = conn.execute(
            "SELECT id, status, disease_code, disease_name, min_hit, condition_json "
            "FROM generated_rules WHERE condition_json LIKE ?",
            (f"%{standard_id}%",),
        ).fetchall()
        for r in rows:
            cond = json.loads(r["condition_json"] or "{}")
            leaves = cond.get("leaves") or []
            touched = False
            leaf_changed = False
            for leaf in leaves:
                if leaf.get("standard_id") == standard_id:
                    touched = True
                    if new_judgment is not None and leaf.get("judgment") != new_judgment:
                        leaf["judgment"] = new_judgment
                        leaf_changed = True
                    if new_item_code and leaf.get("lab_code") != new_item_code:
                        if "lab_code" in leaf:
                            leaf["lab_code"] = new_item_code
                        if "code" in leaf:
                            leaf["code"] = new_item_code
                        leaf_changed = True
            if not touched:
                continue
            next_status = r["status"]
            if r["status"] == "active" and (mark_stale or leaf_changed):
                next_status = "stale"
            evidence_texts, test_case, content = _rule_derived_fields(conn, r, cond)
            conn.execute(
                "UPDATE generated_rules SET condition_json = ?, status = ?, evidence_texts = ?, "
                "test_case_json = ?, content_hash = ?, updated_at = ? WHERE id = ?",
                (json.dumps(cond, ensure_ascii=False), next_status,
                 json.dumps(evidence_texts, ensure_ascii=False),
                 json.dumps(test_case, ensure_ascii=False), content, now, r["id"]),
            )
            affected += 1
        return affected

    @staticmethod
    def invalidate_for_graph_entities(
        conn: Any,
        node_ids: list[str] | None = None,
        rel_ids: list[str] | None = None,
    ) -> dict[str, int]:
        """上游图谱节点/依据边退审、删除或回滚时，自动熔断下游已激活的标准与规则（置 stale）。

        回归背景：此前图谱退审/AI 回滚后，引用已失效依据边的 active 标准与组合规则
        仍保持 active，可能继续被同步到业务库造成带病发布。
        """
        now = _utc_now()
        tables = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "basis_standards" not in tables and "generated_rules" not in tables:
            return {"staled_standards": 0, "staled_rules": 0}

        affected_edge_ids: set[str] = {str(rid) for rid in (rel_ids or []) if str(rid or "").strip()}
        clean_node_ids = [str(nid) for nid in (node_ids or []) if str(nid or "").strip()]
        if clean_node_ids and "kg_relationships" in tables:
            ph = ",".join("?" * len(clean_node_ids))
            for r in conn.execute(
                f"SELECT id FROM kg_relationships WHERE start_node_id IN ({ph}) OR end_node_id IN ({ph})",
                [*clean_node_ids, *clean_node_ids],
            ).fetchall():
                affected_edge_ids.add(str(r["id"]))

        if not affected_edge_ids:
            return {"staled_standards": 0, "staled_rules": 0}

        staled_standards = 0
        staled_std_ids: set[str] = set()
        if "basis_standards" in tables:
            edge_list = sorted(affected_edge_ids)
            ph = ",".join("?" * len(edge_list))
            rows = conn.execute(
                f"SELECT id, status FROM basis_standards WHERE edge_id IN ({ph})",
                edge_list,
            ).fetchall()
            for row in rows:
                sid = str(row["id"])
                staled_std_ids.add(sid)
                if str(row["status"] or "") == "active":
                    conn.execute(
                        "UPDATE basis_standards SET status = 'stale', updated_at = ? WHERE id = ?",
                        (now, sid),
                    )
                    staled_standards += 1

        staled_rules = 0
        if "generated_rules" in tables:
            rules = conn.execute(
                "SELECT id, source_edge_ids, condition_json FROM generated_rules WHERE status = 'active'"
            ).fetchall()
            for rule in rules:
                try:
                    src_edges = set(json.loads(rule["source_edge_ids"] or "[]"))
                except (TypeError, ValueError):
                    src_edges = set()
                try:
                    cond = json.loads(rule["condition_json"] or "{}")
                    leaf_stds = {
                        str(lf.get("standard_id") or "")
                        for lf in (cond.get("leaves") or [])
                        if isinstance(lf, dict) and lf.get("standard_id")
                    }
                except (TypeError, ValueError):
                    leaf_stds = set()
                if (src_edges & affected_edge_ids) or (leaf_stds & staled_std_ids):
                    conn.execute(
                        "UPDATE generated_rules SET status = 'stale', updated_at = ? WHERE id = ?",
                        (now, rule["id"]),
                    )
                    staled_rules += 1

        return {"staled_standards": staled_standards, "staled_rules": staled_rules}

    # ── 起草（幂等，edge_id 唯一）──────────────────────────────────────

    def generate_from_edges(
        self,
        doc_id: str | None = None,
        *,
        focus_diseases: list[str] | None = None,
        edge_ids: set[str] | None = None,
        local_only: bool = False,
    ) -> dict[str, int]:
        """为已审依据边起草/刷新标准。边语义或权威编码变化 → 已批标准置 stale；人工锁定且原文/编码未变则保留。"""
        edges = (
            self._load_edges(doc_id, edge_ids=edge_ids, local_only=local_only)
            if edge_ids is not None or local_only else self._load_edges(doc_id)
        )
        if focus_diseases:
            from app.services.knowledge_center.normalization import (
                expand_focus_disease_context,
                matches_focus_disease,
            )

            focus_ctx = expand_focus_disease_context(self.db, focus_diseases, strict=edge_ids is not None)
            if focus_ctx.get("names") or focus_ctx.get("codes"):
                edges = [
                    e for e in edges
                    if matches_focus_disease(
                        str(e.get("disease_name") or ""),
                        focus_ctx,
                        code=str(e.get("disease_code") or ""),
                        strict=edge_ids is not None,
                    )
                ]
        result = {"edges": len(edges), "created": 0, "staled": 0, "skipped": 0}
        now = _utc_now()
        with self.db.connect() as conn:
            lexicon = _DiseaseLexicon(conn)
            has_docs = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='documents'").fetchone())
            doc_titles: dict[str, str] = {}
            if has_docs:
                for drow in conn.execute("SELECT id, title, filename FROM documents"):
                    doc_titles[str(drow["id"])] = f"{drow['title'] or ''} {drow['filename'] or ''}".strip()

            sources_by_edge: dict[str, list[dict[str, Any]]] = {}
            if (
                edges
                and not local_only
                and conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='kg_rel_sources'").fetchone()
            ):
                for source in conn.execute(
                    "SELECT rel_id, doc_id, properties_json FROM kg_rel_sources WHERE status = 'active' "
                    "AND rel_id IN (SELECT value FROM json_each(?)) AND kg_supported(evidence_json, '') "
                    "ORDER BY doc_id",
                    (json.dumps([e["edge_id"] for e in edges]),),
                ):
                    props = json.loads(source["properties_json"] or "{}")
                    sources_by_edge.setdefault(str(source["rel_id"]), []).append(
                        {
                            "doc_id": str(source["doc_id"] or ""),
                            "evidence_text": str(props.get("evidence_text") or "").strip(),
                            "source_name": str(props.get("source_name") or "").strip(),
                            "reference_range": str(props.get("reference_range") or "").strip(),
                        }
                    )

            # Rebind only if the previously selected source actually disappeared.
            existing_ids = [r[0] for r in conn.execute(
                "SELECT id FROM basis_standards WHERE edge_id IN (SELECT value FROM json_each(?))",
                (json.dumps([edge["edge_id"] for edge in edges]),)
            )]
            invalid = invalid_standard_ids(conn, existing_ids)
            for base_edge in edges:
                raw_sources = list(sources_by_edge.get(base_edge["edge_id"]) or [])
                seen_docs = {s["doc_id"] for s in raw_sources if s.get("doc_id")}
                base_doc = str(base_edge.get("doc_id") or "")
                if not raw_sources or (base_doc and base_doc not in seen_docs and base_edge.get("evidence_text")):
                    raw_sources.append(
                        {
                            "doc_id": base_doc,
                            "evidence_text": str(base_edge.get("evidence_text") or "").strip(),
                            "source_name": str(base_edge.get("source_name") or "").strip(),
                            "reference_range": str(base_edge.get("reference_range") or "").strip(),
                        }
                    )

                by_scope: dict[str, list[dict[str, Any]]] = {}
                for src in raw_sources:
                    scope = infer_population_scope(
                        src["evidence_text"],
                        doc_title=doc_titles.get(src["doc_id"], ""),
                        source_name=src["source_name"],
                    )
                    by_scope.setdefault(scope, []).append(src)

                chosen_by_scope: dict[str, dict[str, Any]] = {}
                derived_scopes: set[str] = set()
                for scope, items in by_scope.items():
                    derived_item = next(
                        (it for it in items if derived_measure(it["evidence_text"], base_edge.get("lab_name") or "")),
                        None,
                    )
                    if derived_item is not None:
                        chosen_by_scope[scope] = derived_item
                        derived_scopes.add(scope)
                    else:
                        canonical_match = next((it for it in items if it["doc_id"] == base_doc), None)
                        chosen_by_scope[scope] = canonical_match or items[0]

                # 尝试将「同句多人群条件阈值」（如成人 ≥15 mm + 基因阳性/家系成员 ≥13 mm）
                # 确定性拆分为各自保留完整原句分句与人群作用域的可执行标准；
                # 安全守卫：若存在其他人群的派生指标（如儿童 Z 值），未限定人群 '' 绝不拆出通用阈值。
                from app.services.judgment import split_conditional_thresholds

                expanded_by_scope: dict[str, dict[str, Any]] = {}
                for scope, item in chosen_by_scope.items():
                    dm = derived_measure(item["evidence_text"], base_edge.get("lab_name") or "")
                    can_split = dm == "conditional_threshold" and (
                        bool(scope) or not (derived_scopes - {""})
                    )
                    branches = (
                        split_conditional_thresholds(
                            item["evidence_text"],
                            base_edge.get("lab_name") or "",
                            base_edge.get("direction") or "",
                            item_kind="lab" if str(base_edge.get("relation_type") or "").endswith("LAB_BASIS") else "exam",
                            base_scope=scope,
                        )
                        if can_split
                        else []
                    )
                    if len(branches) >= 2:
                        derived_scopes.discard(scope)
                        for br in branches:
                            br_scope = br["population_scope"]
                            if br_scope not in expanded_by_scope:
                                expanded_by_scope[br_scope] = {
                                    **item,
                                    "evidence_text": br["evidence_text"],
                                }
                    else:
                        expanded_by_scope[scope] = item
                chosen_by_scope = expanded_by_scope

                # Safety guard: if any specific population uses a derived measure (e.g. child Z-score),
                # an unscoped ('') raw threshold would overlap with that population and must not be
                # emitted separately as a general standard. Explicit disjoint scopes (e.g. adult vs child)
                # are safely isolated in their own slots.
                if derived_scopes and "" in chosen_by_scope and "" not in derived_scopes:
                    chosen_by_scope.pop("")
                # 若同边已有明确人群（如 adult）拆分出可执行绝对值，丢弃来自未标人群文档的重复未拆 review 壳
                if "" in chosen_by_scope and "" in derived_scopes and len(chosen_by_scope) > 1:
                    unscoped_dm = derived_measure(
                        chosen_by_scope[""]["evidence_text"], base_edge.get("lab_name") or ""
                    )
                    if unscoped_dm == "conditional_threshold" and any(
                        s not in ("", "child") and s not in derived_scopes for s in chosen_by_scope
                    ):
                        chosen_by_scope.pop("")

                ordered_scopes = sorted(chosen_by_scope.keys())
                legacy_unscoped = None
                if "" not in chosen_by_scope:
                    legacy_row = conn.execute(
                        "SELECT * FROM basis_standards WHERE edge_id = ? AND population_scope = ''",
                        (base_edge["edge_id"],),
                    ).fetchone()
                    if legacy_row is not None:
                        legacy_unscoped = dict(legacy_row)

                for scope in ordered_scopes:
                    picked = chosen_by_scope[scope]
                    e = {
                        **base_edge,
                        "doc_id": picked["doc_id"] or base_edge.get("doc_id"),
                        "evidence_text": picked["evidence_text"],
                        "source_name": picked["source_name"],
                        "reference_range": picked["reference_range"] or base_edge.get("reference_range") or "",
                        "population_scope": scope,
                    }
                    is_lab = e.get("relation_type", "").endswith("LAB_BASIS")
                    item_kind = "lab" if is_lab else "exam"
                    judgment = self._judge_from_quote({**e, "item_kind": item_kind})
                    quote = str(e.get("evidence_text") or "").strip()
                    ref_range = str(e.get("reference_range") or "").strip()
                    if is_lab and not ref_range:
                        ref_range = infer_lab_reference_range(e.get("lab_name") or "", quote)
                    flags_json = json.dumps(standard_quality_flags(
                        quote, e.get("lab_name") or "", judgment, item_kind,
                        disease_name=e.get("disease_name") or "",
                        item_aliases=e.get("item_aliases") or (),
                        disease_aliases=e.get("disease_aliases") or (),
                        own_diseases=lexicon.own(
                            e.get("disease_name") or "", e.get("disease_code") or "", e.get("disease_aliases") or (),
                        ),
                        known_diseases=lexicon.surfaces,
                    ), ensure_ascii=False)
                    content = _judgment_hash(judgment, quote)
                    src_hash = _source_hash(quote, e.get("direction") or "")
                    existing = conn.execute(
                        "SELECT * FROM basis_standards WHERE edge_id = ? AND population_scope = ?",
                        (e["edge_id"], scope),
                    ).fetchone()
                    migrating_legacy = False
                    if existing is None and legacy_unscoped is not None:
                        if len(ordered_scopes) == 1 or str(legacy_unscoped.get("doc_id") or "") == str(e.get("doc_id") or ""):
                            existing = legacy_unscoped
                            legacy_unscoped = None
                            migrating_legacy = True
                    if existing:
                        row = dict(existing)
                        old_judgment = json.loads(row.get("judgment_json") or "{}")
                        old_quote = str(row.get("evidence_text") or "")
                        old_ref = str(row.get("reference_range") or "")
                        old_src = str(row.get("source_hash") or "")
                        code_drifted = (
                            str(row.get("disease_code") or "") != str(e["disease_code"] or "")
                            or str(row.get("item_code") or "") != str(e["lab_code"] or "")
                        )
                        if migrating_legacy:
                            conn.execute(
                                "UPDATE basis_standards SET population_scope = ? WHERE id = ?",
                                (scope, row["id"]),
                            )
                        if row.get("human_locked"):
                            # 保留人工判定。原文变化后刷新同文献引文，重新审核。
                            refresh_quote = row.get("doc_id") == e["doc_id"] and quote and old_quote != quote
                            if refresh_quote:
                                conn.execute(
                                    "UPDATE basis_standards SET evidence_text=?, content_hash=? WHERE id=?",
                                    (quote, _judgment_hash(old_judgment, quote), row["id"]),
                                )
                                old_quote = quote

                            locked_flags = json.dumps(standard_quality_flags(
                                old_quote, row.get("item_name") or "", old_judgment, row.get("item_kind"),
                                disease_name=row.get("disease_name") or "",
                                own_diseases=lexicon.own(row.get("disease_name") or "", row.get("disease_code") or ""),
                                known_diseases=lexicon.surfaces,
                            ), ensure_ascii=False)
                            backfill = _backfill_fields(row, src_hash, ref_range, locked_flags)
                            if code_drifted:
                                conn.execute(
                                    "UPDATE basis_standards SET disease_code = ?, disease_name = ?, "
                                    "item_code = ?, item_name = ? WHERE id = ?",
                                    (e["disease_code"], e["disease_name"], e["lab_code"], e["lab_name"], row["id"]),
                                )
                            _apply_backfill(conn, row["id"], backfill)
                            source_changed = refresh_quote or row["id"] in invalid
                            if source_changed and row["status"] == "active":
                                conn.execute(
                                    "UPDATE basis_standards SET status = 'stale', updated_at = ? WHERE id = ?",
                                    (now, row["id"]),
                                )
                                self._cascade_to_rules(conn, row["id"], None, mark_stale=True)
                                result["staled"] += 1
                            else:
                                result["skipped"] += 1
                            continue
                        backfill = _backfill_fields(row, src_hash, ref_range, flags_json)
                        if (
                            not code_drifted
                            and old_judgment == judgment
                            and (old_quote or not quote)
                            and (row["id"] not in invalid or (
                                row.get("doc_id") == e["doc_id"] and old_quote and old_quote in quote
                            ))
                            and row["status"] in ("pending", "active")
                        ):
                            # 口径没变：只是另一篇文档的引句后到，保留原引句，不反复置 stale。
                            _apply_backfill(conn, row["id"], backfill)
                            result["skipped"] += 1
                            continue
                        next_status = "pending" if row["status"] == "pending" else "stale"
                        conn.execute(
                            "UPDATE basis_standards SET disease_code = ?, disease_name = ?, "
                            "item_code = ?, item_name = ?, population_scope = ?, judgment_json = ?, reference_range = ?, "
                            "evidence_text = ?, source_name = ?, doc_id = ?, status = ?, content_hash = ?, "
                            "source_hash = ?, human_locked = 0, quality_flags = ?, "
                            "reviewed_by = CASE WHEN ? = 'stale' THEN '' ELSE reviewed_by END, "
                            "updated_at = ? WHERE id = ?",
                            (
                                e["disease_code"],
                                e["disease_name"],
                                e["lab_code"],
                                e["lab_name"],
                                scope,
                                json.dumps(judgment, ensure_ascii=False),
                                ref_range or old_ref,
                                quote,
                                e.get("source_name") or "",
                                e["doc_id"],
                                next_status,
                                content, src_hash, flags_json, next_status, now, row["id"],
                            ),
                        )
                        self._cascade_to_rules(
                            conn, row["id"], judgment, mark_stale=True, new_item_code=e["lab_code"]
                        )
                        result["staled"] += 1
                        continue
                    conn.execute(
                        "INSERT INTO basis_standards(id, edge_id, population_scope, doc_id, disease_code, disease_name, "
                        "item_kind, item_code, item_name, judgment_json, reference_range, evidence_text, source_name, "
                        "status, content_hash, source_hash, human_locked, quality_flags, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, 0, ?, ?, ?)",
                        (
                            f"bstd_{uuid.uuid4().hex[:12]}", e["edge_id"], scope, e.get("doc_id"),
                            e["disease_code"], e["disease_name"],
                            item_kind,
                            e["lab_code"], e["lab_name"],
                            json.dumps(judgment, ensure_ascii=False),
                            ref_range,
                            quote, e.get("source_name") or "",
                            content, src_hash, flags_json, now, now,
                        ),
                    )
                    result["created"] += 1
            if doc_id is None and edge_ids is None and not focus_diseases:
                has_rels = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='kg_relationships'"
                ).fetchone()
                if has_rels:
                    orphans = conn.execute(
                        "SELECT id, status, human_locked FROM basis_standards "
                        "WHERE edge_id NOT IN (SELECT id FROM kg_relationships)"
                    ).fetchall()
                    for orph in orphans:
                        if str(orph["status"] or "") == "pending" and not orph["human_locked"]:
                            conn.execute("DELETE FROM basis_standards WHERE id = ?", (orph["id"],))
                        elif str(orph["status"] or "") == "active":
                            conn.execute(
                                "UPDATE basis_standards SET status = 'stale', updated_at = ? WHERE id = ?",
                                (now, orph["id"]),
                            )
                            self._cascade_to_rules(conn, orph["id"], None, mark_stale=True)
        logger.info("basis standards drafted: %s", result)
        return result

    def _load_edges(
        self, doc_id: str | None = None, *, edge_ids: set[str] | None = None, local_only: bool = False,
    ) -> list[dict[str, Any]]:
        """已审（active）依据边，含端点权威标准码（dict_term_code 优先）与属性。"""
        if edge_ids is not None and not edge_ids:
            return []
        sql = (
            "SELECT r.id AS edge_id, r.doc_id, r.relation_type, r.properties_json, "
            "       s.name AS disease_name, s.code AS disease_code, s.dict_term_code AS disease_dict_code, "
            "       s.properties_json AS sprops, "
            "       e.name AS lab_name, e.code AS lab_code, e.dict_term_code AS lab_dict_code, "
            "       e.properties_json AS eprops "
            "FROM kg_relationships r "
            "JOIN kg_nodes s ON s.id = r.start_node_id "
            "JOIN kg_nodes e ON e.id = r.end_node_id "
            "WHERE r.status = 'active' AND kg_supported(r.evidence_json, r.relation_type, r.doc_id, r.start_node_name, r.end_node_name, r.properties_json) "
            "AND r.relation_type IN ('DISEASE_HAS_LAB_BASIS', 'DISEASE_HAS_EXAM_BASIS')"
        )
        params: list[Any] = []
        rows: list[dict[str, Any]] = []
        with self.db.connect() as conn:
            if doc_id:
                has_rel_sources = bool(
                    conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'kg_rel_sources'"
                    ).fetchone()
                )
                if has_rel_sources:
                    sql += " AND (r.doc_id = ? OR EXISTS (SELECT 1 FROM kg_rel_sources s WHERE s.rel_id = r.id AND s.doc_id = ?))"
                    params.extend([doc_id, doc_id])
                else:
                    sql += " AND r.doc_id = ?"
                    params.append(doc_id)
            if edge_ids is not None:
                sql += " AND r.id IN (SELECT value FROM json_each(?))"
                params.append(json.dumps(sorted(edge_ids)))
            for r in conn.execute(sql, params).fetchall():
                rel = dict(r)
                if (local_only or edge_ids is not None) and doc_id and has_rel_sources:
                    source = conn.execute(
                        "SELECT properties_json, status, kg_supported(evidence_json, '') AS supported FROM kg_rel_sources WHERE rel_id = ? AND doc_id = ?",
                        (rel["edge_id"], doc_id),
                    ).fetchone()
                    if source is not None:
                        if source["status"] != "active" or not source["supported"]:
                            continue
                        rel.update(dict(source), doc_id=doc_id)
                    elif rel["doc_id"] != doc_id:
                        continue
                props = json.loads(rel.get("properties_json") or "{}")
                if str(props.get("role") or "").upper() == "MONITOR":
                    continue
                direction = str(
                    props.get("direction" if rel["relation_type"].endswith("LAB_BASIS") else "polarity") or ""
                ).strip().upper()
                sprops = json.loads(rel.get("sprops") or "{}")
                eprops = json.loads(rel.get("eprops") or "{}")
                # 权威标准码优先级：dict_term_code（字典链接锚定产物）> node.code > props.code > props.icd10
                disease_code = str(
                    rel.get("disease_dict_code")
                    or rel.get("disease_code")
                    or sprops.get("code")
                    or sprops.get("icd10")
                    or ""
                ).strip()
                lab_code = str(
                    rel.get("lab_dict_code")
                    or rel.get("lab_code")
                    or eprops.get("code")
                    or ""
                ).strip() or re.sub(r"\s+", "", str(rel.get("lab_name") or "")).lower()
                if not direction or not disease_code or not lab_code:
                    continue
                rows.append(
                    {
                        "edge_id": rel["edge_id"],
                        "doc_id": rel["doc_id"],
                        "relation_type": rel["relation_type"],
                        "disease_code": disease_code,
                        "disease_name": str(rel.get("disease_name") or disease_code),
                        "lab_code": lab_code,
                        "lab_name": str(rel.get("lab_name") or lab_code),
                        "direction": direction,
                        "item_kind": "lab" if rel["relation_type"].endswith("LAB_BASIS") else "exam",
                        "reference_range": str(props.get("reference_range") or eprops.get("reference_range") or "").strip(),
                        "evidence_text": str(props.get("evidence_text") or "").strip(),
                        "source_name": str(props.get("source_name") or "").strip(),
                        "item_aliases": _alias_list(eprops),
                        "disease_aliases": _alias_list(sprops),
                    }
                )
        return rows

    # ── 查询（按病种分组）─────────────────────────────────────────────

    def list_standards(
        self,
        status: str | None = None,
        disease_code: str | None = None,
        page: int = 1,
        page_size: int = 200,
        exclude_rejected: bool = False,
    ) -> dict[str, Any]:
        where, params = [], []
        if status:
            where.append("status = ?")
            params.append(status)
        if disease_code:
            where.append("disease_code = ?")
            params.append(disease_code)
        if exclude_rejected:
            where.append("status != 'rejected'")
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        with self.db.connect() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) AS c FROM basis_standards {clause}", params
            ).fetchone()["c"]
            rows = conn.execute(
                f"SELECT * FROM basis_standards {clause} "
                f"ORDER BY disease_code, item_kind, item_code, "
                f"CASE status WHEN 'pending' THEN 0 WHEN 'stale' THEN 1 WHEN 'active' THEN 2 ELSE 3 END "
                f"LIMIT ? OFFSET ?",
                (*params, page_size, max(0, (page - 1) * page_size)),
            ).fetchall()
        with self.db.connect() as conn:
            lexicon = _DiseaseLexicon(conn)
            invalid = invalid_standard_ids(conn, (r["id"] for r in rows))
        items = []
        for r in rows:
            item = dict(r)
            item["judgment"] = json.loads(item.pop("judgment_json") or "{}")
            item["judgment_text"] = judgment_text(item["judgment"])
            item["population_scope"] = normalize_population_scope(item.get("population_scope"))
            item["population_scope_label"] = population_scope_label(item["population_scope"])
            ref_r = str(item.get("reference_range") or "").strip()
            if not ref_r and item.get("item_kind") == "lab":
                ref_r = infer_lab_reference_range(item.get("item_name") or "", item.get("evidence_text") or "")
            item["reference_range"] = ref_r
            item["quality_flags"] = self.effective_flags(item, lexicon)
            if item["id"] in invalid:
                item["quality_flags"].append(FLAG_SOURCE_INVALID)
            item["flag_labels"] = [STANDARD_FLAG_LABELS.get(flag, flag) for flag in item["quality_flags"]]
            item["blocking_reasons"] = [
                STANDARD_FLAG_LABELS[flag] for flag in STANDARD_HARD_FLAGS if flag in item["quality_flags"]
            ]
            items.append(item)
        return {"total": total, "items": items}

    # ── 编辑 / 审批 ───────────────────────────────────────────────────

    def update_judgment(
        self,
        standard_id: str,
        judgment: dict[str, Any],
        approve_immediately: bool = False,
        reference_range: str | None = None,
    ) -> dict[str, Any]:
        """人工编辑判定口径与参考区间；口径类型必须与指标类型相符。"""
        with self.db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT edge_id, disease_code, item_kind, item_name, disease_name, evidence_text, source_hash, "
                "reference_range FROM basis_standards WHERE id = ?",
                (standard_id,),
            ).fetchone()
            if not row:
                return {"ok": False, "error": "标准条目未找到"}
            if approve_immediately and invalid_standard_ids(conn, [standard_id]):
                return {"ok": False, "error": STANDARD_FLAG_LABELS[FLAG_SOURCE_INVALID]}
            err = self._validate_judgment(judgment, row["item_kind"])
            if err:
                return {"ok": False, "error": err}
            now = _utc_now()
            src_hash = row["source_hash"] or ""
            if not src_hash and row["edge_id"]:
                rel = conn.execute(
                    "SELECT relation_type, properties_json FROM kg_relationships WHERE id = ?",
                    (row["edge_id"],),
                ).fetchone()
                if rel:
                    rprops = json.loads(rel["properties_json"] or "{}")
                    direction = str(
                        rprops.get("direction" if str(rel["relation_type"]).endswith("LAB_BASIS") else "polarity") or ""
                    )
                    src_hash = _source_hash(row["evidence_text"] or "", direction)
            next_ref = (
                reference_range.strip()
                if reference_range is not None
                else str(row["reference_range"] or "")
            )
            content = _judgment_hash(judgment, row["evidence_text"] or "")
            lexicon = _DiseaseLexicon(conn)
            flags_json = json.dumps(standard_quality_flags(
                row["evidence_text"] or "", row["item_name"] or "", judgment, row["item_kind"],
                disease_name=row["disease_name"] or "",
                own_diseases=lexicon.own(
                    row["disease_name"] or "", row["disease_code"] or "",
                    _edge_disease_aliases(conn, row["edge_id"]),
                ),
                known_diseases=lexicon.surfaces,
            ), ensure_ascii=False)
            if approve_immediately and FLAG_DERIVED_MEASURE in json.loads(flags_json):
                return {"ok": False, "error": STANDARD_FLAG_LABELS[FLAG_DERIVED_MEASURE]}
            next_status = "active" if approve_immediately else "pending"
            updated = conn.execute(
                "UPDATE basis_standards SET judgment_json = ?, reference_range = ?, status = ?, "
                "content_hash = ?, source_hash = ?, human_locked = 1, quality_flags = ?, "
                "reviewed_by = ?, reviewed_at = ?, updated_at = ? WHERE id = ?",
                (json.dumps(judgment, ensure_ascii=False), next_ref, next_status, content, src_hash, flags_json,
                 "human" if approve_immediately else "", now if approve_immediately else None, now, standard_id),
            ).rowcount or 0
            affected_rules = self._cascade_to_rules(
                conn, standard_id, judgment, mark_stale=not approve_immediately
            )
        return {"ok": bool(updated), "affected_rules": affected_rules}

    @staticmethod
    def _validate_judgment(judgment: dict[str, Any], item_kind: str | None = None) -> str | None:
        return validate_judgment(judgment, item_kind)

    def approve(self, standard_id: str) -> dict[str, Any]:
        """人工通过：加锁并记血缘；之后自动起草和同步时的自动确认都不再改动它。"""
        result = self.batch_approve([standard_id])
        if result.get("blocked"):
            return {"ok": False, "error": result["blocked"][0]["reason"]}
        return {"ok": bool(result.get("approved"))}

    def batch_approve(
        self, standard_ids: list[str] | None = None, disease_code: str | None = None
    ) -> dict[str, Any]:
        now = _utc_now()
        where = ["status IN ('pending', 'stale')"]
        params: list[Any] = []
        if standard_ids:
            where.append("id IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(standard_ids))
        if disease_code:
            where.append("disease_code = ?")
            params.append(disease_code)
        if not standard_ids and not disease_code:
            return {"ok": False, "error": "请指定 disease_code 或 standard_ids"}
        blocked, approved = [], []
        with self.db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(f"SELECT * FROM basis_standards WHERE {' AND '.join(where)}", params).fetchall()
            invalid = invalid_standard_ids(conn, (r["id"] for r in rows))
            for row in rows:
                if row["id"] in invalid:
                    blocked.append({"id": row["id"], "reason": STANDARD_FLAG_LABELS[FLAG_SOURCE_INVALID]})
                    continue
                if standard_requires_context(dict(row)):
                    blocked.append({"id": row["id"], "reason": STANDARD_FLAG_LABELS[FLAG_DERIVED_MEASURE]})
                else:
                    approved.append(row["id"])
            count = conn.execute(
                "UPDATE basis_standards SET status = 'active', human_locked = 1, reviewed_by = 'human', "
                "reviewed_at = ?, updated_at = ? WHERE id IN (SELECT value FROM json_each(?))",
                (now, now, json.dumps(approved)),
            ).rowcount or 0
        return {"ok": True, "approved": count, "blocked": blocked}

    def reject(self, standard_id: str, reason: str = "") -> dict[str, Any]:
        now = _utc_now()
        with self.db.connect() as conn:
            updated = conn.execute(
                "UPDATE basis_standards SET status = 'rejected', reject_reason = ?, "
                "human_locked = 1, reviewed_by = 'human', reviewed_at = ?, updated_at = ? "
                "WHERE id = ? AND status IN ('pending', 'stale', 'active')",
                (str(reason)[:300], now, now, standard_id),
            ).rowcount or 0
            if updated:
                self._cascade_to_rules(conn, standard_id, None, mark_stale=True)
        return {"ok": bool(updated)}

    # ── 自动确认的质量闸 ──────────────────────────────────────────────

    @staticmethod
    def effective_flags(standard: dict[str, Any], lexicon: "_DiseaseLexicon | None" = None) -> list[str]:
        """标准的质量标记：落库的标记 ∪ 按当前数据现算的标记（存量行没存标记也能被识别）。

        归属存疑依赖疾病词典：给了词典就现算，没给就只认落库的（起草和人工编辑时已按词典算过）。
        """
        raw_judgment = standard.get("judgment_json")
        if isinstance(raw_judgment, str):
            judgment = json.loads(raw_judgment or "{}")
        else:
            judgment = standard.get("judgment") or {}
        live = standard_quality_flags(
            standard.get("evidence_text") or "", standard.get("item_name") or "",
            judgment, standard.get("item_kind"), disease_name=standard.get("disease_name") or "",
            own_diseases=(
                lexicon.own(standard.get("disease_name") or "", standard.get("disease_code") or "")
                if lexicon else ()
            ),
            known_diseases=lexicon.surfaces if lexicon else None,
        )
        merged = set(_load_flags(standard.get("quality_flags"))) | set(live)
        ordered = [flag for flag in STANDARD_HARD_FLAGS if flag in merged]
        return ordered + sorted(merged - set(STANDARD_HARD_FLAGS))

    @classmethod
    def blocking_reasons(cls, standard: dict[str, Any], lexicon: "_DiseaseLexicon | None" = None) -> list[str]:
        """自动确认的拦截原因：命中硬标记的留待人工处理，其余可以自动通过。"""
        return [flag for flag in STANDARD_HARD_FLAGS if flag in cls.effective_flags(standard, lexicon)]

    @classmethod
    def auto_confirm(cls, conn: Any, disease_codes: set[str] | None, now: str) -> dict[str, int]:
        """图谱同步前过一遍质量闸（系统自动确认的，系统也能撤回）。

        - 待审 / 待重新确认：过闸的置 active 并记 auto；被拦的保持原状、不推送；
        - 已生效且不是人工锁定的：现在过不了闸的退回待审（依据边变了、引句换了），引用它的规则一并退回。
        人工锁定（human_locked）的标准只认人的结论，这里不碰。
        """
        lexicon = _DiseaseLexicon(conn)
        scope_sql = ""
        params: list[Any] = []
        if disease_codes is not None:
            scope_sql = f" AND disease_code IN ({','.join('?' * len(disease_codes))})"
            params.extend(sorted(disease_codes))
        rows = conn.execute(
            f"SELECT * FROM basis_standards WHERE human_locked = 0{scope_sql}", params
        ).fetchall()
        invalid = invalid_standard_ids(conn, (r["id"] for r in rows))
        confirmed = blocked = revoked = 0
        for row in rows:
            reasons = cls.blocking_reasons(dict(row), lexicon)
            if row["id"] in invalid:
                reasons.append(FLAG_SOURCE_INVALID)
            status = str(row["status"] or "")
            if status in ("pending", "stale"):
                if reasons:
                    blocked += 1
                    continue
                conn.execute(
                    "UPDATE basis_standards SET status = 'active', reviewed_by = 'auto', reviewed_at = ?, "
                    "updated_at = ? WHERE id = ?",
                    (now, now, row["id"]),
                )
                confirmed += 1
            elif status == "active" and reasons:
                conn.execute(
                    "UPDATE basis_standards SET status = 'stale', reviewed_by = '', updated_at = ? WHERE id = ?",
                    (now, row["id"]),
                )
                cls._cascade_to_rules(conn, row["id"], None, mark_stale=True)
                revoked += 1
        return {"confirmed": confirmed, "blocked": blocked, "revoked": revoked}
