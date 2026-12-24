"""GraphQueryMixin：图谱节点实例与审核工作台的后端真分页、详情与聚合查询。

将主列表、单节点详情、关联节点分页、关联关系分页与旧 `/generated` 全量接口解耦：
- 主列表不再顺带查询 knowledge_items / knowledge_sections / merged_knowledge_items；
- 关联节点与关联关系在服务端完成筛选、中文关系名映射、实质问题分级与分页；
- 保留旧 `/generated` 接口不变，兼容历史测试与脚本。
"""

from __future__ import annotations

from typing import Any

from app.services.clinical_support import review_token, support_status
from app.services.recommendation_evidence import live_context_flags
from app.services.graph_evidence_screen import citation_key, screen_relation
from app.services.knowledge_center.graph_consolidation import ensure_source_tables_exist

DEFAULT_GRAPH_PAGE_SIZE = 10

# 实质性/阻断性节点问题标记（计入「实质问题」与预警计数）
HARD_NODE_ISSUE_FLAGS = frozenset({
    "basis_no_dict_code",
    "basis_endpoint_no_code",
    "dict_conflict",
    "invalid_entity_name",
    "unknown_type",
    "empty_shell",
    "orphan_alias",
    "unattached",
})

# 纯说明性标签，不作为异常提示
IGNORED_INFO_FLAGS = frozenset({
    "name_only_class",
    "non_codable",
    "multi_doc_conflict",
    "dict_suggested",
})

# 模板未定义中文名时的兜底中文映射（图谱模板 relation_templates 优先）
BUILTIN_RELATION_NAME_MAP: dict[str, str] = {
    "HAS_DRUG": "推荐用药",
    "HAS_SYMPTOM": "临床症状",
    "DISEASE_HAS_COMPLICATION": "并发症",
    "RECOMMEND_TREATMENT": "推荐治疗",
    "DISEASE_HAS_LAB_BASIS": "检验依据",
    "DISEASE_HAS_EXAM_BASIS": "检查依据",
    "RECOMMEND_CHECK": "推荐检查",
    "RECOMMEND_LAB_CHECK": "推荐检验",
    "RECOMMEND_OPERATION": "推荐手术",
    "DISEASE_HAS_INDICATED_DRUG": "适应证用药",
    "DISEASE_HAS_CONTRAINDICATED_DRUG": "禁忌用药",
    "DISEASE_HAS_DOSAGE_REGIMEN": "用药方案",
    "DISEASE_HAS_TREATMENT_PALN": "治疗方案",
    "DISEASE_HAS_TREATMENT_PLAN": "治疗方案",
    "DISEASE_HAS_EVALUATION_FORM": "评估表单",
    "DISEASE_HAS_IMAGEOLOGY": "影像学表现",
    "DISEASE_HAS_CLINICAL_GUIDELINES": "临床指南",
    "DISEASE_HAS_EXAM_PLAN": "检查方案",
    "DISEASE_HAS_REHAB_PRESCRIPTION": "康复处方",
    "DISEASE_HAS_NURSING_INTERVENTION": "护理措施",
    "ALIAS_IS": "别名",
    "HAS_ICD10": "ICD10诊断项",
    "DRUG_HAS_DOSAGE_REGIMEN": "用药方案",
    "DRUG_HAS_ADVERSE_REACTION": "不良反应",
    "DRUG_HAS_COMPONENT": "组分",
}


def _parse_flags(db: Any, raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x or "").strip()]
    if isinstance(raw, str):
        parsed = db.json_loads(raw, [])
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x or "").strip()]
    return []


def _extract_node_code(node: dict[str, Any], props: dict[str, Any]) -> tuple[str, bool]:
    dict_code = str(node.get("dict_term_code") or "").strip()
    if dict_code:
        return dict_code, True
    for candidate in (
        node.get("code"),
        props.get("code"),
        props.get("dictTermCode"),
        props.get("icd10"),
    ):
        val = str(candidate or "").strip()
        if val:
            return val, False
    return "", False


def _resolve_relation_display_name(
    relation_type: str,
    stored_name: str,
    template_map: dict[str, str],
) -> str:
    code = str(relation_type or "").strip()
    name = str(stored_name or "").strip()
    if name and name != code:
        return name
    tpl_name = template_map.get(code, "").strip()
    if tpl_name and tpl_name != code:
        return tpl_name
    builtin = BUILTIN_RELATION_NAME_MAP.get(code, "").strip()
    if builtin:
        return builtin
    return name or code


def _classify_node_issues(
    status: str,
    flags: list[str],
    conflicts: dict[str, Any],
) -> tuple[bool, list[str], list[str], int]:
    hard_flags: list[str] = []
    soft_flags: list[str] = []
    seen_hard: set[str] = set()
    seen_soft: set[str] = set()
    for f in flags:
        if f in IGNORED_INFO_FLAGS:
            continue
        if f in HARD_NODE_ISSUE_FLAGS:
            if f not in seen_hard:
                seen_hard.add(f)
                hard_flags.append(f)
        else:
            if f not in seen_soft:
                seen_soft.add(f)
                soft_flags.append(f)
    conflict_count = sum(
        1 for opts in (conflicts or {}).values() if isinstance(opts, list) and len(opts) >= 2
    )
    has_hard = (status == "pending") or bool(hard_flags) or (conflict_count > 0)
    return has_hard, hard_flags, soft_flags, conflict_count


def _classify_rel_issues(status: str, flags: list[str]) -> tuple[bool, list[str]]:
    issue_flags: list[str] = []
    seen: set[str] = set()
    for f in flags:
        if f in IGNORED_INFO_FLAGS:
            continue
        if f not in seen:
            seen.add(f)
            issue_flags.append(f)
    has_issue = (status == "pending") or bool(issue_flags)
    return has_issue, issue_flags


def _node_review_issues(node: dict[str, Any], hard_flags: list[str]) -> list[tuple[str, str]]:
    issues = [(flag, "") for flag in hard_flags]
    if str(node.get("label") or "").lower() == "disease" and not str(node.get("dict_term_code") or "").strip():
        issues.append(("missing_standard_code", ""))
    issues.extend(
        ("multi_doc_conflict", key)
        for key, candidates in (node.get("conflicts") or {}).items()
        if isinstance(candidates, list) and len(candidates) >= 2
    )
    if not issues and node.get("status") == "pending":
        issues.append(("pending", ""))
    return issues


class GraphQueryMixin:
    """图谱节点列表与审核详情的分页查询 Mixin。"""

    def _load_sync_maps(self, conn: Any) -> tuple[dict[str, str], dict[str, str]]:
        node_sync: dict[str, str] = {}
        rel_sync: dict[str, str] = {}
        try:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='business_sync_log'"
            ).fetchone()
            if not exists:
                return node_sync, rel_sync
            for row in conn.execute(
                "SELECT local_id, entity_type, synced_at FROM business_sync_log "
                "WHERE entity_type IN ('kg_node', 'kg_relationship')"
            ).fetchall():
                if row["entity_type"] == "kg_node":
                    node_sync[str(row["local_id"])] = str(row["synced_at"] or "")
                else:
                    rel_sync[str(row["local_id"])] = str(row["synced_at"] or "")
        except Exception:
            return {}, {}
        return node_sync, rel_sync

    def _load_doc_title_map(self, conn: Any) -> dict[str, str]:
        out: dict[str, str] = {}
        try:
            for row in conn.execute("SELECT id, title, filename FROM documents").fetchall():
                fname = str(row["filename"] or "")
                out[str(row["id"])] = str(row["title"] or "").strip() or fname.rsplit(".", 1)[0]
        except Exception:
            return {}
        return out

    def _load_relation_name_map(self, conn: Any) -> dict[str, str]:
        out: dict[str, str] = {}
        try:
            rows = conn.execute(
                "SELECT payload_json FROM knowledge_templates WHERE template_type = 'graph'"
            ).fetchall()
            for row in rows:
                payload = self.db.json_loads(row["payload_json"], {})
                if not isinstance(payload, dict):
                    continue
                for list_key in ("relation_templates", "relationships", "relations"):
                    items = payload.get(list_key)
                    if not isinstance(items, list):
                        continue
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        code = str(
                            item.get("relationCode")
                            or item.get("code")
                            or item.get("type")
                            or ""
                        ).strip()
                        name = str(
                            item.get("relationName")
                            or item.get("name")
                            or item.get("label")
                            or ""
                        ).strip()
                        if code and name and (code not in out or out[code] == code):
                            out[code] = name
        except Exception:
            return out
        return out

    def _hydrate_node_row(
        self,
        raw: dict[str, Any],
        node_sync: dict[str, str],
        *,
        sources: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        node = dict(raw)
        props = self.db.json_loads(node.pop("properties_json", "{}"), {})
        if not isinstance(props, dict):
            props = {}
        node["properties"] = props

        score_detail = self.db.json_loads(node.pop("score_detail_json", "{}"), {})
        node["score_detail"] = score_detail if isinstance(score_detail, dict) else {}

        src_ids = self.db.json_loads(node.pop("source_doc_ids_json", "[]"), [])
        if not isinstance(src_ids, list) or not src_ids:
            src_ids = [node["doc_id"]] if node.get("doc_id") else []
        if sources:
            detail_ids = list(dict.fromkeys(s["doc_id"] for s in sources if s.get("doc_id")))
            if detail_ids:
                src_ids = detail_ids
        node["source_doc_ids"] = src_ids
        node["source_count"] = max(1, len(src_ids)) if src_ids else int(node.get("source_count") or 1)
        if sources is not None:
            node["sources"] = sources

        conflicts = self.db.json_loads(node.pop("conflicts_json", "{}"), {})
        node["conflicts"] = conflicts if isinstance(conflicts, dict) else {}
        conflict_resolutions = self.db.json_loads(node.pop("conflict_resolutions_json", "{}"), {})
        node["conflict_resolutions"] = conflict_resolutions if isinstance(conflict_resolutions, dict) else {}

        nid = str(node.get("id") or "")
        node["is_synced"] = nid in node_sync
        node["synced_at"] = node_sync.get(nid)
        return node

    def list_kg_nodes_page(
        self,
        *,
        page: int = 1,
        page_size: int = DEFAULT_GRAPH_PAGE_SIZE,
        status: str = "all",
        label: str | None = None,
        doc_id: str | None = None,
        keyword: str | None = None,
        exclude_id: str | None = None,
        include_summary: bool = True,
        ai_verdict: str | None = None,
        unattached_only: bool = False,
    ) -> dict[str, Any]:
        """图谱节点实例主表后端分页查询（兼作新建关系的目标节点远程检索）。"""
        safe_page = max(1, int(page or 1))
        safe_size = max(1, min(200, int(page_size or DEFAULT_GRAPH_PAGE_SIZE)))
        status_norm = (status or "all").strip().lower()
        label_norm = (label or "").strip().lower()
        doc_norm = (doc_id or "").strip()
        kw_norm = (keyword or "").strip().lower()
        excl_norm = (exclude_id or "").strip()

        with self.db.connect() as conn:
            node_sync, _ = self._load_sync_maps(conn)
            # 已驳回的条目只在「已驳回」视图里出现；该视图下顶部统计仍按在库的 active / pending 算
            rejected_view = status_norm == "rejected"

            # ── 顶部统计：三个 COUNT，不逐行拉全表 ──────────────────────────
            counts = {
                "all": 0, "active": 0, "pending": 0, "synced": 0, "unsynced": 0,
                "rejected": 0, "relationships": 0, "ai_uncertain": 0, "conflicts": 0,
            }
            label_counter: dict[str, int] = {}
            if include_summary:
                counts["relationships"] = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM kg_relationships WHERE status IN ('active', 'pending')"
                    ).fetchone()[0]
                )
                counts["rejected"] = int(
                    conn.execute("SELECT COUNT(*) FROM kg_nodes WHERE status = 'rejected'").fetchone()[0]
                )
                rows = conn.execute(
                    "SELECT status, label, ai_verdict, id, conflicts_json FROM kg_nodes WHERE status IN ('active', 'pending')"
                ).fetchall()
                counts["all"] = len(rows)
                for row in rows:
                    if row["status"] == "pending":
                        counts["pending"] += 1
                        if str(row["ai_verdict"] or "") == "uncertain":
                            counts["ai_uncertain"] += 1
                    else:
                        counts["active"] += 1
                    if str(row["id"]) in node_sync:
                        counts["synced"] += 1
                    else:
                        counts["unsynced"] += 1
                    raw_conflicts = self.db.json_loads(row["conflicts_json"], {})
                    if isinstance(raw_conflicts, dict) and any(
                        isinstance(opts, list) and len(opts) >= 2 for opts in raw_conflicts.values()
                    ):
                        counts["conflicts"] += 1
                    stat_label = str(row["label"] or "")
                    if stat_label:
                        label_counter[stat_label] = label_counter.get(stat_label, 0) + 1
            elif True:
                # include_summary=False 的旧语义：counts 除 total 各项为 0 之外，
                # 「all」仍取在库数（页脚「共 N 条」之外的顶部计数不依赖筛选）。
                counts["all"] = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM kg_nodes WHERE status IN ('active', 'pending')"
                    ).fetchone()[0]
                )

            # ── 筛选与分页：能下推到 SQL 的都下推 ──────────────────────────
            where: list[str] = ["n.status = 'rejected'"] if rejected_view else ["n.status IN ('active', 'pending')"]
            params: list[Any] = []
            if status_norm == "pending":
                where.append("n.status = 'pending'")
            if ai_verdict:
                where.append("lower(COALESCE(n.ai_verdict, '')) = ?")
                params.append(ai_verdict.strip().lower())
            if label_norm:
                where.append("lower(n.label) = ?")
                params.append(label_norm)
            if doc_norm:
                where.append("(n.doc_id = ? OR COALESCE(n.source_doc_ids_json, '') LIKE ?)")
                params.extend([doc_norm, f'%"{doc_norm}"%'])
            if excl_norm:
                where.append("n.id <> ?")
                params.append(excl_norm)
            if kw_norm:
                where.append(
                    "(lower(n.name) LIKE ? OR lower(COALESCE(n.dict_term_code, '')) LIKE ? "
                    "OR lower(COALESCE(n.code, '')) LIKE ?)"
                )
                params.extend([f"%{kw_norm}%"] * 3)
            if unattached_only and not rejected_view:
                all_nodes_snap, all_rels_snap, _ = self._load_graph_skeleton(conn)
                reachable_ids = self._compute_reachable_from_any_disease(all_nodes_snap, all_rels_snap, max_depth=4)
                unattached_ids = sorted(nid for nid in all_nodes_snap if nid not in reachable_ids)
                if unattached_ids:
                    conn.execute(
                        "CREATE TEMP TABLE IF NOT EXISTS _unattached_ids(v TEXT PRIMARY KEY) WITHOUT ROWID"
                    )
                    conn.execute("DELETE FROM _unattached_ids")
                    conn.executemany(
                        "INSERT OR IGNORE INTO _unattached_ids VALUES (?)",
                        [(v,) for v in unattached_ids],
                    )
                    where.append("n.id IN (SELECT v FROM _unattached_ids)")
                else:
                    where.append("0")
            if status_norm in ("synced", "unsynced"):
                if node_sync:
                    # 已同步 id 用临时表连接，避开 IN 列表的 SQL 参数上限
                    conn.execute(
                        "CREATE TEMP TABLE IF NOT EXISTS _synced_ids(v TEXT PRIMARY KEY) WITHOUT ROWID"
                    )
                    conn.execute("DELETE FROM _synced_ids")
                    conn.executemany(
                        "INSERT OR IGNORE INTO _synced_ids VALUES (?)",
                        [(v,) for v in sorted(node_sync)],
                    )
                    where.append(
                        "n.id IN (SELECT v FROM _synced_ids)"
                        if status_norm == "synced"
                        else "n.id NOT IN (SELECT v FROM _synced_ids)"
                    )
                else:
                    # 没有任何同步记录：synced 视图为空，unsynced 等价于全部
                    where.append("0" if status_norm == "synced" else "1")

            where_sql = " AND ".join(where)
            total = int(
                conn.execute(f"SELECT COUNT(*) FROM kg_nodes n WHERE {where_sql}", params).fetchone()[0]
            )
            # 排序与原列表一致：有标准编码优先 → 可信度降序 → 字典码优先 → 疾病优先 → 时间倒序。
            # `_rowid_` 做稳定并列序（行入库顺序，同分时先入库在前），原实现按 id 排序近似同义。
            order_sql = (
                "(CASE WHEN COALESCE(n.dict_term_code, '') <> '' THEN 0 ELSE "
                "(CASE WHEN COALESCE(n.code, '') <> '' OR lower(n.properties_json) LIKE '%\"code\"%' "
                "OR lower(n.properties_json) LIKE '%\"dicttermcode\"%' OR lower(n.properties_json) LIKE '%\"icd10\"%' "
                "THEN 0 ELSE 1 END) END), "
                "CAST(ROUND(COALESCE(n.quality_score, 1.0) * 100) AS INTEGER) DESC, "
                "(CASE WHEN COALESCE(n.dict_term_code, '') <> '' THEN 0 ELSE 1 END), "
                "(CASE WHEN lower(n.label) = 'disease' THEN 0 ELSE 1 END), "
                "n.created_at DESC, n._rowid_ ASC"
            )
            offset = (safe_page - 1) * safe_size
            page_rows = [
                dict(r) for r in conn.execute(
                    f"SELECT n.* FROM kg_nodes n WHERE {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                    [*params, safe_size, offset],
                ).fetchall()
            ]
            page_raws = page_rows

            # 仅为当前页的 N 个节点统计关联关系数和问题关系数
            rel_counts: dict[str, int] = {}
            rel_issue_counts: dict[str, int] = {}
            related_node_counts: dict[str, int] = {}
            page_ids = [str(r["id"]) for r in page_raws]
            if page_ids and include_summary:
                ph = ",".join("?" * len(page_ids))
                seen_per_node: dict[str, set[str]] = {pid: set() for pid in page_ids}
                neighbor_ids: dict[str, set[str]] = {pid: set() for pid in page_ids}
                page_id_set = set(page_ids)
                for rr in conn.execute(
                    f"SELECT id, start_node_id, end_node_id, status, quality_flags, kg_context_issue(evidence_json, relation_type, doc_id, start_node_name, end_node_name, properties_json) AS context_issue "
                    f"FROM kg_relationships "
                    f"WHERE status IN ('active', 'pending') "
                    f"AND (start_node_id IN ({ph}) OR end_node_id IN ({ph}))",
                    tuple(page_ids) + tuple(page_ids),
                ).fetchall():
                    rid = str(rr["id"])
                    r_flags = _parse_flags(self.db, rr["quality_flags"])
                    r_has_issue = rr["context_issue"] or _classify_rel_issues(str(rr["status"] or ""), r_flags)[0]
                    start_id, end_id = str(rr["start_node_id"]), str(rr["end_node_id"])
                    for pid in (start_id, end_id):
                        if pid in page_id_set and rid not in seen_per_node[pid]:
                            seen_per_node[pid].add(rid)
                            rel_counts[pid] = rel_counts.get(pid, 0) + 1
                            if r_has_issue:
                                rel_issue_counts[pid] = rel_issue_counts.get(pid, 0) + 1
                    if start_id in page_id_set and end_id != start_id:
                        neighbor_ids[start_id].add(end_id)
                    if end_id in page_id_set and start_id != end_id:
                        neighbor_ids[end_id].add(start_id)
                # 与单节点详情的 related_nodes_count 同口径：只统计 active/pending 的对端节点
                all_neighbors = set().union(*neighbor_ids.values()) if neighbor_ids else set()
                alive_neighbors: set[str] = set()
                if all_neighbors:
                    nph = ",".join("?" * len(all_neighbors))
                    alive_neighbors = {
                        str(row["id"])
                        for row in conn.execute(
                            f"SELECT id FROM kg_nodes WHERE id IN ({nph}) AND status IN ('active', 'pending')",
                            tuple(all_neighbors),
                        ).fetchall()
                    }
                for pid, ids in neighbor_ids.items():
                    related_node_counts[pid] = len(ids & alive_neighbors)

            items = []
            for raw in page_raws:
                hydrated = self._hydrate_node_row(raw, node_sync)
                nid = str(hydrated["id"])
                hydrated["relation_count"] = rel_counts.get(nid, 0)
                hydrated["relation_issue_count"] = rel_issue_counts.get(nid, 0)
                hydrated["related_node_count"] = related_node_counts.get(nid, 0)
                items.append(hydrated)

        label_counts = [
            {"label": lbl, "count": cnt}
            for lbl, cnt in sorted(label_counter.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        return {
            "items": items,
            "total": total,
            "page": safe_page,
            "page_size": safe_size,
            "counts": counts,
            "label_counts": label_counts,
        }

    def get_kg_node_detail(self, node_id: str) -> dict[str, Any]:
        """单节点完整详情 + 关联节点/关系/标准/规则计数（审核工作台入口）。"""
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM kg_nodes WHERE id = ? AND status IN ('active', 'pending')",
                (node_id,),
            ).fetchone()
            if row is None:
                raise KeyError(node_id)

            node_sync, _ = self._load_sync_maps(conn)
            doc_titles = self._load_doc_title_map(conn)

            # 仅查当前单个节点的多文档来源快照
            sources: list[dict[str, Any]] = []
            try:
                if ensure_source_tables_exist(conn):
                    for sr in conn.execute(
                        "SELECT doc_id, name, dict_term_code, properties_json, evidence_json, "
                        "quality_score, source_section, doc_year, updated_at "
                        "FROM kg_node_sources WHERE node_id = ? AND status IN ('active', 'pending') "
                        "ORDER BY doc_year DESC, quality_score DESC, updated_at DESC",
                        (node_id,),
                    ).fetchall():
                        did = str(sr["doc_id"] or "")
                        sources.append({
                            "doc_id": did,
                            "doc_title": doc_titles.get(did) or did,
                            "doc_year": int(sr["doc_year"] or 0),
                            "name": str(sr["name"] or ""),
                            "dict_term_code": str(sr["dict_term_code"] or ""),
                            "properties": self.db.json_loads(sr["properties_json"], {}) or {},
                            "evidence": self.db.json_loads(sr["evidence_json"], {}) or {},
                            "quality_score": float(sr["quality_score"] or 0.0),
                            "source_section": str(sr["source_section"] or ""),
                            "updated_at": str(sr["updated_at"] or ""),
                        })
            except Exception:
                sources = []

            node = self._hydrate_node_row(dict(row), node_sync, sources=sources)

            # 统计连接的关系与关联节点计数（轻量 SQL，仅当前节点 1-hop）
            rel_rows = conn.execute(
                "SELECT id, start_node_id, end_node_id, status, quality_flags, kg_context_issue(evidence_json, relation_type, doc_id, start_node_name, end_node_name, properties_json) AS context_issue "
                "FROM kg_relationships "
                "WHERE status IN ('active', 'pending') AND (start_node_id = ? OR end_node_id = ?)",
                (node_id, node_id),
            ).fetchall()

            seen_rel_ids: set[str] = set()
            relations_count = 0
            relations_issue_count = 0
            neighbor_ids: set[str] = set()
            for rr in rel_rows:
                rid = str(rr["id"])
                if rid in seen_rel_ids:
                    continue
                seen_rel_ids.add(rid)
                relations_count += 1
                r_flags = _parse_flags(self.db, rr["quality_flags"])
                r_has_issue = rr["context_issue"] or _classify_rel_issues(str(rr["status"] or ""), r_flags)[0]
                if r_has_issue:
                    relations_issue_count += 1
                other_id = (
                    str(rr["end_node_id"])
                    if str(rr["start_node_id"]) == node_id
                    else str(rr["start_node_id"])
                )
                if other_id and other_id != node_id:
                    neighbor_ids.add(other_id)

            related_nodes_count = 0
            related_nodes_issue_count = 0
            if neighbor_ids:
                ph = ",".join("?" * len(neighbor_ids))
                for nr in conn.execute(
                    f"SELECT id, status, quality_flags, conflicts_json FROM kg_nodes "
                    f"WHERE id IN ({ph}) AND status IN ('active', 'pending')",
                    tuple(neighbor_ids),
                ).fetchall():
                    related_nodes_count += 1
                    n_flags = _parse_flags(self.db, nr["quality_flags"])
                    n_conflicts = self.db.json_loads(nr["conflicts_json"], {})
                    if not isinstance(n_conflicts, dict):
                        n_conflicts = {}
                    has_hard, _, _, _ = _classify_node_issues(
                        str(nr["status"] or ""), n_flags, n_conflicts
                    )
                    if has_hard:
                        related_nodes_issue_count += 1

            is_disease = str(node.get("label") or "").strip().lower() == "disease"
            disease_code = ""
            standards_count = 0
            rules_count = 0
            if is_disease:
                disease_code, _ = _extract_node_code(node, node["properties"])
                if disease_code:
                    try:
                        standards_count = int(
                            conn.execute(
                                "SELECT COUNT(*) FROM basis_standards WHERE disease_code = ? AND status != 'rejected'",
                                (disease_code,),
                            ).fetchone()[0]
                        )
                    except Exception:
                        standards_count = 0
                    try:
                        rules_count = int(
                            conn.execute(
                                "SELECT COUNT(*) FROM generated_rules WHERE disease_code = ? AND status != 'rejected'",
                                (disease_code,),
                            ).fetchone()[0]
                        )
                    except Exception:
                        rules_count = 0

        hard_flags = [flag for flag in _parse_flags(self.db, node.get("quality_flags")) if flag in HARD_NODE_ISSUE_FLAGS]
        node["doc_title"] = doc_titles.get(str(node.get("doc_id") or ""), "")
        return {
            "node": node,
            "summary": {
                "pending_issue_count": len(_node_review_issues(node, hard_flags)) + related_nodes_issue_count + relations_issue_count,
                "related_nodes_count": related_nodes_count,
                "related_nodes_issue_count": related_nodes_issue_count,
                "relations_count": relations_count,
                "relations_issue_count": relations_issue_count,
                "is_disease": is_disease,
                "disease_code": disease_code,
                "standards_count": standards_count,
                "rules_count": rules_count,
            },
        }

    def list_kg_node_review_issues(
        self,
        node_id: str,
        *,
        page: int = 1,
        page_size: int = DEFAULT_GRAPH_PAGE_SIZE,
        kind: str | None = None,
        issue: str | None = None,
        keyword: str | None = None,
    ) -> dict[str, Any]:
        detail = self.get_kg_node_detail(node_id)
        node = detail["node"]
        items: list[dict[str, Any]] = []

        def add(kind: str, target: dict[str, Any], name: str, codes: list[str], prop: str = "", source: str = "") -> None:
            items.append({
                "id": f"{kind}:{target['id']}:{codes[0]}:{prop}",
                "kind": kind,
                "target_id": target["id"],
                "name": name,
                "issues": codes,
                "property_key": prop,
                "source": source,
                "relation": target if kind == "relation" else None,
            })

        if kind in (None, "node"):
            hard_flags = [flag for flag in _parse_flags(self.db, node.get("quality_flags")) if flag in HARD_NODE_ISSUE_FLAGS]
            sources = node.get("sources") or []
            source = "、".join(dict.fromkeys(str(row.get("doc_title") or "") for row in sources if row.get("doc_title"))) or node["doc_title"]
            for code, prop in _node_review_issues(node, hard_flags):
                add("node", node, str(node.get("name") or ""), [code], prop, source)

        if kind in (None, "related_node"):
            related = self.list_kg_node_related_nodes(node_id, scope="issues", all_rows=True)
            for entry in related["items"]:
                target = entry["node"]
                codes = entry["hard_issue_flags"] + (["multi_doc_conflict"] if entry["conflict_count"] else [])
                source = next((link["doc_title"] for link in entry["relations"] if link.get("doc_title")), "")
                add("related_node", target, str(target.get("name") or ""), codes or ["pending"], source=source)

        if kind in (None, "relation"):
            relations = self.list_kg_node_relationships(node_id, scope="issues", all_rows=True)
            for relation in relations["items"]:
                left = relation.get("start_node_name") or relation["start_node_id"]
                right = relation.get("end_node_name") or relation["end_node_id"]
                name = f"{left} → {relation['relation_display_name']} → {right}"
                add("relation", relation, name, relation["issue_flags"] or ["pending"], source=relation.get("doc_title") or "")

        issue_types = sorted({code for item in items for code in item["issues"]})
        query = (keyword or "").strip().casefold()
        filtered = [
            item for item in items
            if (not issue or issue in item["issues"])
            and (not query or query in " ".join([item["name"], item["property_key"], item["source"], *item["issues"]]).casefold())
        ]
        size = max(1, min(200, int(page_size or DEFAULT_GRAPH_PAGE_SIZE)))
        page = max(1, int(page or 1))
        start = (page - 1) * size
        return {
            "items": filtered[start : start + size],
            "total": len(filtered),
            "issue_types": issue_types,
        }

    def list_kg_node_related_nodes(
        self,
        node_id: str,
        *,
        page: int = 1,
        page_size: int = DEFAULT_GRAPH_PAGE_SIZE,
        scope: str = "all",
        label: str | None = None,
        keyword: str | None = None,
        node_ids: list[str] | None = None,
        all_rows: bool = False,
    ) -> dict[str, Any]:
        """单节点的「关联节点」后端分页查询，含类别计数与中文关系名。"""
        safe_page = max(1, int(page or 1))
        safe_size = max(1, min(200, int(page_size or DEFAULT_GRAPH_PAGE_SIZE)))
        scope_norm = (scope or "all").strip().lower()
        label_norm = (label or "").strip().lower()
        kw_norm = (keyword or "").strip().lower()

        with self.db.connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM kg_nodes WHERE id = ? AND status IN ('active', 'pending')",
                (node_id,),
            ).fetchone()
            if exists is None:
                raise KeyError(node_id)

            node_sync, _ = self._load_sync_maps(conn)
            doc_titles = self._load_doc_title_map(conn)
            rel_name_map = self._load_relation_name_map(conn)

            rel_rows = conn.execute(
                "SELECT * FROM kg_relationships "
                "WHERE status IN ('active', 'pending') AND (start_node_id = ? OR end_node_id = ?)",
                (node_id, node_id),
            ).fetchall()

            grouped_rels: dict[str, dict[str, dict[str, Any]]] = {}
            for rr in rel_rows:
                r = dict(rr)
                is_out = str(r.get("start_node_id") or "") == node_id
                direction = "outbound" if is_out else "inbound"
                other_id = str(r.get("end_node_id") if is_out else r.get("start_node_id") or "")
                if not other_id or other_id == node_id:
                    continue
                rid = str(r.get("id") or "")
                bucket = grouped_rels.setdefault(other_id, {})
                if rid in bucket:
                    continue
                rel_type = str(r.get("relation_type") or "")
                rel_display = _resolve_relation_display_name(
                    rel_type, str(r.get("relation_name") or ""), rel_name_map
                )
                r_flags = _parse_flags(self.db, r.get("quality_flags"))
                live_flags = live_context_flags(conn, rel_type, r["doc_id"], r["start_node_name"],
                                                r["end_node_name"], r["evidence_json"], r["properties_json"])
                r_flags.extend(f for f in live_flags if f not in r_flags)
                r_has_issue, r_issue_flags = _classify_rel_issues(str(r.get("status") or ""), r_flags)
                did = str(r.get("doc_id") or "")
                bucket[rid] = {
                    "id": rid,
                    "direction": direction,
                    "relation_type": rel_type,
                    "relation_name": rel_display,
                    "status": str(r.get("status") or "active"),
                    "quality_flags": r_flags,
                    "has_issue": r_has_issue,
                    "issue_flags": r_issue_flags,
                    "doc_id": did or None,
                    "doc_title": doc_titles.get(did) or "",
                    "evidence_json": r.get("evidence_json"),
                }

            neighbor_ids = list(grouped_rels.keys())
            neighbor_rows: list[dict[str, Any]] = []
            if neighbor_ids:
                ph = ",".join("?" * len(neighbor_ids))
                neighbor_rows = [
                    dict(nr)
                    for nr in conn.execute(
                        f"SELECT * FROM kg_nodes WHERE id IN ({ph}) AND status IN ('active', 'pending')",
                        tuple(neighbor_ids),
                    ).fetchall()
                ]

        entries: list[dict[str, Any]] = []
        category_counter: dict[str, int] = {}
        issue_total = 0

        for raw in neighbor_rows:
            hydrated = self._hydrate_node_row(raw, node_sync)
            nid = str(hydrated["id"])
            rels = list(grouped_rels.get(nid, {}).values())
            n_flags = _parse_flags(self.db, hydrated.get("quality_flags"))
            has_hard, hard_flags, soft_flags, conflict_count = _classify_node_issues(
                str(hydrated.get("status") or ""),
                n_flags,
                hydrated["conflicts"],
            )
            rel_issue_count = sum(1 for r in rels if r["has_issue"])
            code, code_from_dict = _extract_node_code(hydrated, hydrated["properties"])
            filled_prop_count = sum(
                1 for v in hydrated["properties"].values() if str(v or "").strip()
            )
            qscore = hydrated.get("quality_score")
            score_pct = round((float(qscore) if isinstance(qscore, (int, float)) else 1.0) * 100)

            n_label = str(hydrated.get("label") or "")
            if n_label:
                category_counter[n_label] = category_counter.get(n_label, 0) + 1
            if has_hard:
                issue_total += 1

            entries.append({
                "node": hydrated,
                "relations": rels,
                "has_hard_issue": has_hard,
                "hard_issue_flags": hard_flags,
                "soft_hint_flags": soft_flags,
                "rel_issue_count": rel_issue_count,
                "conflict_count": conflict_count,
                "code": code,
                "code_from_dict": code_from_dict,
                "filled_prop_count": filled_prop_count,
                "score": score_pct,
            })

        total_all = len(entries)

        targets = set(node_ids or [])
        filtered = []
        for entry in entries:
            if targets and entry["node"]["id"] not in targets:
                continue
            if scope_norm == "issues" and not entry["has_hard_issue"]:
                continue
            if label_norm and str(entry["node"].get("label") or "").lower() != label_norm:
                continue
            if kw_norm:
                rel_hay = " ".join(
                    f"{r['relation_name']} {r['relation_type']}" for r in entry["relations"]
                )
                hay = " ".join([
                    str(entry["node"].get("name") or ""),
                    entry["code"],
                    str(entry["node"].get("label") or ""),
                    rel_hay,
                    " ".join(entry["hard_issue_flags"]),
                ]).lower()
                if kw_norm not in hay:
                    continue
            filtered.append(entry)

        filtered.sort(
            key=lambda e: (
                0 if e["has_hard_issue"] else 1,
                0 if e["rel_issue_count"] > 0 else 1,
                str(e["node"].get("label") or ""),
                str(e["node"].get("name") or ""),
                str(e["node"]["id"]),
            )
        )

        total = len(filtered)
        offset = (safe_page - 1) * safe_size
        page_items = filtered if all_rows else filtered[offset : offset + safe_size]

        category_counts = [
            {"label": lbl, "count": cnt}
            for lbl, cnt in sorted(category_counter.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        return {
            "items": page_items,
            "total": total,
            "total_all": total_all,
            "issue_total": issue_total,
            "category_counts": category_counts,
            "page": safe_page,
            "page_size": safe_size,
        }

    def list_kg_node_relationships(
        self,
        node_id: str,
        *,
        page: int = 1,
        page_size: int = DEFAULT_GRAPH_PAGE_SIZE,
        scope: str = "all",
        relation_type: str | None = None,
        keyword: str | None = None,
        direction: str | None = None,
        relation_id: str | None = None,
        status: str | None = None,
        all_rows: bool = False,
    ) -> dict[str, Any]:
        """单节点的「关联关系维护」后端分页查询，附带对端节点摘要与模板中文关系名。"""
        safe_page = max(1, int(page or 1))
        safe_size = max(1, min(200, int(page_size or DEFAULT_GRAPH_PAGE_SIZE)))
        scope_norm = (scope or "all").strip().lower()
        rel_type_norm = (relation_type or "").strip()
        kw_norm = (keyword or "").strip().lower()

        def read_json(raw: Any) -> Any:
            try:
                return self.db.json_loads(raw, None)
            except (ValueError, TypeError):
                return None

        with self.db.connect() as conn:
            exists = conn.execute(
                "SELECT id, name, label, status, dict_term_code, properties_json "
                "FROM kg_nodes WHERE id = ? AND status IN ('active', 'pending')",
                (node_id,),
            ).fetchone()
            if exists is None:
                raise KeyError(node_id)

            node_sync, rel_sync = self._load_sync_maps(conn)
            doc_titles = self._load_doc_title_map(conn)
            rel_name_map = self._load_relation_name_map(conn)

            # Ordinary tabs page over a compact SQL projection. Only the page
            # needs full evidence, aliases, review tokens and literal screening.
            # Grouping, full-text search and literal matching need the full set.
            paged = not (all_rows or kw_norm or scope_norm in {"evidence", "literal"})
            if paged:
                conn.create_function("review_state", 2, support_status)
                conn.create_function("review_issue", 2, lambda state, flags:
                                     _classify_rel_issues(state, _parse_flags(self.db, flags))[0])
                conn.create_function("review_name", 2, lambda code, stored:
                                     _resolve_relation_display_name(code, stored, rel_name_map))
                conn.execute("""
                    CREATE TEMP TABLE relation_index AS
                    SELECT r.id, r.status, r.relation_type, review_name(r.relation_type,r.relation_name) AS display,
                           review_issue(r.status,r.quality_flags) AS issue,
                           review_state(r.evidence_json,r.relation_type) AS support,
                           kg_context_issue(r.evidence_json,r.relation_type,r.doc_id,r.start_node_name,
                                            r.end_node_name,r.properties_json) AS context_issue,
                           CASE WHEN r.start_node_id=:node THEN 'outbound' ELSE 'inbound' END AS direction,
                           COALESCE(NULLIF(n.name,''), CASE WHEN r.start_node_id=:node THEN r.end_node_name ELSE r.start_node_name END, '') AS other_name,
                           (n.status='active' AND :active AND r.status='active') AS ready
                    FROM kg_relationships r
                    LEFT JOIN kg_nodes n ON n.id=CASE WHEN r.start_node_id=:node
                        THEN r.end_node_id ELSE r.start_node_id END AND n.status IN ('active','pending')
                    WHERE r.status IN ('active','pending') AND (r.start_node_id=:node OR r.end_node_id=:node)
                """, {"node": node_id, "active": exists["status"] == "active"})
                conn.execute("UPDATE relation_index SET issue=1, support=CASE WHEN support IN ('SUPPORTED','LEGACY') "
                             "THEN 'INSUFFICIENT' ELSE support END WHERE context_issue")
                usable = "support='SUPPORTED' AND ready"
                unsupported = "support NOT IN ('SUPPORTED','LEGACY')"
                stats = dict(conn.execute(
                    f"SELECT COUNT(*) total_all, COUNT(*) FILTER(WHERE issue) issue_total, "
                    f"COUNT(*) FILTER(WHERE {usable}) usable_total, "
                    f"COUNT(*) FILTER(WHERE {unsupported}) unsupported_total FROM relation_index"
                ).fetchone())
                totals = []
                for code, display, count in conn.execute(
                    "SELECT relation_type,MIN(display),COUNT(*) FROM relation_index "
                    "WHERE relation_type!='' GROUP BY relation_type ORDER BY COUNT(*) DESC, relation_type"
                ):
                    name = _resolve_relation_display_name(code, "", rel_name_map)
                    totals.append({"code": code, "name": display if name == code else name, "count": count})
                conditions = [{"issues": "issue", "usable": usable, "unsupported": unsupported}.get(scope_norm, "1")]
                params = []
                for field, value in (("id", relation_id), ("relation_type", rel_type_norm),
                                     ("status", status), ("direction", direction)):
                    if value:
                        conditions.append(field + "=?")
                        params.append(value)
                where = " AND ".join(conditions)
                stats["total"] = conn.execute("SELECT COUNT(*) FROM relation_index WHERE " + where, params).fetchone()[0]
                stats["relation_type_counts"] = totals
                raw_rels = [dict(r) for r in conn.execute(
                    f"SELECT r.* FROM (SELECT id FROM relation_index WHERE {where} "
                    "ORDER BY issue DESC, display, other_name, id LIMIT ? OFFSET ?) page "
                    "JOIN kg_relationships r ON r.id=page.id",
                    [*params, safe_size, (safe_page - 1) * safe_size],
                )]
            else:
                raw_rels = [dict(r) for r in conn.execute(
                    "SELECT * FROM kg_relationships "
                    "WHERE status IN ('active', 'pending') AND (start_node_id = ? OR end_node_id = ?)",
                    (node_id, node_id),
                )]

            endpoint_ids: set[str] = set()
            for r in raw_rels:
                r["_live_flags"] = live_context_flags(
                    conn, r["relation_type"], r["doc_id"], r["start_node_name"], r["end_node_name"],
                    r["evidence_json"], r["properties_json"],
                )
                for eid in (str(r.get("start_node_id") or ""), str(r.get("end_node_id") or "")):
                    if eid and eid != node_id:
                        endpoint_ids.add(eid)

            current = dict(exists)
            endpoint_map: dict[str, dict[str, Any]] = {node_id: current}
            current_props = read_json(current.get("properties_json"))
            aliases = {node_id: current_props.get("aliases") if isinstance(current_props, dict) else None}
            if endpoint_ids:
                ph = ",".join("?" * len(endpoint_ids))
                for nr in conn.execute(
                    f"SELECT id, name, label, code, dict_term_code, status, properties_json "
                    f"FROM kg_nodes WHERE id IN ({ph}) AND status IN ('active', 'pending')",
                    tuple(endpoint_ids),
                ).fetchall():
                    nd = dict(nr)
                    props = read_json(nd.get("properties_json"))
                    if not isinstance(props, dict):
                        props = {}
                    std_code, from_dict = _extract_node_code(nd, props)
                    nid = str(nd["id"])
                    aliases[nid] = props.get("aliases")
                    endpoint_map[nid] = {
                        "id": nid,
                        "name": str(nd.get("name") or ""),
                        "label": str(nd.get("label") or ""),
                        "dict_term_code": str(nd.get("dict_term_code") or ""),
                        "code": std_code,
                        "code_from_dict": from_dict,
                        "status": str(nd.get("status") or "active"),
                        "is_synced": nid in node_sync,
                    }

        items_all: list[dict[str, Any]] = []
        citation_keys: dict[str, tuple] = {}
        seen_ids: set[str] = set()
        type_counter: dict[str, tuple[str, int]] = {}
        issue_total = 0

        for r in raw_rels:
            rid = str(r.get("id") or "")
            if not rid or rid in seen_ids:
                continue
            seen_ids.add(rid)
            is_out = str(r.get("start_node_id") or "") == node_id
            other_id = str(r.get("end_node_id") if is_out else r.get("start_node_id") or "")
            other_node = endpoint_map.get(other_id)

            rel_type = str(r.get("relation_type") or "")
            display_name = _resolve_relation_display_name(
                rel_type, str(r.get("relation_name") or ""), rel_name_map
            )
            r["_raw_review"] = (r.get("properties_json"), r.get("quality_flags"))
            raw_props = read_json(r.pop("properties_json", "{}"))
            props = raw_props if isinstance(raw_props, dict) else {}
            r_flags = _parse_flags(self.db, r.get("quality_flags"))
            live_flags = r.pop("_live_flags")
            r_flags.extend(f for f in live_flags if f not in r_flags)
            if live_flags:
                r["quality_score"] = min(float(r.get("quality_score") or 0), .6)
            has_issue, issue_flags = _classify_rel_issues(str(r.get("status") or ""), r_flags)
            did = str(r.get("doc_id") or "")

            if rel_type:
                if rel_type not in type_counter:
                    type_name = _resolve_relation_display_name(rel_type, "", rel_name_map)
                    type_counter[rel_type] = (type_name if type_name != rel_type else display_name, 0)
                type_name, count = type_counter[rel_type]
                type_counter[rel_type] = (type_name, count + 1)
            if has_issue:
                issue_total += 1

            r["direction"] = "outbound" if is_out else "inbound"
            r["relation_display_name"] = display_name
            r["properties"] = props
            r["quality_flags"] = r_flags
            r["has_issue"] = has_issue
            r["issue_flags"] = issue_flags
            r["doc_title"] = doc_titles.get(did) or ""
            r["is_synced"] = rid in rel_sync
            r["synced_at"] = rel_sync.get(rid)
            r["other_node"] = other_node
            start_id, end_id = r["start_node_id"], r["end_node_id"]
            evidence = read_json(r.get("evidence_json"))
            r["support_status"] = support_status(evidence, rel_type)
            if live_flags and r["support_status"] in ("SUPPORTED", "LEGACY"):
                r["support_status"] = "INSUFFICIENT"
            r["usable"] = (r["support_status"] == "SUPPORTED" and r.get("status") == "active"
                           and all(endpoint_map.get(nid, {}).get("status") == "active" for nid in (start_id, end_id)))
            if scope_norm == "evidence":
                citation_keys[rid] = citation_key(r, evidence)
            r["screen_reason"] = screen_relation(
                r, endpoint_map.get(start_id), endpoint_map.get(end_id),
                evidence, raw_props,
                aliases.get(start_id), aliases.get(end_id),
            )
            items_all.append(r)

        total_all = len(items_all)

        filtered = []
        for item in items_all:
            if scope_norm == "usable" and not item["usable"]:
                continue
            if scope_norm == "unsupported" and item["support_status"] not in (
                "PARTIALLY_SUPPORTED", "INSUFFICIENT", "UNVERIFIED", "CONFLICTED",
            ):
                continue
            if scope_norm == "literal" and item["screen_reason"]:
                continue
            if relation_id and item["id"] != relation_id:
                continue
            if direction and item["direction"] != direction:
                continue
            if status and item["status"] != status:
                continue
            if scope_norm == "issues" and not item["has_issue"]:
                continue
            if rel_type_norm and str(item.get("relation_type") or "") != rel_type_norm:
                continue
            if kw_norm:
                other = item.get("other_node") or {}
                hay = " ".join([
                    str(other.get("name") or ""),
                    str(other.get("code") or ""),
                    str(item.get("start_node_name") or ""),
                    str(item.get("end_node_name") or ""),
                    str(item.get("relation_display_name") or ""),
                    str(item.get("relation_type") or ""),
                    str(item.get("evidence_json") or ""),
                    str(item.get("doc_title") or ""),
                    " ".join(str(v) for v in (item.get("properties") or {}).values()),
                ]).lower()
                if kw_norm not in hay:
                    continue
            filtered.append(item)

        filtered.sort(
            key=lambda it: (
                0 if it["has_issue"] else 1,
                str(it.get("relation_display_name") or ""),
                str((it.get("other_node") or {}).get("name") or (it.get("end_node_name") if it.get("direction") == "outbound" else it.get("start_node_name")) or ""),
                str(it["id"]),
            )
        )

        group_total = None
        if scope_norm == "evidence":
            # Group after filtering but before pagination. The group containing
            # the highest-priority issue stays first. Each page still has a cap.
            grouped: dict[tuple, list[dict[str, Any]]] = {}
            for item in filtered:
                grouped.setdefault(citation_keys[item["id"]], []).append(item)
            group_total = len(grouped)
            filtered = []
            for number, group in enumerate(grouped.values(), 1):
                for index, item in enumerate(group, 1):
                    item["citation_group"] = number
                    item["citation_position"] = index
                    item["citation_count"] = len(group)
                    filtered.append(item)

        total = len(filtered)
        offset = (safe_page - 1) * safe_size
        page_items = filtered if all_rows or paged else filtered[offset : offset + safe_size]
        for item in page_items:
            properties_json, quality_flags = item.pop("_raw_review")
            item["review_token"] = review_token({**item, "properties_json": properties_json, "quality_flags": quality_flags})
        if paged:
            return {**stats, "items": page_items, "page": safe_page, "page_size": safe_size, "citation_total": None}

        relation_type_counts = [
            {"code": code, "name": name, "count": cnt}
            for code, (name, cnt) in sorted(
                type_counter.items(), key=lambda kv: (-kv[1][1], kv[0])
            )
        ]
        return {
            "items": page_items,
            "total": total,
            "total_all": total_all,
            "citation_total": group_total,
            "usable_total": sum(item["usable"] for item in items_all),
            "unsupported_total": sum(item["support_status"] not in ("SUPPORTED", "LEGACY") for item in items_all),
            "literal_total": sum(not item["screen_reason"] for item in items_all),
            "issue_total": issue_total,
            "relation_type_counts": relation_type_counts,
            "page": safe_page,
            "page_size": safe_size,
        }
