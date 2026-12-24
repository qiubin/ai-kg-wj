"""DiseasePanoramaMixin：专病总览列表、多跳全景子图与按需邻居扩展查询。

面向「首屏病种列表 → 点进 Neo4j 风格逐层展开图谱工作台」设计：
- list_disease_overview：返回每个病种 1~4 跳全景统计、标准/规则数、汇总待审数、挂码率与同文档关联病种；
- get_disease_subgraph：从 1 个或多个病种出发，沿非疾病中介节点做受控多跳 BFS（1~4 跳），
  一次返回完整子图节点、边、单项标准与组合规则，彻底打通
  `疾病 → 治疗方案 → 药品/检验/检查/手术 → 用药方案 → 适用人群/不良反应` 与 `依据 → 标准 → 规则` 链路；
- get_node_neighbors_graph：支持在图谱画布上点击任意节点按需拉取其跨病种邻居，做到点哪里都能继续展开。
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from app.services.knowledge_center.graph_consolidation import (
    DISEASE_CONTEXTUAL_PROP_KEYS,
    ensure_source_tables_exist,
)
from app.services.knowledge_center.graph_queries import (
    HARD_NODE_ISSUE_FLAGS,
    _classify_node_issues,
    _classify_rel_issues,
    _extract_node_code,
    _parse_flags,
    _resolve_relation_display_name,
)

# 临床维度归类（用于首屏概览与图谱初始聚合气泡）
DIMENSION_LABELS: dict[str, set[str]] = {
    "basis": {"LabBasis", "ExamBasis"},
    "plan": {"TREATMENT_PALN", "TreatmentPlan"},
    "drug": {"Drug", "DosageRegimen", "AdverseReaction", "PopulationStratum"},
    "symptom": {"Symptom"},
    "complication": {"Complication"},
    "exam_image": {"EXAM_PLAN", "Check", "LabCheck", "Imageology"},
    "treatment_op": {"Treatment", "Operation"},
    "guide_other": {
        "CLINICAL_GUIDELINES",
        "TREATMENT_MANAGEMENT",
        "AssessmentScale",
        "RehabPrescription",
        "NursingIntervention",
        "Alias",
    },
}

# 需要字典挂码的临床核心实体（挂码率口径与业务契约一致，排除纯文本容器类）
NON_CODABLE_LABELS = frozenset({
    "TREATMENT_PALN",
    "TreatmentPlan",
    "TREATMENT_MANAGEMENT",
    "EXAM_PLAN",
    "CLINICAL_GUIDELINES",
    "DosageRegimen",
    "Imageology",
    "AssessmentScale",
    "PopulationStratum",
    "RehabPrescription",
    "NursingIntervention",
    "AdverseReaction",
    "Alias",
})


def _dimension_of_label(label: str) -> str:
    for dim, labels in DIMENSION_LABELS.items():
        if label in labels:
            return dim
    return "guide_other"


def _table_exists(conn: Any, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _collect_subgraph_bfs(
    root_ids: list[str],
    all_nodes: dict[str, dict[str, Any]],
    all_rels: list[dict[str, Any]],
    *,
    max_depth: int = 4,
) -> tuple[dict[str, int], list[dict[str, Any]], dict[str, int]]:
    """从根疾病集合出发，做 1~max_depth 跳受控 BFS（不穿越其他 Disease 节点）。

    返回：(node_depth_map, subgraph_rels_with_depth, edge_depth_map)
    - depth=0：根疾病节点
    - depth=1：与根疾病直接相连的节点（含出向与入向；若有其他 Disease 仅保留边不继续展开）
    - depth=2..max_depth：从非疾病节点沿出向关系继续展开（如 治疗方案→药品→用药方案→人群）
    """
    disease_ids = {
        nid for nid, n in all_nodes.items()
        if str(n.get("label") or "").strip().lower() == "disease"
    }
    root_set = {rid for rid in root_ids if rid in all_nodes}
    if not root_set:
        return {}, [], {}

    out_rels: dict[str, list[dict[str, Any]]] = defaultdict(list)
    in_rels: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rel in all_rels:
        s = str(rel.get("start_node_id") or "")
        e = str(rel.get("end_node_id") or "")
        if s in all_nodes and e in all_nodes:
            out_rels[s].append(rel)
            in_rels[e].append(rel)

    node_depth: dict[str, int] = {rid: 0 for rid in root_set}
    frontier: set[str] = set()

    # Depth 1: 所有与根疾病直连的边（出向 + 入向）
    for rid in root_set:
        for rel in out_rels.get(rid, []):
            target = str(rel["end_node_id"])
            if target not in node_depth:
                node_depth[target] = 1
                if target not in disease_ids:
                    frontier.add(target)
        for rel in in_rels.get(rid, []):
            source = str(rel["start_node_id"])
            if source not in node_depth:
                node_depth[source] = 1
                if source not in disease_ids:
                    frontier.add(source)

    # Depth 2..max_depth: 沿非疾病中间节点的出向关系展开
    for depth in range(2, max(2, max_depth) + 1):
        if not frontier:
            break
        next_frontier: set[str] = set()
        for nid in frontier:
            for rel in out_rels.get(nid, []):
                target = str(rel["end_node_id"])
                if target in disease_ids and target not in root_set:
                    # 不穿越到其他无关疾病
                    continue
                if target not in node_depth:
                    node_depth[target] = depth
                    if target not in disease_ids:
                        next_frontier.add(target)
        frontier = next_frontier

    # 收录子图节点之间的全部有效边
    sub_node_ids = set(node_depth.keys())
    sub_rels: list[dict[str, Any]] = []
    edge_depth: dict[str, int] = {}
    seen_rel_ids: set[str] = set()
    for rel in all_rels:
        rid = str(rel["id"])
        if rid in seen_rel_ids:
            continue
        s = str(rel.get("start_node_id") or "")
        e = str(rel.get("end_node_id") or "")
        if s not in sub_node_ids or e not in sub_node_ids:
            continue
        # 若连接了非根疾病，仅保留它与根疾病的直接边
        if (s in disease_ids and s not in root_set) and (e not in root_set):
            continue
        if (e in disease_ids and e not in root_set) and (s not in root_set):
            continue
        seen_rel_ids.add(rid)
        d = max(node_depth[s], node_depth[e])
        edge_depth[rid] = max(1, d)
        sub_rels.append(rel)

    return node_depth, sub_rels, edge_depth


class DiseasePanoramaMixin:
    """专病总览与多跳图谱子图查询 Mixin。"""

    def _load_graph_skeleton(
        self, conn: Any
    ) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], dict[str, set[str]]]:
        """极轻量加载在库图谱骨架（仅 id / label 与边两端），供 BFS 与可达性分析零大字段开销使用。"""
        all_nodes: dict[str, dict[str, Any]] = {}
        for row in conn.execute(
            "SELECT id, label FROM kg_nodes WHERE status IN ('active', 'pending')"
        ).fetchall():
            nid = str(row["id"])
            all_nodes[nid] = {"id": nid, "label": row["label"]}

        all_rels: list[dict[str, Any]] = []
        neighbor_index: dict[str, set[str]] = defaultdict(set)
        for row in conn.execute(
            "SELECT id, start_node_id, end_node_id FROM kg_relationships WHERE status IN ('active', 'pending')"
        ).fetchall():
            s = str(row["start_node_id"] or "")
            e = str(row["end_node_id"] or "")
            if s in all_nodes and e in all_nodes:
                all_rels.append({
                    "id": str(row["id"]),
                    "start_node_id": s,
                    "end_node_id": e,
                })
                if s != e:
                    neighbor_index[s].add(e)
                    neighbor_index[e].add(s)

        return all_nodes, all_rels, neighbor_index

    def _fetch_nodes_by_ids(self, conn: Any, node_ids: list[str]) -> dict[str, dict[str, Any]]:
        """按 ID 分批回查完整节点行，避开 SQLite 绑定参数上限。"""
        out: dict[str, dict[str, Any]] = {}
        unique_ids = list(dict.fromkeys(str(x) for x in node_ids if x))
        for start in range(0, len(unique_ids), 500):
            batch = unique_ids[start : start + 500]
            ph = ",".join("?" * len(batch))
            for row in conn.execute(
                f"SELECT * FROM kg_nodes WHERE id IN ({ph})",
                tuple(batch),
            ).fetchall():
                item = dict(row)
                out[str(item["id"])] = item
        return out

    def _fetch_rels_by_ids(self, conn: Any, rel_ids: list[str]) -> dict[str, dict[str, Any]]:
        """按 ID 分批回查完整关系行，避开 SQLite 绑定参数上限。"""
        out: dict[str, dict[str, Any]] = {}
        unique_ids = list(dict.fromkeys(str(x) for x in rel_ids if x))
        for start in range(0, len(unique_ids), 500):
            batch = unique_ids[start : start + 500]
            ph = ",".join("?" * len(batch))
            for row in conn.execute(
                f"SELECT * FROM kg_relationships WHERE id IN ({ph})",
                tuple(batch),
            ).fetchall():
                item = dict(row)
                out[str(item["id"])] = item
        return out

    def _load_overview_snapshot(
        self, conn: Any
    ) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        """总览页轻量快照：跳过 evidence_json / score_detail_json 等大字段，显著降低大库 IO。"""
        all_nodes: dict[str, dict[str, Any]] = {}
        for row in conn.execute(
            "SELECT id, name, label, code, dict_term_code, status, doc_id, "
            "source_doc_ids_json, properties_json, quality_flags, conflicts_json, "
            "quality_score, updated_at, created_at "
            "FROM kg_nodes WHERE status IN ('active', 'pending')"
        ).fetchall():
            item = dict(row)
            all_nodes[str(item["id"])] = item

        all_rels: list[dict[str, Any]] = []
        for row in conn.execute(
            "SELECT id, start_node_id, end_node_id, status, quality_flags "
            "FROM kg_relationships WHERE status IN ('active', 'pending')"
        ).fetchall():
            rel = dict(row)
            s = str(rel.get("start_node_id") or "")
            e = str(rel.get("end_node_id") or "")
            if s in all_nodes and e in all_nodes:
                all_rels.append(rel)

        return all_nodes, all_rels

    def _load_standards_and_rules(
        self, conn: Any, disease_codes: list[str] | None = None
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """按 disease_code 列表（或全量）加载非 rejected 的单项标准与组合规则。"""
        standards: list[dict[str, Any]] = []
        rules: list[dict[str, Any]] = []
        codes = [c for c in (disease_codes or []) if c]

        if _table_exists(conn, "basis_standards"):
            if disease_codes is None:
                rows = conn.execute(
                    "SELECT * FROM basis_standards WHERE status != 'rejected' ORDER BY updated_at DESC, id"
                ).fetchall()
            elif codes:
                ph = ",".join("?" * len(codes))
                rows = conn.execute(
                    f"SELECT * FROM basis_standards WHERE status != 'rejected' AND disease_code IN ({ph}) "
                    "ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'stale' THEN 1 ELSE 2 END, updated_at DESC, id",
                    tuple(codes),
                ).fetchall()
            else:
                rows = []
            for r in rows:
                d = dict(r)
                d["judgment"] = self.db.json_loads(d.pop("judgment_json", "{}"), {}) or {}
                d["quality_flags"] = _parse_flags(self.db, d.get("quality_flags"))
                standards.append(d)

        if _table_exists(conn, "generated_rules"):
            if disease_codes is None:
                rows = conn.execute(
                    "SELECT * FROM generated_rules WHERE status != 'rejected' ORDER BY updated_at DESC, id"
                ).fetchall()
            elif codes:
                ph = ",".join("?" * len(codes))
                rows = conn.execute(
                    f"SELECT * FROM generated_rules WHERE status != 'rejected' AND disease_code IN ({ph}) "
                    "ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'stale' THEN 1 ELSE 2 END, updated_at DESC, id",
                    tuple(codes),
                ).fetchall()
            else:
                rows = []
            for r in rows:
                d = dict(r)
                d["condition"] = self.db.json_loads(d.pop("condition_json", "{}"), {}) or {}
                d["source_edge_ids"] = self.db.json_loads(d.get("source_edge_ids"), []) or []
                d["evidence_texts"] = self.db.json_loads(d.get("evidence_texts"), []) or []
                d["test_case"] = self.db.json_loads(d.pop("test_case_json", "{}"), {}) or {}
                d["quality_flags"] = _parse_flags(self.db, d.get("quality_flags"))
                rules.append(d)

        return standards, rules

    def _compute_reachable_from_any_disease(
        self,
        all_nodes: dict[str, dict[str, Any]],
        all_rels: list[dict[str, Any]],
        *,
        max_depth: int = 4,
    ) -> set[str]:
        disease_ids = [
            nid for nid, n in all_nodes.items()
            if str(n.get("label") or "").strip().lower() == "disease"
        ]
        if not disease_ids:
            return set()
        node_depth, _, _ = _collect_subgraph_bfs(
            disease_ids, all_nodes, all_rels, max_depth=max_depth
        )
        return set(node_depth.keys())

    def list_disease_overview(
        self,
        *,
        keyword: str | None = None,
        doc_id: str | None = None,
        status: str = "all",
    ) -> dict[str, Any]:
        """首屏「病种总览列表」：按病种汇总 1~4 跳全景数据量、待审数、挂码率与同步状态。"""
        kw_norm = (keyword or "").strip().lower()
        doc_norm = (doc_id or "").strip()
        status_norm = (status or "all").strip().lower()

        with self.db.connect() as conn:
            node_sync, rel_sync = self._load_sync_maps(conn)
            doc_titles = self._load_doc_title_map(conn)
            all_nodes, all_rels = self._load_overview_snapshot(conn)
            all_standards, all_rules = self._load_standards_and_rules(conn, None)

        # 预处理每个节点的基础解析字段，避免重复反序列化
        node_meta: dict[str, dict[str, Any]] = {}
        for nid, raw in all_nodes.items():
            props = self.db.json_loads(raw.get("properties_json"), {})
            if not isinstance(props, dict):
                props = {}
            code, code_from_dict = _extract_node_code(raw, props)
            flags = _parse_flags(self.db, raw.get("quality_flags"))
            conflicts = self.db.json_loads(raw.get("conflicts_json"), {})
            if not isinstance(conflicts, dict):
                conflicts = {}
            has_hard, hard_flags, soft_flags, conflict_count = _classify_node_issues(
                str(raw.get("status") or ""), flags, conflicts
            )
            src_ids = self.db.json_loads(raw.get("source_doc_ids_json"), [])
            if not isinstance(src_ids, list) or not src_ids:
                src_ids = [raw["doc_id"]] if raw.get("doc_id") else []
            node_meta[nid] = {
                "props": props,
                "code": code,
                "code_from_dict": code_from_dict,
                "flags": flags,
                "has_hard": has_hard,
                "hard_flags": hard_flags,
                "soft_flags": soft_flags,
                "conflict_count": conflict_count,
                "source_doc_ids": [str(x) for x in src_ids if x],
            }

        rel_issue_map: dict[str, bool] = {}
        for rel in all_rels:
            r_flags = _parse_flags(self.db, rel.get("quality_flags"))
            has_issue, _ = _classify_rel_issues(str(rel.get("status") or ""), r_flags)
            rel_issue_map[str(rel["id"])] = has_issue

        std_by_disease: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for st in all_standards:
            dc = str(st.get("disease_code") or "").strip()
            if dc:
                std_by_disease[dc].append(st)

        rule_by_disease: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for rl in all_rules:
            dc = str(rl.get("disease_code") or "").strip()
            if dc:
                rule_by_disease[dc].append(rl)

        disease_ids = [
            nid for nid, n in all_nodes.items()
            if str(n.get("label") or "").strip().lower() == "disease"
        ]

        # 计算同文档关联病种（方便合并查看同一专病的上/下位病种）
        doc_to_diseases: dict[str, set[str]] = defaultdict(set)
        for did in disease_ids:
            for src_doc in node_meta[did]["source_doc_ids"]:
                doc_to_diseases[src_doc].add(did)

        # 全局不可达游离节点统计
        reachable_all = self._compute_reachable_from_any_disease(all_nodes, all_rels, max_depth=4)
        unattached_ids = [nid for nid in all_nodes if nid not in reachable_all]

        items: list[dict[str, Any]] = []
        for did in disease_ids:
            raw = all_nodes[did]
            meta = node_meta[did]
            code = meta["code"]
            src_doc_ids = meta["source_doc_ids"]

            if doc_norm and doc_norm not in src_doc_ids and str(raw.get("doc_id") or "") != doc_norm:
                continue
            if kw_norm:
                hay = f"{raw.get('name') or ''} {code}".lower()
                if kw_norm not in hay:
                    continue

            node_depth, sub_rels, edge_depth = _collect_subgraph_bfs(
                [did], all_nodes, all_rels, max_depth=4
            )

            hop1_nodes = sum(1 for nid, d in node_depth.items() if d == 1)
            hop2plus_nodes = sum(1 for nid, d in node_depth.items() if d >= 2)
            hop1_edges = sum(1 for r in sub_rels if edge_depth.get(str(r["id"]), 1) == 1)
            hop2plus_edges = sum(1 for r in sub_rels if edge_depth.get(str(r["id"]), 1) >= 2)

            pending_nodes = 0
            coded_nodes = 0
            codable_nodes = 0
            synced_sub_nodes = 0
            dim_counts: dict[str, int] = defaultdict(int)
            for nid, d in node_depth.items():
                m = node_meta[nid]
                if m["has_hard"]:
                    pending_nodes += 1
                if nid in node_sync:
                    synced_sub_nodes += 1
                lbl = str(all_nodes[nid].get("label") or "")
                if d >= 1:
                    dim_counts[_dimension_of_label(lbl)] += 1
                if lbl not in NON_CODABLE_LABELS and "non_codable" not in m["flags"]:
                    codable_nodes += 1
                    if m["code_from_dict"]:
                        coded_nodes += 1

            pending_edges = sum(1 for r in sub_rels if rel_issue_map.get(str(r["id"]), False))
            synced_sub_edges = sum(1 for r in sub_rels if str(r["id"]) in rel_sync)

            d_stds = std_by_disease.get(code, []) if code else []
            d_rules = rule_by_disease.get(code, []) if code else []
            std_pending = sum(1 for s in d_stds if s.get("status") in ("pending", "stale"))
            rule_pending = sum(1 for r in d_rules if r.get("status") in ("pending", "stale"))
            total_pending = pending_nodes + pending_edges + std_pending + rule_pending

            is_synced = did in node_sync
            if status_norm == "pending" and total_pending == 0:
                continue
            if status_norm == "synced" and not is_synced:
                continue
            if status_norm == "unsynced" and is_synced:
                continue

            siblings: list[dict[str, Any]] = []
            sibling_set: set[str] = set()
            for src_doc in src_doc_ids:
                sibling_set.update(doc_to_diseases.get(src_doc, set()))
            sibling_set.discard(did)
            for sid in sorted(sibling_set):
                siblings.append({
                    "id": sid,
                    "name": str(all_nodes[sid].get("name") or ""),
                    "code": node_meta[sid]["code"],
                })

            items.append({
                "id": did,
                "name": str(raw.get("name") or ""),
                "label": str(raw.get("label") or "Disease"),
                "code": code,
                "code_from_dict": meta["code_from_dict"],
                "status": str(raw.get("status") or "active"),
                "is_synced": is_synced,
                "synced_at": node_sync.get(did),
                "quality_score": raw.get("quality_score"),
                "has_hard_issue": meta["has_hard"],
                "hard_issue_flags": meta["hard_flags"],
                "conflict_count": meta["conflict_count"],
                "source_doc_ids": src_doc_ids,
                "doc_titles": [doc_titles.get(x) or x for x in src_doc_ids],
                "siblings": siblings,
                "updated_at": raw.get("updated_at"),
                "created_at": raw.get("created_at"),
                "stats": {
                    "hop1_nodes": hop1_nodes,
                    "hop2plus_nodes": hop2plus_nodes,
                    "total_nodes": len(node_depth),
                    "hop1_edges": hop1_edges,
                    "hop2plus_edges": hop2plus_edges,
                    "total_edges": len(sub_rels),
                    "standards_count": len(d_stds),
                    "standards_pending": std_pending,
                    "rules_count": len(d_rules),
                    "rules_pending": rule_pending,
                    "pending_nodes": pending_nodes,
                    "pending_edges": pending_edges,
                    "total_pending": total_pending,
                    "coded_nodes": coded_nodes,
                    "codable_nodes": codable_nodes,
                    "coded_rate": round(coded_nodes / codable_nodes, 4) if codable_nodes else None,
                    "synced_nodes": synced_sub_nodes,
                    "synced_edges": synced_sub_edges,
                    "dimensions": dict(dim_counts),
                },
            })

        # 排序：先按总待审数降序（有事干的病种在前），再按全景关系数降序，再按名称
        items.sort(
            key=lambda it: (
                0 if it["stats"]["total_pending"] > 0 else 1,
                -it["stats"]["total_pending"],
                -it["stats"]["total_edges"],
                it["name"],
            )
        )

        total_pending_nodes = sum(1 for m in node_meta.values() if m["has_hard"])
        total_pending_edges = sum(1 for v in rel_issue_map.values() if v)
        total_pending_stds = sum(1 for s in all_standards if s.get("status") in ("pending", "stale"))
        total_pending_rules = sum(1 for r in all_rules if r.get("status") in ("pending", "stale"))

        return {
            "items": items,
            "total": len(items),
            "summary": {
                "total_diseases": len(disease_ids),
                "total_nodes": len(all_nodes),
                "total_relationships": len(all_rels),
                "unattached_count": len(unattached_ids),
                "pending_nodes": total_pending_nodes,
                "pending_relationships": total_pending_edges,
                "pending_standards": total_pending_stds,
                "pending_rules": total_pending_rules,
                "total_pending": total_pending_nodes + total_pending_edges + total_pending_stds + total_pending_rules,
            },
        }

    def get_disease_subgraph(
        self,
        node_id: str,
        *,
        extra_disease_ids: list[str] | None = None,
        max_depth: int = 4,
    ) -> dict[str, Any]:
        """返回单病种（或联合多病种）的 1~4 跳完整全景子图 + 单项标准 + 组合规则。"""
        with self.db.connect() as conn:
            node_sync, rel_sync = self._load_sync_maps(conn)
            doc_titles = self._load_doc_title_map(conn)
            rel_name_map = self._load_relation_name_map(conn)
            skel_nodes, skel_rels, neighbor_index = self._load_graph_skeleton(conn)

            if node_id not in skel_nodes:
                raise KeyError(node_id)

            root_ids = [node_id]
            for eid in (extra_disease_ids or []):
                eid_s = str(eid or "").strip()
                if eid_s and eid_s != node_id and eid_s in skel_nodes and eid_s not in root_ids:
                    root_ids.append(eid_s)

            node_depth, sub_skel_rels, edge_depth = _collect_subgraph_bfs(
                root_ids, skel_nodes, skel_rels, max_depth=max(1, min(6, int(max_depth or 4)))
            )

            # 仅按需回查命中子图节点 + 同库疾病节点（供同文档病种匹配），彻底避免全库大字段扫描
            disease_skel_ids = [
                nid for nid, n in skel_nodes.items()
                if str(n.get("label") or "").strip().lower() == "disease"
            ]
            all_nodes = self._fetch_nodes_by_ids(conn, list(node_depth.keys()) + disease_skel_ids)
            sub_rel_map = self._fetch_rels_by_ids(conn, [str(r["id"]) for r in sub_skel_rels])
            sub_rels = [sub_rel_map[str(r["id"])] for r in sub_skel_rels if str(r["id"]) in sub_rel_map]

            # 预收集根病种的来源文档集合，用于对跨病种共享节点按当前病种文档投影属性
            root_doc_ids: set[str] = set()
            for rid in root_ids:
                rraw = all_nodes.get(rid) or {}
                sdocs = self.db.json_loads(rraw.get("source_doc_ids_json"), [])
                if not isinstance(sdocs, list) or not sdocs:
                    sdocs = [rraw["doc_id"]] if rraw.get("doc_id") else []
                for did in sdocs:
                    if str(did or "").strip():
                        root_doc_ids.add(str(did).strip())

            # 加载根节点的来源快照（用于多文档差异展示）及跨病种共享节点在本病种文档下的快照
            root_sources_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
            scoped_sources_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
            try:
                if ensure_source_tables_exist(conn):
                    ph = ",".join("?" * len(root_ids))
                    for sr in conn.execute(
                        f"SELECT node_id, doc_id, name, dict_term_code, properties_json, evidence_json, "
                        f"quality_score, source_section, doc_year, updated_at "
                        f"FROM kg_node_sources WHERE node_id IN ({ph}) AND status IN ('active', 'pending') "
                        f"ORDER BY doc_year DESC, quality_score DESC, updated_at DESC",
                        tuple(root_ids),
                    ).fetchall():
                        did = str(sr["doc_id"] or "")
                        root_sources_map[str(sr["node_id"])].append({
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
                    # 非根跨文档共享节点：仅拉取属于当前病种文档的快照，防他病种文案串入本专病视图
                    shared_non_root_ids: list[str] = []
                    if root_doc_ids:
                        for nid in node_depth:
                            if nid in root_ids:
                                continue
                            raw_n = all_nodes.get(nid) or {}
                            sdocs = self.db.json_loads(raw_n.get("source_doc_ids_json"), [])
                            if not isinstance(sdocs, list):
                                sdocs = []
                            if len(sdocs) >= 2 or (sdocs and any(str(d) not in root_doc_ids for d in sdocs)):
                                shared_non_root_ids.append(nid)
                    if shared_non_root_ids and root_doc_ids:
                        doc_ph = ",".join("?" * len(root_doc_ids))
                        doc_params = tuple(sorted(root_doc_ids))
                        for start_i in range(0, len(shared_non_root_ids), 400):
                            batch_ids = shared_non_root_ids[start_i : start_i + 400]
                            n_ph = ",".join("?" * len(batch_ids))
                            for sr in conn.execute(
                                f"SELECT node_id, doc_id, properties_json, evidence_json, "
                                f"quality_score, source_section, doc_year, updated_at "
                                f"FROM kg_node_sources "
                                f"WHERE node_id IN ({n_ph}) AND doc_id IN ({doc_ph}) "
                                f"  AND status IN ('active', 'pending') "
                                f"ORDER BY doc_year DESC, quality_score DESC, updated_at DESC",
                                tuple(batch_ids) + doc_params,
                            ).fetchall():
                                did = str(sr["doc_id"] or "")
                                scoped_sources_map[str(sr["node_id"])].append({
                                    "doc_id": did,
                                    "doc_title": doc_titles.get(did) or did,
                                    "properties": self.db.json_loads(sr["properties_json"], {}) or {},
                                    "evidence": self.db.json_loads(sr["evidence_json"], {}) or {},
                                    "source_section": str(sr["source_section"] or ""),
                                })
            except Exception:
                pass

            # 统计子图内的邻接与出度
            sub_out_degree: dict[str, int] = defaultdict(int)
            sub_neighbors: dict[str, set[str]] = defaultdict(set)
            for rel in sub_rels:
                s = str(rel["start_node_id"])
                e = str(rel["end_node_id"])
                sub_out_degree[s] += 1
                if s != e:
                    sub_neighbors[s].add(e)
                    sub_neighbors[e].add(s)

            # 构造节点清单
            root_disease_codes: list[str] = []
            root_nodes_out: list[dict[str, Any]] = []
            nodes_out: list[dict[str, Any]] = []
            pending_nodes = 0
            coded_nodes = 0
            codable_nodes = 0
            scoped_prop_keys = DISEASE_CONTEXTUAL_PROP_KEYS | {
                "indication", "indication2", "highRiskFactor",
                "contraindicatedPhysiology", "relatedOpDisease",
            }

            for nid, depth in sorted(node_depth.items(), key=lambda kv: (kv[1], str(all_nodes[kv[0]].get("label") or ""), str(all_nodes[kv[0]].get("name") or ""))):
                raw = all_nodes[nid]
                sources = root_sources_map.get(nid) if nid in root_ids else None
                hydrated = self._hydrate_node_row(raw, node_sync, sources=sources)
                props = hydrated["properties"]
                # 跨病种共享非根节点：用当前病种文档快照投影病种语境属性与出处，隔离他病种污染
                node_scoped_srcs = scoped_sources_map.get(nid)
                if nid not in root_ids and node_scoped_srcs:
                    projected = {k: v for k, v in props.items() if k not in scoped_prop_keys}
                    for sc in node_scoped_srcs:
                        sc_props = sc.get("properties") or {}
                        if not isinstance(sc_props, dict):
                            continue
                        for pk, pv in sc_props.items():
                            if pk in scoped_prop_keys and pk not in projected and pv not in (None, "", [], {}):
                                projected[pk] = pv
                    hydrated["properties"] = projected
                    props = projected
                    primary_sc = node_scoped_srcs[0]
                    if primary_sc.get("source_section"):
                        hydrated["source_section"] = primary_sc["source_section"]
                    sc_ev = primary_sc.get("evidence") or {}
                    if isinstance(sc_ev, dict) and isinstance(sc_ev.get("mention"), dict):
                        ev_copy = dict(hydrated.get("evidence") or {})
                        m_copy = dict(sc_ev["mention"])
                        m_copy["doc_id"] = primary_sc["doc_id"]
                        m_copy["doc_title"] = primary_sc["doc_title"]
                        ev_copy["mention"] = m_copy
                        hydrated["evidence"] = ev_copy
                code, code_from_dict = _extract_node_code(hydrated, props)
                flags = _parse_flags(self.db, hydrated.get("quality_flags"))
                has_hard, hard_flags, soft_flags, conflict_count = _classify_node_issues(
                    str(hydrated.get("status") or ""), flags, hydrated["conflicts"]
                )
                qscore = hydrated.get("quality_score")
                score_pct = round((float(qscore) if isinstance(qscore, (int, float)) else 1.0) * 100)
                lbl = str(hydrated.get("label") or "")

                if has_hard:
                    pending_nodes += 1
                if lbl not in NON_CODABLE_LABELS and "non_codable" not in flags:
                    codable_nodes += 1
                    if code_from_dict:
                        coded_nodes += 1

                total_neighbors = len(neighbor_index.get(nid, set()))
                in_sub_neighbors = len(sub_neighbors.get(nid, set()))

                node_obj = {
                    **hydrated,
                    "code": code,
                    "code_from_dict": code_from_dict,
                    "doc_title": doc_titles.get(str(hydrated.get("doc_id") or "")) or "",
                    "has_hard_issue": has_hard,
                    "hard_issue_flags": hard_flags,
                    "soft_hint_flags": soft_flags,
                    "conflict_count": conflict_count,
                    "score": score_pct,
                    "depth": depth,
                    "dimension": "root" if nid in root_ids else _dimension_of_label(lbl),
                    "out_degree": sub_out_degree.get(nid, 0),
                    "total_neighbor_count": total_neighbors,
                    "external_neighbor_count": max(0, total_neighbors - in_sub_neighbors),
                }
                nodes_out.append(node_obj)
                if nid in root_ids:
                    root_nodes_out.append(node_obj)
                    if code and code not in root_disease_codes:
                        root_disease_codes.append(code)
                    for did in hydrated.get("source_doc_ids") or []:
                        root_doc_ids.add(str(did))

            # 同文档关联病种列表
            sibling_diseases: list[dict[str, Any]] = []
            for nid, raw in all_nodes.items():
                if nid == node_id:
                    continue
                if str(raw.get("label") or "").strip().lower() != "disease":
                    continue
                s_docs = self.db.json_loads(raw.get("source_doc_ids_json"), [])
                if not isinstance(s_docs, list) or not s_docs:
                    s_docs = [raw["doc_id"]] if raw.get("doc_id") else []
                if root_doc_ids and not (root_doc_ids & {str(x) for x in s_docs if x}):
                    continue
                s_props = self.db.json_loads(raw.get("properties_json"), {}) or {}
                s_code, _ = _extract_node_code(raw, s_props if isinstance(s_props, dict) else {})
                sibling_diseases.append({
                    "id": nid,
                    "name": str(raw.get("name") or ""),
                    "code": s_code,
                    "neighbor_count": len(neighbor_index.get(nid, set())),
                    "included": nid in root_ids,
                })
            sibling_diseases.sort(key=lambda x: (-x["neighbor_count"], x["name"]))

            # 构造边清单
            edges_out: list[dict[str, Any]] = []
            pending_edges = 0
            for raw_rel in sub_rels:
                r = dict(raw_rel)
                rid = str(r["id"])
                rel_type = str(r.get("relation_type") or "")
                display_name = _resolve_relation_display_name(
                    rel_type, str(r.get("relation_name") or ""), rel_name_map
                )
                props = self.db.json_loads(r.pop("properties_json", "{}"), {})
                if not isinstance(props, dict):
                    props = {}
                r_flags = _parse_flags(self.db, r.get("quality_flags"))
                has_issue, issue_flags = _classify_rel_issues(str(r.get("status") or ""), r_flags)
                if has_issue:
                    pending_edges += 1
                did = str(r.get("doc_id") or "")
                edges_out.append({
                    **r,
                    "source": str(r["start_node_id"]),
                    "target": str(r["end_node_id"]),
                    "relation_display_name": display_name,
                    "properties": props,
                    "quality_flags": r_flags,
                    "has_issue": has_issue,
                    "issue_flags": issue_flags,
                    "doc_title": doc_titles.get(did) or "",
                    "is_synced": rid in rel_sync,
                    "synced_at": rel_sync.get(rid),
                    "depth": edge_depth.get(rid, 1),
                })

            standards, rules = self._load_standards_and_rules(conn, root_disease_codes)

        std_pending = sum(1 for s in standards if s.get("status") in ("pending", "stale"))
        rule_pending = sum(1 for r in rules if r.get("status") in ("pending", "stale"))

        return {
            "root_ids": root_ids,
            "root_nodes": root_nodes_out,
            "sibling_diseases": sibling_diseases,
            "nodes": nodes_out,
            "edges": edges_out,
            "standards": standards,
            "rules": rules,
            "summary": {
                "total_nodes": len(nodes_out),
                "total_edges": len(edges_out),
                "hop1_nodes": sum(1 for n in nodes_out if n["depth"] == 1),
                "hop2plus_nodes": sum(1 for n in nodes_out if n["depth"] >= 2),
                "hop1_edges": sum(1 for e in edges_out if e["depth"] == 1),
                "hop2plus_edges": sum(1 for e in edges_out if e["depth"] >= 2),
                "pending_nodes": pending_nodes,
                "pending_edges": pending_edges,
                "standards_count": len(standards),
                "standards_pending": std_pending,
                "rules_count": len(rules),
                "rules_pending": rule_pending,
                "total_pending": pending_nodes + pending_edges + std_pending + rule_pending,
                "coded_nodes": coded_nodes,
                "codable_nodes": codable_nodes,
                "coded_rate": round(coded_nodes / codable_nodes, 4) if codable_nodes else None,
            },
        }

    def get_node_neighbors_graph(
        self,
        node_id: str,
        *,
        exclude_ids: list[str] | None = None,
        limit: int = 80,
    ) -> dict[str, Any]:
        """按需扩展任意节点的 1 跳邻居（供 Neo4j 风格画布跨病种/深层继续点击展开）。"""
        safe_limit = max(1, min(200, int(limit or 80)))
        excluded = {str(x).strip() for x in (exclude_ids or []) if str(x).strip()}

        with self.db.connect() as conn:
            node_sync, rel_sync = self._load_sync_maps(conn)
            doc_titles = self._load_doc_title_map(conn)
            rel_name_map = self._load_relation_name_map(conn)

            center_exists = conn.execute(
                "SELECT 1 FROM kg_nodes WHERE id = ? AND status IN ('active', 'pending')",
                (node_id,),
            ).fetchone()
            if not center_exists:
                raise KeyError(node_id)

            incident_rels = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM kg_relationships "
                    "WHERE status IN ('active', 'pending') AND (start_node_id = ? OR end_node_id = ?)",
                    (node_id, node_id),
                ).fetchall()
            ]
            raw_other_ids: list[str] = []
            seen_others: set[str] = set()
            for r in incident_rels:
                other = str(r["end_node_id"]) if str(r["start_node_id"]) == node_id else str(r["start_node_id"])
                if other == node_id or other in excluded or other in seen_others:
                    continue
                seen_others.add(other)
                raw_other_ids.append(other)

            # 仅查询在库（active/pending）的候选邻居节点，零全表扫描
            active_others = {
                nid: row
                for nid, row in self._fetch_nodes_by_ids(conn, raw_other_ids).items()
                if str(row.get("status") or "") in ("active", "pending")
            }
            candidate_other_ids = [oid for oid in raw_other_ids if oid in active_others]
            truncated = len(candidate_other_ids) > safe_limit
            picked_list = candidate_other_ids[:safe_limit]
            picked_ids = set(picked_list)

            # 批量统计本次返回邻居节点的出度与总邻接度
            picked_out_degree: dict[str, int] = defaultdict(int)
            picked_neighbors: dict[str, set[str]] = defaultdict(set)
            if picked_list:
                ph = ",".join("?" * len(picked_list))
                for nr in conn.execute(
                    f"SELECT start_node_id, end_node_id FROM kg_relationships "
                    f"WHERE status IN ('active', 'pending') AND (start_node_id IN ({ph}) OR end_node_id IN ({ph}))",
                    tuple(picked_list) + tuple(picked_list),
                ).fetchall():
                    ns = str(nr["start_node_id"] or "")
                    ne = str(nr["end_node_id"] or "")
                    if ns in picked_ids:
                        picked_out_degree[ns] += 1
                        if ns != ne:
                            picked_neighbors[ns].add(ne)
                    if ne in picked_ids and ns != ne:
                        picked_neighbors[ne].add(ns)

            nodes_out: list[dict[str, Any]] = []
            for nid in picked_list:
                hydrated = self._hydrate_node_row(active_others[nid], node_sync)
                props = hydrated["properties"]
                code, code_from_dict = _extract_node_code(hydrated, props)
                flags = _parse_flags(self.db, hydrated.get("quality_flags"))
                has_hard, hard_flags, soft_flags, conflict_count = _classify_node_issues(
                    str(hydrated.get("status") or ""), flags, hydrated["conflicts"]
                )
                qscore = hydrated.get("quality_score")
                score_pct = round((float(qscore) if isinstance(qscore, (int, float)) else 1.0) * 100)
                lbl = str(hydrated.get("label") or "")
                total_nb = len(picked_neighbors.get(nid, set()))
                nodes_out.append({
                    **hydrated,
                    "code": code,
                    "code_from_dict": code_from_dict,
                    "doc_title": doc_titles.get(str(hydrated.get("doc_id") or "")) or "",
                    "has_hard_issue": has_hard,
                    "hard_issue_flags": hard_flags,
                    "soft_hint_flags": soft_flags,
                    "conflict_count": conflict_count,
                    "score": score_pct,
                    "depth": 1,
                    "dimension": _dimension_of_label(lbl),
                    "out_degree": picked_out_degree.get(nid, 0),
                    "total_neighbor_count": total_nb,
                    "external_neighbor_count": max(0, total_nb - 1),
                })

            visible_set = picked_ids | {node_id} | excluded
            edges_out: list[dict[str, Any]] = []
            for raw_rel in incident_rels:
                s = str(raw_rel["start_node_id"])
                e = str(raw_rel["end_node_id"])
                if not ((s == node_id and e in visible_set) or (e == node_id and s in visible_set)):
                    continue
                if s not in picked_ids and e not in picked_ids:
                    continue
                r = dict(raw_rel)
                rid = str(r["id"])
                rel_type = str(r.get("relation_type") or "")
                display_name = _resolve_relation_display_name(
                    rel_type, str(r.get("relation_name") or ""), rel_name_map
                )
                props = self.db.json_loads(r.pop("properties_json", "{}"), {})
                if not isinstance(props, dict):
                    props = {}
                r_flags = _parse_flags(self.db, r.get("quality_flags"))
                has_issue, issue_flags = _classify_rel_issues(str(r.get("status") or ""), r_flags)
                did = str(r.get("doc_id") or "")
                edges_out.append({
                    **r,
                    "source": s,
                    "target": e,
                    "relation_display_name": display_name,
                    "properties": props,
                    "quality_flags": r_flags,
                    "has_issue": has_issue,
                    "issue_flags": issue_flags,
                    "doc_title": doc_titles.get(did) or "",
                    "is_synced": rid in rel_sync,
                    "synced_at": rel_sync.get(rid),
                    "depth": 1,
                })

        return {
            "center_id": node_id,
            "nodes": nodes_out,
            "edges": edges_out,
            "total_available": len(candidate_other_ids),
            "truncated": truncated,
        }
