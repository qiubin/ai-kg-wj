"""AssetsMixin：人机协同审核（合并/通过/驳回）、增删改、资产库列表。"""

import functools
import json
import logging
import threading
import uuid
from typing import Any, Callable

from app.db.database import utc_now
from app.services.knowledge_center.graph_consolidation import (
    conflict_signature,
    ensure_source_tables_exist,
    load_doc_meta_map,
    reduce_node,
    reduce_rel,
    remove_doc_sources_and_reduce,
    upsert_node_source,
    upsert_rel_source,
)
from app.templating.graph_relation_properties import (
    relation_fields_for_edge,
    relation_property_schema,
    relation_template_key,
    valid_relation_property,
)

logger = logging.getLogger("zoe-cdss")
# 回归：图谱状态是审核闸门的唯一依据，任意字符串一旦写入即绕闸，
# 这里收口为固定枚举（与 ai_review_service/_refresh_graph_attachment 对齐）。
_KG_STATUSES = ("pending", "active", "rejected")



class AssetsMixin:
    # Merges of partially overlapping doc sets may finish in any order; the
    # per-group lock serializes read-merge-rebuild so every rebuild is one
    # whole group snapshot and the last job to finish wins deterministically.
    _merge_locks: dict[str, "threading.Lock"] = {}
    _merge_locks_guard = threading.Lock()

    @classmethod
    def _merge_group_lock(cls, merge_group: str) -> threading.Lock:
        with cls._merge_locks_guard:
            return cls._merge_locks.setdefault(merge_group, threading.Lock())

    def _serialized_merge(method: Callable[..., Any]) -> Callable[..., Any]:
        """Serialize `merge_documents` per merge group (decorator)."""

        @functools.wraps(method)
        def wrapper(
            self: "KnowledgeCenterService", *args: Any, **kwargs: Any
        ) -> Any:
            template_id = kwargs.get("knowledge_template_id") or (
                args[1] if len(args) > 1 else ""
            )
            knowledge_type = (
                kwargs.get("knowledge_type") or (args[2] if len(args) > 2 else "9999")
                or "9999"
            )
            with self._merge_group_lock(f"{template_id}:{knowledge_type}"):
                return method(self, *args, **kwargs)

        return wrapper
    # ── graph review workflow ──
    def merge_graph_nodes(
        self,
        source_id: str,
        target_id: str,
        also_dict_synonym: bool = False,
        *,
        invalidate_remote: bool = True,
    ) -> dict[str, Any]:
        """人工合并同类型节点：source 并入 target（target 为主名称保留）。

        审核期发现同病异名节点（抽取归并漏掉的）在图谱页一键合并：
        - 关系端点全部改写到 target，自环删除，(doc, start, type, end)
          重复边去重；
        - 属性按"target 空缺取 source 值"合并，字典码保留命中方；
        - source 标记 merged_into=target、status='merged'（不物理删，溯源）；
        - 可选把 source 名称记入字典同义词——审核员在看见重复的此刻
          顺手沉淀字典，下一篇文档抽取期即自动归并（graph_auto_merge）。
        """
        if source_id == target_id:
            raise ValueError("源节点与目标节点相同")
        with self.db.connect() as conn:
            src = conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (source_id,)).fetchone()
            tgt = conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (target_id,)).fetchone()
            if src is None or tgt is None:
                raise ValueError("源/目标节点不存在")
            if src["merged_into"]:
                raise ValueError(f"源节点已合并过（into {src['merged_into']}）")
            if (src["label"] or "").strip() != (tgt["label"] or "").strip():
                raise ValueError("只能合并同类型节点")

            now = utc_now()
            tgt_name = str(tgt["name"] or "")
            # 合并前记下源节点上的边：合并后要把它们在业务库/Neo4j 里也取消同步，
            # 否则图谱里会同时存在 source 与 target 两份数据。
            affected_rel_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM kg_relationships WHERE start_node_id = ? OR end_node_id = ?",
                (source_id, source_id)).fetchall()]
            # 1) 关系端点改写 + 自环清理（先记录原已在 target 上的边，去重时优先保留 active 及原 target 边）
            orig_target_rels = {
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM kg_relationships WHERE start_node_id = ? OR end_node_id = ?",
                    (target_id, target_id),
                ).fetchall()
            }
            migrated_start = conn.execute(
                "UPDATE kg_relationships SET start_node_id = ?, start_node_name = ? WHERE start_node_id = ?",
                (target_id, tgt_name, source_id),
            ).rowcount
            migrated_end = conn.execute(
                "UPDATE kg_relationships SET end_node_id = ?, end_node_name = ? WHERE end_node_id = ?",
                (target_id, tgt_name, source_id),
            ).rowcount
            loops = conn.execute(
                "DELETE FROM kg_relationships WHERE start_node_id = end_node_id"
            ).rowcount
            # 回归：被去重删除的重复边也同步过业务库，必须收集进失效
            # 集合，否则业务库里残留幽灵边。全局唯一主表下按 (start, type, end) 去重，
            # 优先保留 status='active' 及原 target 节点上的边，避免关联 basis_standards 断链。
            has_sources = ensure_source_tables_exist(conn)
            all_rel_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, start_node_id, relation_type, end_node_id, status FROM kg_relationships"
                ).fetchall()
            ]
            keep_rel_map: dict[tuple[Any, Any, Any], str] = {}
            for r in sorted(
                all_rel_rows,
                key=lambda x: (
                    0 if x["status"] == "active" else 1,
                    0 if x["id"] in orig_target_rels else 1,
                    str(x["id"]),
                ),
            ):
                triple = (r["start_node_id"], r["relation_type"], r["end_node_id"])
                if triple not in keep_rel_map:
                    keep_rel_map[triple] = r["id"]
            keep_ids_set = set(keep_rel_map.values())
            dupe_rows = [r for r in all_rel_rows if r["id"] not in keep_ids_set]
            dupe_ids = [r["id"] for r in dupe_rows]
            touched_keep_rels: set[str] = set()
            has_bstd_table = bool(
                conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='basis_standards'").fetchone()
            )
            changed_edges = set(dupe_ids)
            for dr in dupe_rows:
                keep_rid = keep_rel_map.get((dr["start_node_id"], dr["relation_type"], dr["end_node_id"]))
                if keep_rid and has_bstd_table:
                    conflicts = conn.execute("""
                        SELECT d.*, k.id AS retained_id FROM basis_standards d JOIN basis_standards k
                        ON k.edge_id=? AND k.population_scope=d.population_scope WHERE d.edge_id=?
                    """, (keep_rid, dr["id"])).fetchall()
                    for duplicate in conflicts:
                        changed_edges.add(keep_rid)
                        conn.execute("""CREATE TABLE IF NOT EXISTS merged_basis_archive(
                            original_id TEXT PRIMARY KEY, retained_id TEXT, snapshot TEXT, merged_at TEXT)""")
                        conn.execute("INSERT INTO merged_basis_archive VALUES(?,?,?,?)",
                                     (duplicate["id"], duplicate["retained_id"], json.dumps(dict(duplicate), ensure_ascii=False), now))
                        conn.execute("DELETE FROM basis_standards WHERE id=?", (duplicate["id"],))
                        conn.execute("UPDATE basis_standards SET status='pending',updated_at=? WHERE id=? AND status='active'",
                                     (now, duplicate["retained_id"]))
                    conn.execute(
                        "UPDATE basis_standards SET edge_id = ?, updated_at = ? WHERE edge_id = ?",
                        (keep_rid, now, dr["id"]),
                    )
            if changed_edges and conn.execute("SELECT 1 FROM sqlite_master WHERE name='generated_rules'").fetchone():
                for rule in conn.execute("SELECT id,source_edge_ids,condition_json FROM generated_rules WHERE status='active'").fetchall():
                    ids = set(self.db.json_loads(rule["source_edge_ids"], []) or [])
                    cond = self.db.json_loads(rule["condition_json"], {}) or {}
                    ids.update(leaf.get("edge_id") for leaf in cond.get("leaves", []) if isinstance(leaf, dict))
                    if changed_edges.intersection(ids):
                        conn.execute("UPDATE generated_rules SET status='stale', updated_at=? WHERE id=?", (now, rule["id"]))
            if has_sources and dupe_rows:
                for dr in dupe_rows:
                    keep_rid = keep_rel_map.get((dr["start_node_id"], dr["relation_type"], dr["end_node_id"]))
                    if not keep_rid:
                        continue
                    touched_keep_rels.add(keep_rid)
                    for snap in conn.execute(
                        "SELECT * FROM kg_rel_sources WHERE rel_id = ?", (dr["id"],)
                    ).fetchall():
                        existing_src = conn.execute(
                            "SELECT status FROM kg_rel_sources WHERE rel_id = ? AND doc_id = ?",
                            (keep_rid, snap["doc_id"]),
                        ).fetchone()
                        if existing_src and existing_src["status"] == "active":
                            continue
                        upsert_rel_source(
                            conn,
                            rel_id=keep_rid, doc_id=snap["doc_id"],
                            relation_name=snap["relation_name"], properties=snap["properties_json"],
                            evidence=snap["evidence_json"], status=snap["status"],
                            quality_score=float(snap["quality_score"] or 0.0),
                            quality_flags=snap["quality_flags"],
                            confidence=float(snap["confidence"] or 0.0),
                            source_section=snap["source_section"],
                            doc_year=int(snap["doc_year"] or 0), now=snap["updated_at"] or now,
                        )
                    conn.execute("DELETE FROM kg_rel_sources WHERE rel_id = ?", (dr["id"],))
            dupes = 0
            if dupe_ids:
                ph = ",".join("?" * len(dupe_ids))
                dupes = conn.execute(
                    f"DELETE FROM kg_relationships WHERE id IN ({ph})", tuple(dupe_ids)
                ).rowcount or 0
            if has_sources:
                doc_meta = load_doc_meta_map(conn)
                for keep_rid in touched_keep_rels:
                    has_src_rows = bool(
                        conn.execute(
                            "SELECT 1 FROM kg_rel_sources WHERE rel_id = ? LIMIT 1", (keep_rid,)
                        ).fetchone()
                    )
                    if has_src_rows:
                        reduce_rel(conn, keep_rid, doc_meta=doc_meta, now=now)
                # 将 source 节点的来源快照全部迁到 target_id
                for snap in conn.execute(
                    "SELECT * FROM kg_node_sources WHERE node_id = ?", (source_id,)
                ).fetchall():
                    upsert_node_source(
                        conn,
                        node_id=target_id, doc_id=snap["doc_id"], name=snap["name"],
                        label=snap["label"], code=snap["code"], dict_code=snap["dict_code"],
                        dict_name=snap["dict_name"], dict_term_code=snap["dict_term_code"],
                        properties=snap["properties_json"], evidence=snap["evidence_json"],
                        status=snap["status"], quality_score=float(snap["quality_score"] or 0.0),
                        quality_flags=snap["quality_flags"], score_detail=snap["score_detail_json"],
                        confidence=float(snap["confidence"] or 0.0),
                        source_section=snap["source_section"],
                        doc_year=int(snap["doc_year"] or 0), now=snap["updated_at"] or now,
                    )
                conn.execute("DELETE FROM kg_node_sources WHERE node_id = ?", (source_id,))

            # 2) 属性合并（target 空缺补 source 值）+ 字典码保留 + 别名记录
            try:
                tgt_props = json.loads(tgt["properties_json"] or "{}")
            except (TypeError, ValueError):
                tgt_props = {}
            try:
                src_props = json.loads(src["properties_json"] or "{}")
            except (TypeError, ValueError):
                src_props = {}
            for key, value in (src_props or {}).items():
                if str(value or "").strip() and not str(tgt_props.get(key) or "").strip():
                    tgt_props[key] = value
            try:
                tgt_ev = json.loads(tgt["evidence_json"] or "{}")
            except (TypeError, ValueError):
                tgt_ev = {}
            try:
                src_ev = json.loads(src["evidence_json"] or "{}")
            except (TypeError, ValueError):
                src_ev = {}
            aliases = {str(a) for a in (tgt_ev.get("aliases") or [])}
            aliases |= {str(a) for a in (src_ev.get("aliases") or [])}
            if str(src["name"] or "").strip() and src["name"] != tgt_name:
                aliases.add(src["name"])
            tgt_ev["aliases"] = sorted(a for a in aliases if a)
            dict_code = str(tgt["dict_code"] or "") or str(src["dict_code"] or "")
            dict_term_code = str(tgt["dict_term_code"] or "") or str(src["dict_term_code"] or "")
            conn.execute(
                "UPDATE kg_nodes SET properties_json = ?, evidence_json = ?, dict_code = ?, "
                "dict_term_code = ?, reviewed_by = 'human', updated_at = ? WHERE id = ?",
                (self.db.json_dumps(tgt_props), self.db.json_dumps(tgt_ev),
                 dict_code, dict_term_code, now, target_id),
            )
            if has_sources:
                src_doc_ids = [
                    r["doc_id"] for r in conn.execute(
                        "SELECT DISTINCT doc_id FROM kg_node_sources WHERE node_id = ? ORDER BY doc_year DESC, updated_at DESC",
                        (target_id,),
                    ).fetchall()
                ]
                if src_doc_ids:
                    conn.execute(
                        "UPDATE kg_nodes SET source_doc_ids_json = ?, source_count = ? WHERE id = ?",
                        (self.db.json_dumps(src_doc_ids), len(src_doc_ids), target_id),
                    )
            # 3) source 标记合并（保留行，同步/列表按 merged 过滤）
            conn.execute(
                "UPDATE kg_nodes SET merged_into = ?, status = 'merged', updated_at = ? WHERE id = ?",
                (target_id, now, source_id),
            )
            # 3.05) 若合并的是 Disease 节点且双方编码不同（如 I42.200x002 并入 I42.200），
            # 同步把关联的 basis_standards / generated_rules 病种编码与名称归并至主病种，消除双码分裂。
            src_code = str(src["dict_term_code"] or src["code"] or "").strip()
            tgt_code = str(dict_term_code or tgt["code"] or "").strip()
            if (src["label"] or "").strip() == "Disease" and src_code and tgt_code and src_code != tgt_code:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "basis_standards" in tables:
                    conn.execute(
                        "UPDATE basis_standards SET disease_code = ?, disease_name = ?, updated_at = ? "
                        "WHERE disease_code = ?",
                        (tgt_code, tgt_name, now, src_code),
                    )
                if "generated_rules" in tables:
                    conn.execute(
                        "UPDATE generated_rules SET disease_code = ?, disease_name = ?, updated_at = ? "
                        "WHERE disease_code = ?",
                        (tgt_code, tgt_name, now, src_code),
                    )
                    conn.execute(
                        "UPDATE generated_rules SET target_disease_code = ?, target_disease_name = ?, updated_at = ? "
                        "WHERE target_disease_code = ?",
                        (tgt_code, tgt_name, now, src_code),
                    )

        # 3.1) 取消同步：源节点与其旧边在业务库置失效、Neo4j 删边/删孤立节点
        if invalidate_remote:
            self._invalidate_business_rows([source_id, *affected_rel_ids, *dupe_ids])

        # 4) 可选：把源名称沉淀为字典同义词（有标准码才挂，防脏字典）
        dict_synonym_added = False
        if also_dict_synonym and dict_term_code and tgt_name:
            dict_synonym_added = self._add_dict_synonym(dict_code, dict_term_code, str(src["name"] or ""))

        return {
            "merged": source_id, "into": target_id, "canonical": tgt_name,
            "migrated_relationships": migrated_start + migrated_end,
            "removed_self_loops": loops,
            "deduplicated_relationships": dupes,
            "dict_synonym_added": dict_synonym_added,
        }

    def standardize_nodes_by_dict(
        self,
        node_ids: list[str] | None = None,
        *,
        invalidate_remote: bool = True,
    ) -> dict[str, Any]:
        """按最新词典与同义词表回刷存量图谱节点：补标准码、归一标准词名、合并同码重复节点。

        - 仅对精确/同义词/检验去方向后缀命中（dm.matched and dm.exact）且类别可挂码的节点生效；
        - 若同类别已存在相同 dict_term_code 或同标准名的存活节点，自动调用 merge_graph_nodes 归并并迁移全部关系；
        - 同步清理已消除的 basis_no_dict_code / no_code / basis_endpoint_no_code 标记。
        """
        from app.services.dict_matcher import get_dict_matcher

        matcher = get_dict_matcher(self.db)
        now = utc_now()

        with self.db.connect() as conn:
            node_cols = {r["name"] for r in conn.execute("PRAGMA table_info(kg_nodes)").fetchall()}
            not_merged = " AND COALESCE(merged_into, '') = ''" if "merged_into" in node_cols else ""
            if node_ids:
                ids = [str(x).strip() for x in node_ids if str(x).strip()]
                if not ids:
                    return {
                        "updated_nodes": 0, "merged_nodes": 0, "updated_relationships": 0,
                        "standardized": [], "merged": [],
                    }
                ph = ",".join("?" * len(ids))
                target_rows = [
                    dict(r)
                    for r in conn.execute(
                        f"SELECT * FROM kg_nodes WHERE status IN ('active', 'pending'){not_merged} AND id IN ({ph})",
                        ids,
                    ).fetchall()
                ]
            else:
                target_rows = [
                    dict(r)
                    for r in conn.execute(
                        f"SELECT * FROM kg_nodes WHERE status IN ('active', 'pending'){not_merged}"
                    ).fetchall()
                ]

            if not target_rows:
                return {
                    "updated_nodes": 0, "merged_nodes": 0, "updated_relationships": 0,
                    "standardized": [], "merged": [],
                }

            all_live = [
                dict(r)
                for r in conn.execute(
                    f"SELECT * FROM kg_nodes WHERE status IN ('active', 'pending'){not_merged}"
                ).fetchall()
            ]
            synced_node_ids: set[str] = set()
            has_sync_log = bool(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'business_sync_log'"
                ).fetchone()
            )
            if has_sync_log:
                synced_node_ids = {
                    str(r["local_id"])
                    for r in conn.execute(
                        "SELECT DISTINCT local_id FROM business_sync_log WHERE entity_type = 'kg_node'"
                    ).fetchall()
                }

        match_inputs = [
            {"id": n["id"], "label": n["label"], "name": n["name"]}
            for n in target_rows
            if str(n.get("name") or "").strip() and self._dict_codable_label(str(n.get("label") or ""))
        ]
        try:
            matches = matcher.match_nodes(match_inputs, "")
        except Exception:
            return {
                "updated_nodes": 0, "merged_nodes": 0, "updated_relationships": 0,
                "standardized": [], "merged": [],
            }

        # 按 (label, term_code) 归组待标准化节点，并把全库已有同码/同标准名节点一并纳入寻找主存活节点
        groups: dict[tuple[str, str], dict[str, Any]] = {}
        live_by_id = {n["id"]: n for n in all_live}

        for n in target_rows:
            dm = matches.get(n["id"])
            if dm is None or not dm.matched or not dm.exact or not dm.term_code or not dm.standard_term:
                continue
            label = str(n.get("label") or "").strip()
            code = str(dm.term_code).strip()
            std_name = str(dm.standard_term).strip()
            dcode = str(dm.dict_code or "").strip()
            curr_name = str(n.get("name") or "").strip()
            curr_code = str(n.get("dict_term_code") or "").strip()
            curr_flags = self.db.json_loads(n.get("quality_flags"), []) or []
            needs_self_fix = (
                curr_name != std_name
                or curr_code != code
                or "basis_no_dict_code" in curr_flags
                or "no_code" in curr_flags
            )
            # 查找同类别下已有同标准码或同标准名的其他存活节点
            siblings = [
                other for other in all_live
                if other["id"] != n["id"]
                and str(other.get("label") or "").strip() == label
                and (
                    str(other.get("dict_term_code") or "").strip() == code
                    or str(other.get("name") or "").strip() == std_name
                )
            ]
            if not needs_self_fix and not siblings:
                continue
            grp = groups.setdefault(
                (label, code),
                {"label": label, "code": code, "dict_code": dcode, "standard_term": std_name, "member_ids": set()},
            )
            grp["member_ids"].add(n["id"])
            for sib in siblings:
                grp["member_ids"].add(sib["id"])

        standardized_out: list[dict[str, str]] = []
        merged_out: list[dict[str, Any]] = []
        updated_nodes = 0
        merged_nodes = 0
        updated_rels = 0
        blocking_node_flags = {"basis_no_dict_code", "dict_conflict", "invalid_entity_name", "unknown_type", "empty_shell"}

        def _clean_endpoint_rels(conn: Any, target_id: str, canonical_name: str) -> int:
            changed_r = 0
            c1 = conn.execute(
                "UPDATE kg_relationships SET start_node_name = ?, updated_at = ? "
                "WHERE start_node_id = ? AND start_node_name != ?",
                (canonical_name, now, target_id, canonical_name),
            ).rowcount or 0
            c2 = conn.execute(
                "UPDATE kg_relationships SET end_node_name = ?, updated_at = ? "
                "WHERE end_node_id = ? AND end_node_name != ?",
                (canonical_name, now, target_id, canonical_name),
            ).rowcount or 0
            changed_r += c1 + c2
            rel_rows = conn.execute(
                "SELECT id, status, quality_flags FROM kg_relationships "
                "WHERE (start_node_id = ? OR end_node_id = ?) AND status IN ('active', 'pending')",
                (target_id, target_id),
            ).fetchall()
            for r in rel_rows:
                flags = self.db.json_loads(r["quality_flags"], []) or []
                if not isinstance(flags, list) or "basis_endpoint_no_code" not in flags:
                    continue
                new_flags = [f for f in flags if f != "basis_endpoint_no_code"]
                new_status = "active" if (r["status"] == "pending" and not new_flags) else r["status"]
                conn.execute(
                    "UPDATE kg_relationships SET quality_flags = ?, status = ?, updated_at = ? WHERE id = ?",
                    (self.db.json_dumps(new_flags), new_status, now, r["id"]),
                )
                changed_r += 1
            return changed_r

        for (_label, code), grp in groups.items():
            members = [live_by_id[mid] for mid in grp["member_ids"] if mid in live_by_id]
            if not members:
                continue
            std_name = grp["standard_term"]
            dcode = grp["dict_code"]

            # 选主存活节点：优先已同步 / 已挂标准码且已标准名 / active / 名称更接近标准名
            def _pick_key(m: dict[str, Any]) -> tuple[int, int, int, int, int]:
                m_name = str(m.get("name") or "").strip()
                m_code = str(m.get("dict_term_code") or "").strip()
                return (
                    0 if (m_code == code and m_name == std_name) else 1,
                    0 if m["id"] in synced_node_ids else 1,
                    0 if m.get("status") == "active" else 1,
                    0 if m_name == std_name else 1,
                    -len(m_name),
                )

            members.sort(key=_pick_key)
            survivor = members[0]
            sid = survivor["id"]
            old_name = str(survivor.get("name") or "").strip()
            old_code = str(survivor.get("dict_term_code") or "").strip()

            with self.db.connect() as conn:
                row = conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (sid,)).fetchone()
                if row is None:
                    continue
                ev = self.db.json_loads(row["evidence_json"], {})
                if not isinstance(ev, dict):
                    ev = {}
                if old_name and old_name != std_name:
                    aliases = [str(a) for a in (ev.get("aliases") or []) if str(a).strip()]
                    if old_name not in aliases:
                        aliases.append(old_name)
                    ev["aliases"] = aliases
                flags = self.db.json_loads(row["quality_flags"], []) or []
                if not isinstance(flags, list):
                    flags = []
                new_flags = [f for f in flags if f not in ("basis_no_dict_code", "no_code")]
                new_status = row["status"]
                if new_status == "pending" and not any(f in blocking_node_flags for f in new_flags):
                    new_status = "active"

                if (
                    old_name != std_name
                    or old_code != code
                    or str(row["dict_code"] or "") != dcode
                    or new_flags != flags
                    or new_status != row["status"]
                ):
                    conn.execute(
                        "UPDATE kg_nodes SET name = ?, dict_code = ?, dict_term_code = ?, "
                        "quality_flags = ?, evidence_json = ?, status = ?, updated_at = ? WHERE id = ?",
                        (
                            std_name, dcode, code,
                            self.db.json_dumps(new_flags), self.db.json_dumps(ev),
                            new_status, now, sid,
                        ),
                    )
                    updated_nodes += 1
                    standardized_out.append({
                        "node_id": sid,
                        "old_name": old_name,
                        "new_name": std_name,
                        "code": code,
                    })
                updated_rels += _clean_endpoint_rels(conn, sid, std_name)

            # 合并同组其余节点到主存活节点
            for dup in members[1:]:
                try:
                    mres = self.merge_graph_nodes(
                        dup["id"], sid, also_dict_synonym=False, invalidate_remote=invalidate_remote,
                    )
                    merged_nodes += 1
                    merged_out.append({
                        "source_id": dup["id"],
                        "source_name": str(dup.get("name") or ""),
                        "target_id": sid,
                        "target_name": std_name,
                        "code": code,
                        "migrated_relationships": mres.get("migrated_relationships", 0),
                    })
                except Exception as exc:
                    logger.warning("standardize merge %s -> %s skipped: %s", dup["id"], sid, exc)

            if len(members) > 1:
                with self.db.connect() as conn:
                    updated_rels += _clean_endpoint_rels(conn, sid, std_name)

        return {
            "updated_nodes": updated_nodes,
            "merged_nodes": merged_nodes,
            "updated_relationships": updated_rels,
            "standardized": standardized_out,
            "merged": merged_out,
        }

    def _add_dict_synonym(self, dict_code: str, term_code: str, synonym: str) -> bool:
        """把人工合并确认的同义词写入字典镜像（nlp_lexicon_terms.synonyms_json）。

        只在词条已有标准编码时挂靠；写入后失效匹配器缓存（行数不变，
        _built_rows 比对感知不到 synonyms 变化，必须显式置脏）。
        """
        synonym = (synonym or "").strip()
        if not synonym or not term_code:
            return False
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT id, term, synonyms_json FROM nlp_lexicon_terms WHERE code = ? LIMIT 1",
                (term_code,),
            ).fetchone()
            if row is None:
                return False
            try:
                synonyms = json.loads(row["synonyms_json"] or "[]")
            except (TypeError, ValueError):
                synonyms = []
            if synonym == row["term"] or synonym in synonyms:
                return False
            synonyms.append(synonym)
            conn.execute(
                "UPDATE nlp_lexicon_terms SET synonyms_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(synonyms, ensure_ascii=False), utc_now(), row["id"]),
            )
        try:
            self._dict_matcher_reset()
        except Exception:
            pass
        return True

    def _dict_matcher_reset(self) -> None:
        """Invalidate the shared dict matcher so new synonyms take effect."""
        from app.services.dict_matcher import invalidate_dict_matcher  # noqa: PLC0415

        invalidate_dict_matcher(self.db)
    # ── knowledge review workflow ──

    def approve_pending_knowledge(self, doc_id: str, item_ids: list[str] | None = None) -> dict[str, int]:
        """Flip pending knowledge items of a doc to active (approved).

        If `item_ids` is None, every pending item of the doc is approved.
        Only approved (active) items may later be synced to the business DB.
        """
        now = utc_now()
        with self.db.connect() as conn:
            if item_ids:
                placeholders = ",".join("?" * len(item_ids))
                approved = conn.execute(
                    f"UPDATE knowledge_items SET status = 'active', updated_at = ? "
                    f"WHERE doc_id = ? AND status = 'pending' AND id IN ({placeholders})",
                    (now, doc_id, *item_ids),
                ).rowcount or 0
            else:
                approved = conn.execute(
                    "UPDATE knowledge_items SET status = 'active', updated_at = ? "
                    "WHERE doc_id = ? AND status = 'pending'",
                    (now, doc_id),
                ).rowcount or 0
        return {"approved_items": int(approved)}

    def reject_pending_knowledge(self, doc_id: str, item_ids: list[str] | None = None) -> dict[str, int]:
        """Discard pending knowledge items (and their sections).

        If `item_ids` is None, every pending item of the doc is removed.
        Approved items are never touched.
        """
        with self.db.connect() as conn:
            if item_ids:
                placeholders = ",".join("?" * len(item_ids))
                where = f"doc_id = ? AND status = 'pending' AND id IN ({placeholders})"
                params: tuple[Any, ...] = (doc_id, *item_ids)
            else:
                where = "doc_id = ? AND status = 'pending'"
                params = (doc_id,)
            deleted_sections = conn.execute(
                f"DELETE FROM knowledge_sections WHERE knowledge_id IN "
                f"(SELECT id FROM knowledge_items WHERE {where})",
                params,
            ).rowcount or 0
            deleted_items = conn.execute(
                f"DELETE FROM knowledge_items WHERE {where}", params,
            ).rowcount or 0
        return {"deleted_items": int(deleted_items), "deleted_sections": int(deleted_sections)}

    # ── cascade & per-row delete ──

    def _invalidate_business_rows(self, local_ids: list[str], doc_title: str | None = None) -> dict:
        """删除知识图谱实体前通知业务库：置 ``VALID_FLAG=0, SYNC_STATUS=0``。

        只处理 business_sync_log 里有映射的实体，且**不删映射**——消费端靠它
        重试、对账脚本靠它定位业务行。Oracle 不可用/映射缺失时静默跳过，
        不阻断本地删除，由 scripts/reconcile_graph_sync.py 兜底。
        """
        ids = [str(x) for x in local_ids if str(x or "").strip()]
        if not ids:
            return {}
        try:
            with self.db.connect() as conn:
                hit = conn.execute(
                    "SELECT 1 FROM business_sync_log "
                    "WHERE entity_type IN ('kg_node','kg_relationship') "
                    f"AND local_id IN ({','.join('?' * len(ids))}) LIMIT 1",
                    ids,
                ).fetchone()
            if not hit and not doc_title:
                return {}
        except Exception:
            return {}
        try:
            if getattr(self, "_biz_sync_service", None) is None:
                # 回归（复查实报）：相对导入 `.business_sync_service` 解析到
                # app.services.knowledge_center.business_sync_service——不存在，
                # ImportError 被 except 吞掉，业务失效从未真正执行。
                from app.services.business_sync_service import BusinessSyncService

                self._biz_sync_service = BusinessSyncService(self.db, self.settings)
            return self._biz_sync_service.invalidate_local_entities(ids, doc_title=doc_title) or {}
        except Exception as exc:  # 删除主流程不能被业务库可用性阻塞
            logger.warning("business invalidation failed (%d ids): %s", len(ids), exc)
            return {}

    def _invalidate_business_rules(
        self, standard_ids: list[str], rule_ids: list[str]
    ) -> dict[str, int]:
        """删除依据标准/组合规则前通知业务库置 VALID_FLAG=0（仅处理曾同步过的条目，非致命）。"""
        s_ids = [str(x).strip() for x in standard_ids if str(x or "").strip()]
        r_ids = [str(x).strip() for x in rule_ids if str(x or "").strip()]
        if not s_ids and not r_ids:
            return {}
        synced_s: list[str] = []
        synced_r: list[str] = []
        try:
            with self.db.connect() as conn:
                has_log = bool(
                    conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'business_sync_log'"
                    ).fetchone()
                )
                if not has_log:
                    return {}
                if s_ids:
                    ph = ",".join("?" * len(s_ids))
                    synced_s = [
                        str(r["local_id"])
                        for r in conn.execute(
                            f"SELECT DISTINCT local_id FROM business_sync_log "
                            f"WHERE entity_type = 'kg_standard' AND local_id IN ({ph})",
                            s_ids,
                        ).fetchall()
                    ]
                if r_ids:
                    ph = ",".join("?" * len(r_ids))
                    synced_r = [
                        str(r["local_id"])
                        for r in conn.execute(
                            f"SELECT DISTINCT local_id FROM business_sync_log "
                            f"WHERE entity_type = 'kg_rule' AND local_id IN ({ph})",
                            r_ids,
                        ).fetchall()
                    ]
        except Exception:
            return {}
        if not synced_s and not synced_r:
            return {}
        try:
            if getattr(self, "_biz_sync_service", None) is None:
                from app.services.business_sync_service import BusinessSyncService

                self._biz_sync_service = BusinessSyncService(self.db, self.settings)
            return self._biz_sync_service.invalidate_standards_and_rules(synced_s, synced_r) or {}
        except Exception as exc:
            logger.warning("business standards/rules invalidation failed: %s", exc)
            return {}

    def delete_document_cascade(self, doc_id: str) -> dict[str, int]:
        """Hard-delete every knowledge / graph artefact tied to a document.

        Knowledge property chunks (id = `<kid>_prop_<pid>`) are not in
        `knowledge_sections` and become orphans here — acceptable for MVP
        because their `source_id` no longer points anywhere in SQLite, so
        search results won't surface them.
        """
        graph_stats: dict = {}
        with self.db.connect() as conn:
            doc_row = conn.execute("SELECT title FROM documents WHERE id = ?", (doc_id,)).fetchone()
            doc_title = str(doc_row["title"] or "") if doc_row else ""
            section_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM knowledge_sections WHERE knowledge_id IN "
                "(SELECT id FROM knowledge_items WHERE doc_id = ?)", (doc_id,),
            ).fetchall()]
            item_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM knowledge_items WHERE doc_id = ?", (doc_id,),
            ).fetchall()]
            has_sources = ensure_source_tables_exist(conn)
            if has_sources:
                reduce_stats = remove_doc_sources_and_reduce(conn, doc_id)
                node_ids = reduce_stats["deleted_nodes"]
                rel_ids = reduce_stats["deleted_rels"]
                d_nodes = len(node_ids)
                d_rels = len(rel_ids)
                # 仅当没有任何共享主节点存活时才允许按 doc_title 兜底失效，
                # 防止删 1 篇指南误把其它指南仍在支撑的 CDSS 唯一主节点置失效。
                fallback_title = "" if (reduce_stats["updated_nodes"] or reduce_stats["updated_rels"]) else doc_title
                graph_stats = self._invalidate_business_rows(node_ids + rel_ids, doc_title=fallback_title)
            else:
                node_ids = [r["id"] for r in conn.execute(
                    "SELECT id FROM kg_nodes WHERE doc_id = ?", (doc_id,),
                ).fetchall()]
                rel_ids = [r["id"] for r in conn.execute(
                    "SELECT id FROM kg_relationships WHERE doc_id = ?", (doc_id,),
                ).fetchall()]
                graph_stats = self._invalidate_business_rows(node_ids + rel_ids, doc_title=doc_title)
                d_nodes = conn.execute("DELETE FROM kg_nodes WHERE doc_id = ?", (doc_id,)).rowcount or 0
                if node_ids:
                    ph = ",".join("?" * len(node_ids))
                    d_rels = conn.execute(
                        f"DELETE FROM kg_relationships WHERE doc_id = ? "
                        f"OR start_node_id IN ({ph}) OR end_node_id IN ({ph})",
                        (doc_id, *node_ids, *node_ids),
                    ).rowcount or 0
                else:
                    d_rels = conn.execute(
                        "DELETE FROM kg_relationships WHERE doc_id = ?", (doc_id,),
                    ).rowcount or 0
            if item_ids:
                ph = ",".join("?" * len(item_ids))
                try:
                    conn.execute(f"DELETE FROM business_sync_log WHERE local_id IN ({ph})", item_ids)
                except Exception:
                    pass

            d_sections = conn.execute(
                "DELETE FROM knowledge_sections WHERE knowledge_id IN "
                "(SELECT id FROM knowledge_items WHERE doc_id = ?)", (doc_id,),
            ).rowcount or 0
            d_items = conn.execute(
                "DELETE FROM knowledge_items WHERE doc_id = ?", (doc_id,),
            ).rowcount or 0

            # 任务记录：多文档任务要等它引用的文档全删完才清，否则会丢掉
            # 其它文档的抽取历史。doc_ids_json 由 task_service 补充建列，
            # 只起过 KnowledgeCenterService 的库里可能还没有。
            surviving_docs = {r["id"] for r in conn.execute("SELECT id FROM documents").fetchall()}
            job_cols = {r["name"] for r in conn.execute(
                "PRAGMA table_info(knowledge_extraction_jobs)").fetchall()}
            if "doc_ids_json" in job_cols:
                job_rows = conn.execute(
                    "SELECT id, doc_id, doc_ids_json FROM knowledge_extraction_jobs "
                    "WHERE doc_id = ? OR instr(COALESCE(doc_ids_json, ''), ?) > 0",
                    (doc_id, f'"{doc_id}"'),
                ).fetchall()
            else:
                job_rows = conn.execute(
                    "SELECT id, doc_id, '' AS doc_ids_json FROM knowledge_extraction_jobs WHERE doc_id = ?",
                    (doc_id,),
                ).fetchall()
            job_ids: list[str] = []
            for job in job_rows:
                try:
                    referenced = json.loads(job["doc_ids_json"] or "[]") or [job["doc_id"]]
                except (TypeError, ValueError):
                    referenced = [job["doc_id"]]
                if [d for d in referenced if d != doc_id and d in surviving_docs]:
                    continue
                job_ids.append(job["id"])
            d_jobs = 0
            if job_ids:
                ph = ",".join("?" * len(job_ids))
                d_jobs = conn.execute(
                    f"DELETE FROM knowledge_extraction_jobs WHERE id IN ({ph})", job_ids,
                ).rowcount or 0
            # 抽取缓存：键形如 `<kind>:<doc_id>:<模板>:<模型>:<哈希>`
            d_cache = conn.execute(
                "DELETE FROM extraction_cache WHERE instr(cache_key, ?) > 0",
                (f":{doc_id}:",),
            ).rowcount or 0

            # 规则中心级联清理（依据标准 basis_standards + 组合规则 generated_rules）：
            # 1) 单项依据标准：若绑定的边已删除或不再存活且属于本文档则删除；
            #    若该边被其它存活指南共同支撑则改挂存活 doc_id，不误删。
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
            }
            deleted_standard_ids: list[str] = []
            deleted_rule_ids: list[str] = []
            staled_rules = 0
            now_ts = utc_now()
            rel_id_set = set(rel_ids)
            surviving_rel_ids = {
                str(r["id"])
                for r in conn.execute(
                    "SELECT id FROM kg_relationships WHERE status IN ('active', 'pending')"
                ).fetchall()
            }

            if "basis_standards" in tables:
                std_rows = conn.execute(
                    "SELECT id, edge_id, doc_id FROM basis_standards"
                ).fetchall()
                for s in std_rows:
                    sid = str(s["id"])
                    eid = str(s["edge_id"] or "")
                    s_doc = str(s["doc_id"] or "")
                    if (eid and eid in rel_id_set) or (s_doc == doc_id and eid not in surviving_rel_ids):
                        deleted_standard_ids.append(sid)
                    elif s_doc == doc_id and eid in surviving_rel_ids:
                        # 多文档共享边仍存活：将标准的 doc_id 改挂到该边当前存活 doc_id
                        edge_doc = conn.execute(
                            "SELECT doc_id FROM kg_relationships WHERE id = ?", (eid,)
                        ).fetchone()
                        if edge_doc and str(edge_doc["doc_id"] or "") and str(edge_doc["doc_id"]) != doc_id:
                            conn.execute(
                                "UPDATE basis_standards SET doc_id = ?, updated_at = ? WHERE id = ?",
                                (str(edge_doc["doc_id"]), now_ts, sid),
                            )
                if deleted_standard_ids:
                    ph = ",".join("?" * len(deleted_standard_ids))
                    conn.execute(
                        f"DELETE FROM basis_standards WHERE id IN ({ph})",
                        deleted_standard_ids,
                    )

            deleted_std_set = set(deleted_standard_ids)
            surviving_std_ids: set[str] = set()
            if "basis_standards" in tables:
                surviving_std_ids = {
                    str(r["id"])
                    for r in conn.execute("SELECT id FROM basis_standards").fetchall()
                }

            if "generated_rules" in tables:
                rule_rows = conn.execute(
                    "SELECT id, doc_id, source_edge_ids, condition_json, status FROM generated_rules"
                ).fetchall()
                for rule in rule_rows:
                    rid = str(rule["id"])
                    r_doc = str(rule["doc_id"] or "")
                    try:
                        src_edges = [str(e) for e in json.loads(rule["source_edge_ids"] or "[]") if str(e)]
                    except (TypeError, ValueError):
                        src_edges = []
                    try:
                        cond = json.loads(rule["condition_json"] or "{}")
                        leaves = cond.get("leaves") if isinstance(cond, dict) else []
                        leaf_stds = [
                            str(lf.get("standard_id"))
                            for lf in (leaves or [])
                            if isinstance(lf, dict) and lf.get("standard_id")
                        ]
                        leaf_edges = [
                            str(lf.get("edge_id"))
                            for lf in (leaves or [])
                            if isinstance(lf, dict) and lf.get("edge_id")
                        ]
                    except (TypeError, ValueError):
                        leaf_stds = []
                        leaf_edges = []
                    all_edges = list(dict.fromkeys([*src_edges, *leaf_edges]))
                    touched_by_doc = (
                        r_doc == doc_id
                        or any(e in rel_id_set for e in all_edges)
                        or any(s in deleted_std_set for s in leaf_stds)
                    )
                    if not touched_by_doc:
                        continue
                    has_surviving_edge = any(e in surviving_rel_ids for e in all_edges)
                    has_surviving_std = any(s in surviving_std_ids for s in leaf_stds)
                    if has_surviving_edge or has_surviving_std:
                        # 跨文档组合规则仍有其他文档边/标准支撑：置 stale 提醒复核而不误删
                        if rule["status"] != "stale":
                            conn.execute(
                                "UPDATE generated_rules SET status = 'stale', updated_at = ? WHERE id = ?",
                                (now_ts, rid),
                            )
                            staled_rules += 1
                    else:
                        deleted_rule_ids.append(rid)
                if deleted_rule_ids:
                    ph = ",".join("?" * len(deleted_rule_ids))
                    conn.execute(
                        f"DELETE FROM generated_rules WHERE id IN ({ph})",
                        deleted_rule_ids,
                    )
            # 字典候选：出处随文档一起删；删完没有任何出处、也没审过或发布过的候选一并清掉，
            # 不给审核队列留无法核对的僵尸行。同义词页 AI 建议的新词候选本来就没有文档出处，
            # 靠 decision_json 里的来源标记认出来并跳过，否则删任何一篇文档都会把它们带走。
            d_candidates = 0
            try:
                from app.services.dict_candidates import ensure_tables
                from app.services.dict_local_synonyms import AI_NEW_TERM_ORIGIN

                ensure_tables(conn)
                conn.execute("DELETE FROM dict_candidate_sources WHERE doc_id = ?", (doc_id,))
                d_candidates = conn.execute(
                    "DELETE FROM dict_candidates WHERE NOT EXISTS ("
                    "SELECT 1 FROM dict_candidate_sources s WHERE s.candidate_id = dict_candidates.id) "
                    "AND review_status = 'pending' AND publish_status = 'none' "
                    "AND json_extract(decision_json, '$.origin') IS NOT ?",
                    (AI_NEW_TERM_ORIGIN,),
                ).rowcount or 0
            except Exception:
                logger.exception("dict candidate cleanup skipped for document %s", doc_id)

        rule_stats = self._invalidate_business_rules(deleted_standard_ids, deleted_rule_ids)
        if (deleted_standard_ids or deleted_rule_ids) and not rule_stats.get("failed"):
            try:
                with self.db.connect() as conn:
                    if deleted_standard_ids:
                        ph = ",".join("?" * len(deleted_standard_ids))
                        conn.execute(
                            f"DELETE FROM business_sync_log WHERE entity_type = 'kg_standard' AND local_id IN ({ph})",
                            deleted_standard_ids,
                        )
                    if deleted_rule_ids:
                        ph = ",".join("?" * len(deleted_rule_ids))
                        conn.execute(
                            f"DELETE FROM business_sync_log WHERE entity_type = 'kg_rule' AND local_id IN ({ph})",
                            deleted_rule_ids,
                        )
            except Exception:
                pass

        vector_ids = section_ids + node_ids + rel_ids
        deleted_vectors = self.vector_service.delete_by_ids(vector_ids) if self.vector_service else 0
        stats = {
            "deleted_sections": int(d_sections),
            "deleted_knowledge_items": int(d_items),
            "deleted_kg_nodes": int(d_nodes),
            "deleted_kg_relationships": int(d_rels),
            "deleted_basis_standards": len(deleted_standard_ids),
            "deleted_generated_rules": len(deleted_rule_ids),
            "staled_generated_rules": int(staled_rules),
            "deleted_extraction_jobs": int(d_jobs),
            "deleted_cache_rows": int(d_cache),
            "deleted_dict_candidates": int(d_candidates),
            "deleted_vectors": int(deleted_vectors),
            "invalidated_standards": int(rule_stats.get("invalidated_standards") or 0),
            "invalidated_rules": int(rule_stats.get("invalidated_rules") or 0),
        }
        # 业务库 / Neo4j 侧的删除传播结果（Oracle 不可用不影响本地删除）。
        for key in ("invalidated_nodes", "invalidated_relationships", "failed",
                    "neo_deleted_nodes", "neo_deleted_relationships", "neo_skipped",
                    "neo_left_nodes", "neo_left_relationships"):
            stats[f"graph_{key}"] = int(graph_stats.get(key) or 0) if graph_stats else 0
        return stats

    def delete_knowledge_item(self, item_id: str) -> dict[str, int]:
        """Delete a single knowledge_item + its sections + section vector chunks."""
        with self.db.connect() as conn:
            if not conn.execute("SELECT 1 FROM knowledge_items WHERE id = ?", (item_id,)).fetchone():
                raise KeyError(f"Knowledge item not found: {item_id}")
            section_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM knowledge_sections WHERE knowledge_id = ?", (item_id,),
            ).fetchall()]
            try:
                conn.execute("DELETE FROM business_sync_log WHERE local_id = ? AND entity_type = 'knowledge'", (item_id,))
            except Exception:
                pass
            d_sections = conn.execute("DELETE FROM knowledge_sections WHERE knowledge_id = ?", (item_id,)).rowcount or 0
            d_items = conn.execute("DELETE FROM knowledge_items WHERE id = ?", (item_id,)).rowcount or 0
        deleted_vectors = self.vector_service.delete_by_ids(section_ids) if self.vector_service else 0
        return {"deleted_sections": int(d_sections), "deleted_knowledge_items": int(d_items), "deleted_vectors": int(deleted_vectors)}

    def delete_kg_node(self, node_id: str) -> dict[str, int]:
        """Delete a single kg_node + its relationships (active + pending) + vector chunks."""
        with self.db.connect() as conn:
            node = conn.execute("SELECT doc_id FROM kg_nodes WHERE id = ?", (node_id,)).fetchone()
            if not node:
                raise KeyError(f"KG node not found: {node_id}")
            rel_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM kg_relationships WHERE start_node_id = ? OR end_node_id = ?", (node_id, node_id),
            ).fetchall()]
            self._invalidate_business_rows([node_id] + rel_ids)
            if ensure_source_tables_exist(conn):
                if rel_ids:
                    rph = ",".join("?" * len(rel_ids))
                    conn.execute(f"DELETE FROM kg_rel_sources WHERE rel_id IN ({rph})", tuple(rel_ids))
                conn.execute("DELETE FROM kg_node_sources WHERE node_id = ?", (node_id,))
            d_rels = conn.execute(
                "DELETE FROM kg_relationships WHERE start_node_id = ? OR end_node_id = ?", (node_id, node_id),
            ).rowcount or 0
            d_nodes = conn.execute("DELETE FROM kg_nodes WHERE id = ?", (node_id,)).rowcount or 0
            # 删节点会带走它的边，可能让其邻居失去挂靠：重算该文件状态
            if node["doc_id"]:
                self._refresh_graph_attachment(node["doc_id"], conn)
        deleted_vectors = self.vector_service.delete_by_ids([node_id, *rel_ids]) if self.vector_service else 0
        return {"deleted_kg_nodes": int(d_nodes), "deleted_kg_relationships": int(d_rels), "deleted_vectors": int(deleted_vectors)}

    def delete_kg_relationship(self, rel_id: str) -> dict[str, int]:
        with self.db.connect() as conn:
            rel = conn.execute("SELECT doc_id FROM kg_relationships WHERE id = ?", (rel_id,)).fetchone()
            if not rel:
                raise KeyError(f"KG relationship not found: {rel_id}")
            self._invalidate_business_rows([rel_id])
            if ensure_source_tables_exist(conn):
                conn.execute("DELETE FROM kg_rel_sources WHERE rel_id = ?", (rel_id,))
            d = conn.execute("DELETE FROM kg_relationships WHERE id = ?", (rel_id,)).rowcount or 0
            # 关系删掉可能让节点失去唯一挂靠：重新结算该文件的状态，
            # 断开的主干/叶子回到“未挂接”（数据保留，等人工补关系）。
            demoted = self._refresh_graph_attachment(rel["doc_id"], conn) if rel["doc_id"] else 0
        deleted_vectors = self.vector_service.delete_by_ids([rel_id]) if self.vector_service else 0
        return {"deleted_kg_relationships": int(d), "deleted_vectors": int(deleted_vectors),
                "attachment_changed": int(demoted)}

    def purge_orphan_graph(self, apply: bool = False) -> dict[str, int]:
        """清理无主图谱节点 + 悬空关系（可 dry-run）。

        无主 = ``doc_id`` 为空、或指向已不存在的文档——典型来源是绕过服务
        直接写库的种子脚本（如 scripts/import_exam_basis_seeds.py）和历史
        数据的 doc_id 丢失。它们不属于任何文档，按文档级联删除永远碰不到，
        于是"文档删完了，图谱节点实例里还剩 N 条"。

        只删**没有被任何存活关系引用**的无主节点：仍挂在有效边上的节点是
        别的文档在用的概念节点，删了会连带毁掉那些图。悬空关系（任一端节点
        已不存在）先删——它们还会把已删实体重新同步回业务库。

        删除前先走业务库传播（Oracle 置失效 + Neo4j 删边/孤立节点）。
        ``apply=False`` 只统计不落库。
        """
        with self.db.connect() as conn:
            doc_ids = {r["id"] for r in conn.execute("SELECT id FROM documents").fetchall()}
            node_rows = conn.execute("SELECT id, doc_id FROM kg_nodes").fetchall()
            rel_rows = conn.execute(
                "SELECT id, start_node_id, end_node_id FROM kg_relationships").fetchall()
        node_ids = {r["id"] for r in node_rows}
        orphan_nodes = {r["id"] for r in node_rows
                        if not r["doc_id"] or str(r["doc_id"]) not in doc_ids}
        dangling = {r["id"] for r in rel_rows
                    if r["start_node_id"] not in node_ids or r["end_node_id"] not in node_ids}
        live_rels = [r for r in rel_rows if r["id"] not in dangling]
        referenced = {r["start_node_id"] for r in live_rels} | {r["end_node_id"] for r in live_rels}
        drop_nodes = sorted(orphan_nodes - referenced)
        stats = {
            "orphan_nodes": len(drop_nodes),
            "orphan_nodes_kept": len(orphan_nodes) - len(drop_nodes),
            "dangling_relationships": len(dangling),
            "deleted_nodes": 0, "deleted_relationships": 0, "deleted_vectors": 0,
        }
        if not apply or (not drop_nodes and not dangling):
            return stats
        try:
            self._invalidate_business_rows(drop_nodes + sorted(dangling))
        except Exception as exc:  # 清理不能被业务库可用性阻塞
            logger.warning("orphan graph invalidation failed: %s", exc)
        with self.db.connect() as conn:
            if dangling:
                ph = ",".join("?" * len(dangling))
                stats["deleted_relationships"] = conn.execute(
                    f"DELETE FROM kg_relationships WHERE id IN ({ph})", tuple(dangling),
                ).rowcount or 0
            if drop_nodes:
                ph = ",".join("?" * len(drop_nodes))
                stats["deleted_nodes"] = conn.execute(
                    f"DELETE FROM kg_nodes WHERE id IN ({ph})", tuple(drop_nodes),
                ).rowcount or 0
        ids = drop_nodes + sorted(dangling)
        if self.vector_service and ids:
            stats["deleted_vectors"] = int(self.vector_service.delete_by_ids(ids) or 0)
        logger.info("orphan graph purged: %s", stats)
        return stats

    def update_knowledge_item(self, item_id: str, title: str | None = None, content: dict[str, Any] | None = None) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (item_id,)).fetchone()
            if not row:
                raise KeyError(f"Knowledge item not found: {item_id}")
            current_title = title if title is not None else row["title"]
            current_content = self.db.json_loads(row["content_json"], {}) or {}
            if content is not None:
                current_content.update(content)
            now = utc_now()
            # Recalculate quality_score and quality_flags on update
            spec = {}
            template_id = row["template_id"] if "template_id" in row.keys() else None
            if template_id:
                tpl_row = conn.execute("SELECT payload_json FROM knowledge_templates WHERE id = ?", (template_id,)).fetchone()
                if tpl_row:
                    spec = self.db.json_loads(tpl_row["payload_json"], {}) or {}
            quality_score, quality_flags = self._knowledge_quality(
                spec, current_title, current_title,
                current_content.get("properties") or {},
                current_content.get("content") or {},
            )
            conn.execute(
                "UPDATE knowledge_items SET title = ?, content_json = ?, quality_score = ?, quality_flags = ?, updated_at = ? WHERE id = ?",
                (current_title, self.db.json_dumps(current_content), quality_score, self.db.json_dumps(quality_flags), now, item_id),
            )
            if content and "content" in content and isinstance(content["content"], dict):
                for sid, text in content["content"].items():
                    conn.execute(
                        "UPDATE knowledge_sections SET content = ? WHERE knowledge_id = ? AND section_id = ?",
                        (str(text), item_id, str(sid)),
                    )
            updated_row = dict(conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (item_id,)).fetchone())
            updated_row["content"] = self.db.json_loads(updated_row.pop("content_json"), {})
            return updated_row

    def update_kg_node(
        self,
        node_id: str,
        name: str | None = None,
        label: str | None = None,
        code: str | None = None,
        properties: dict[str, Any] | None = None,
        status: str | None = None,
        resolved_conflict_keys: list[str] | None = None,
        adopted_property_sources: dict[str, str] | None = None,
        ai_adopted_fields: list[str] | None = None,
    ) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (node_id,)).fetchone()
            if not row:
                raise KeyError(f"KG node not found: {node_id}")
            old_name = row["name"]
            new_name = name.strip() if name is not None and name.strip() else row["name"]
            new_label = label.strip() if label is not None and label.strip() else row["label"]
            new_code = code if code is not None else row["code"]
            # 回归：status 无枚举校验会被任意字符串绕过审核闸门。
            if status is not None and status not in _KG_STATUSES:
                raise ValueError(f"status 必须是 {list(_KG_STATUSES)}")
            new_status = status if status is not None else row["status"]
            # 回归：pending→active 是人工放行动作，补记血缘 reviewed_by='human'
            # （已有血缘如 AI 采纳的 'ai' 不覆盖）。
            new_reviewed_by = row["reviewed_by"]
            if new_status == "active" and row["status"] == "pending" and not (new_reviewed_by or "").strip():
                new_reviewed_by = "human"
            # 采纳单节点 AI 核对的属性建议后保存：血缘记 'ai'（可用「回滚 AI 批量采纳」整批撤回）
            adopted_fields = [str(k).strip()[:60] for k in (ai_adopted_fields or []) if str(k or "").strip()][:20]
            if adopted_fields and new_status == "active":
                new_reviewed_by = "ai"

            curr_props = self.db.json_loads(row["properties_json"], {}) or {}
            if properties is not None:
                curr_props = dict(properties)
            # 溯源联动：人工改值的属性不再是抽取原文的产物，对应
            # evidence 条目作废（改写值=人工断言，保留旧 span 会误导
            # 审核与同步）。值未变的条目保留；若指定了多文档采纳来源，
            # 则从 kg_node_sources 迁移目标文档的属性原文依据。
            evidence_doc = self.db.json_loads(row["evidence_json"], {}) or {}
            if properties is not None and isinstance(evidence_doc, dict):
                old_props = self.db.json_loads(row["properties_json"], {}) or {}
                existing_spans = evidence_doc.get("properties") if isinstance(evidence_doc.get("properties"), dict) else {}
                changed = {
                    pid for pid, val in (properties or {}).items()
                    if str(val or "").strip() != str(old_props.get(pid) or "").strip()
                }
                kept_spans = {
                    pid: span for pid, span in existing_spans.items()
                    if pid not in changed
                }
                if adopted_property_sources and ensure_source_tables_exist(conn):
                    for pid, src_doc_id in adopted_property_sources.items():
                        src_did = str(src_doc_id or "").strip()
                        if not pid or not src_did or pid not in curr_props:
                            continue
                        src_row = conn.execute(
                            "SELECT evidence_json FROM kg_node_sources WHERE node_id = ? AND doc_id = ? LIMIT 1",
                            (node_id, src_did),
                        ).fetchone()
                        if not src_row:
                            continue
                        src_ev = self.db.json_loads(src_row["evidence_json"], {}) or {}
                        src_spans = src_ev.get("properties") if isinstance(src_ev, dict) else None
                        if isinstance(src_spans, dict) and isinstance(src_spans.get(pid), dict):
                            adopted_span = dict(src_spans[pid])
                            adopted_span.setdefault("doc_id", src_did)
                            kept_spans[pid] = adopted_span
                if kept_spans != existing_spans:
                    evidence_doc["properties"] = kept_spans
                    conn.execute(
                        "UPDATE kg_nodes SET evidence_json = ? WHERE id = ?",
                        (self.db.json_dumps(evidence_doc), node_id),
                    )
            now = utc_now()
            # Recalculate quality_score and quality_flags on update
            all_classes: list[dict[str, Any]] = []
            for tpl in conn.execute("SELECT payload_json FROM knowledge_templates WHERE template_type = 'graph'").fetchall():
                p = self.db.json_loads(tpl["payload_json"], {}) or {}
                nc = p.get("node_classes") or p.get("nodeClasses") or []
                if isinstance(nc, list):
                    all_classes.extend(nc)
            expected_map = self._class_expected_props(all_classes)
            # 质量分只由身份/内容/证据决定，边数不参与（入图资格在 status）。
            dict_term = new_code if code is not None else row["dict_term_code"]
            # 人工改码/改类别时字典身份跟着换：否则节点会带着新码、旧字典归属，
            # 同步出去 dictCode 与编码不是同一本字典的码。码被清空则身份也清空。
            dict_code = row["dict_code"]
            if code is not None or label is not None:
                from app.services import dict_bindings

                binding = (
                    dict_bindings.binding_for(self.db, new_label)
                    if str(dict_term or "").strip()
                    else None
                )
                dict_code = (binding.dict_code if binding else "") or ""
            has_code = bool(
                str(dict_term or "").strip() or str(curr_props.get("code") or "").strip()
            )
            mention = evidence_doc.get("mention") if isinstance(evidence_doc, dict) else None
            has_evidence = bool(str((mention or {}).get("quote") or "").strip())
            quality_score, quality_flags, score_detail = self._graph_node_quality(
                new_label, curr_props, expected_map,
                has_code=has_code,
                has_evidence=has_evidence,
                codable=self._dict_codable_label(new_label),
                min_score=float(self._get_config("graph_min_node_quality", 0.6)),
                reject_score=float(self._get_config("graph_reject_node_quality", 0.3)),
            )
            # 手工编辑编码：code 列与字典编码列同步——列表/抽屉/业务同步
            # 都以 dict_term_code 为权威展示，只写 code 会让编号"改完又跳回"。
            # 人工编辑保存后标记 reviewed_by='human' 并清零冲突（防止后续增量重抽覆写人工裁定）；
            # 若显式传入 resolved_conflict_keys（单条多文档差异采纳），仅消除对应键的差异，其余未裁定差异保留。
            effective_reviewer = new_reviewed_by or "human"
            node_cols = {r["name"] for r in conn.execute("PRAGMA table_info(kg_nodes)").fetchall()}
            has_res_col = "conflict_resolutions_json" in node_cols
            existing_conflicts = (
                self.db.json_loads(row["conflicts_json"], {}) if "conflicts_json" in node_cols else {}
            ) or {}
            if not isinstance(existing_conflicts, dict):
                existing_conflicts = {}
            existing_resolutions = (
                self.db.json_loads(row["conflict_resolutions_json"], {}) if has_res_col else {}
            ) or {}
            if not isinstance(existing_resolutions, dict):
                existing_resolutions = {}

            remaining_conflicts: dict[str, Any] = {}
            resolved_keys_for_log: set[str] = set()
            if "conflicts_json" in node_cols:
                if resolved_conflict_keys is not None:
                    resolved_set = {str(k).strip() for k in resolved_conflict_keys if str(k).strip()}
                    for k, v in existing_conflicts.items():
                        if k in resolved_set:
                            resolved_keys_for_log.add(k)
                        elif isinstance(v, list) and len(v) >= 2:
                            remaining_conflicts[k] = v
                else:
                    resolved_keys_for_log = {
                        k for k, v in existing_conflicts.items()
                        if isinstance(v, list) and len(v) >= 2
                    }

            if has_res_col:
                for k in resolved_keys_for_log:
                    opts = existing_conflicts.get(k)
                    if not isinstance(opts, list) or len(opts) < 2:
                        continue
                    adopted_doc = str((adopted_property_sources or {}).get(k) or "").strip()
                    existing_resolutions[k] = {
                        "signature": conflict_signature(opts),
                        "decision": "human",
                        "resolved_by": "human",
                        "value": str(curr_props.get(k) or "").strip(),
                        "primary_doc_id": adopted_doc,
                        "adopted_doc_ids": [adopted_doc] if adopted_doc else [],
                        "recommended_doc_id": adopted_doc,
                        "reason": "人工审核确认采纳",
                        "candidates": opts,
                        "resolved_at": now,
                    }

            if remaining_conflicts and "multi_doc_conflict" not in quality_flags:
                quality_flags = [*quality_flags, "multi_doc_conflict"]
            if "conflicts_json" in node_cols and has_res_col:
                conn.execute(
                    "UPDATE kg_nodes SET name = ?, label = ?, code = ?, properties_json = ?, status = ?, "
                    "reviewed_by = ?, quality_score = ?, quality_flags = ?, score_detail_json = ?, "
                    "dict_term_code = ?, dict_code = ?, conflicts_json = ?, conflict_resolutions_json = ?, "
                    "updated_at = ? WHERE id = ?",
                    (new_name, new_label, new_code, self.db.json_dumps(curr_props), new_status,
                     effective_reviewer, quality_score, self.db.json_dumps(quality_flags),
                     self.db.json_dumps(score_detail), dict_term, dict_code,
                     self.db.json_dumps(remaining_conflicts), self.db.json_dumps(existing_resolutions),
                     now, node_id),
                )
            elif "conflicts_json" in node_cols:
                conn.execute(
                    "UPDATE kg_nodes SET name = ?, label = ?, code = ?, properties_json = ?, status = ?, "
                    "reviewed_by = ?, quality_score = ?, quality_flags = ?, score_detail_json = ?, "
                    "dict_term_code = ?, dict_code = ?, conflicts_json = ?, updated_at = ? WHERE id = ?",
                    (new_name, new_label, new_code, self.db.json_dumps(curr_props), new_status,
                     effective_reviewer, quality_score, self.db.json_dumps(quality_flags),
                     self.db.json_dumps(score_detail), dict_term, dict_code,
                     self.db.json_dumps(remaining_conflicts), now, node_id),
                )
            else:
                conn.execute(
                    "UPDATE kg_nodes SET name = ?, label = ?, code = ?, properties_json = ?, status = ?, "
                    "reviewed_by = ?, quality_score = ?, quality_flags = ?, score_detail_json = ?, "
                    "dict_term_code = ?, dict_code = ?, updated_at = ? WHERE id = ?",
                    (new_name, new_label, new_code, self.db.json_dumps(curr_props), new_status,
                     effective_reviewer, quality_score, self.db.json_dumps(quality_flags),
                     self.db.json_dumps(score_detail), dict_term, dict_code, now, node_id),
                )
            if adopted_fields and "ai_verdict" in node_cols:
                conn.execute(
                    "UPDATE kg_nodes SET ai_verdict = 'approve', ai_reason = ?, ai_reviewed_at = ? WHERE id = ?",
                    (f"采纳单节点 AI 核对的属性建议：{', '.join(adopted_fields)}"[:500], now, node_id),
                )
            if new_name != old_name:
                conn.execute(
                    "UPDATE kg_relationships SET start_node_name = ?, updated_at = ? WHERE start_node_id = ? OR start_node_name = ?",
                    (new_name, now, node_id, old_name),
                )
                conn.execute(
                    "UPDATE kg_relationships SET end_node_name = ?, updated_at = ? WHERE end_node_id = ? OR end_node_name = ?",
                    (new_name, now, node_id, old_name),
                )
            # 改标签可能改变主干归属（叶子↔主干）：按挂靠规则重算本文件状态。
            # 人工显式指定 status 时不覆盖。
            if status is None:
                self._refresh_graph_attachment(row["doc_id"], conn, keep_ids={node_id})
            updated_row = conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (node_id,)).fetchone()
            if updated_row is None:
                # 本次编辑让节点失去唯一挂接 → 已按"未挂接即删除"策略删掉。
                # 这里必须显式报错，不能返回空（否则调用方拿到 None 会崩在更远的地方）。
                raise KeyError(
                    "该节点在本次修改后不再挂接到任何已入图疾病，已按策略删除"
                )
            updated_row = dict(updated_row)
            updated_row["properties"] = self.db.json_loads(updated_row.pop("properties_json"), {})
            if "conflicts_json" in updated_row:
                conflicts_val = self.db.json_loads(updated_row.pop("conflicts_json"), {}) or {}
                updated_row["conflicts"] = conflicts_val if isinstance(conflicts_val, dict) else {}
            if "conflict_resolutions_json" in updated_row:
                res_val = self.db.json_loads(updated_row.pop("conflict_resolutions_json"), {}) or {}
                updated_row["conflict_resolutions"] = res_val if isinstance(res_val, dict) else {}
            return updated_row

    async def resolve_graph_conflicts(
        self,
        node_ids: list[str] | None = None,
        *,
        force: bool = False,
        allow_locked: bool = False,
    ) -> dict[str, Any]:
        """AI 仲裁并自动确认多文档节点属性差异（综合内容合理性、完整性与时效性）。"""
        from app.services.knowledge_center.graph_conflict_resolver import (
            resolve_node_conflicts_with_llm,
        )

        return await resolve_node_conflicts_with_llm(
            self.db,
            self.llm,
            self.prompt_service,
            node_ids=node_ids,
            force=force,
            allow_locked=allow_locked,
            llm_gate=getattr(self, "_llm_gate", None),
        )

    def _validate_relationship_properties(
        self, conn: Any, relation_type: str, start_id: str, end_id: str, properties: dict[str, Any],
    ) -> None:
        if not properties:
            return
        labels = {
            row["id"]: row["label"] for row in conn.execute(
                "SELECT id, label FROM kg_nodes WHERE id IN (?, ?)", (start_id, end_id),
            )
        }
        schemas = {}
        for row in conn.execute(
            "SELECT payload_json FROM kg_relation_templates WHERE relation_code = ? "
            "ORDER BY (template_id LIKE 'tpl_biz_%') DESC, template_id",
            (relation_type,),
        ):
            template = self.db.json_loads(row["payload_json"], {})
            schemas.setdefault(relation_template_key(template), relation_property_schema(template))
        fields = relation_fields_for_edge(
            schemas, relation_type, labels.get(start_id, ""), labels.get(end_id, ""),
        ) or {}
        for code, schema in fields.items():
            if code in properties and not valid_relation_property(properties[code], schema):
                raise ValueError(f"关系属性「{schema['description']}」的值无效")

    def update_kg_relationship(
        self,
        rel_id: str,
        relation_name: str | None = None,
        relation_type: str | None = None,
        properties: dict[str, Any] | None = None,
        status: str | None = None,
        clear_review_flags: bool = False,
        confirm_claim: int | None = None,
        review_token: str | None = None,
    ) -> dict[str, Any]:
        from app.services.clinical_support import review_token as current_token, scope_details
        from app.services.recommendation_evidence import RELATION_REVIEW_FLAGS, SCOPE_FLAGS, live_context_flags

        with self.db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM kg_relationships WHERE id = ?", (rel_id,)).fetchone()
            if not row:
                raise KeyError(f"KG relationship not found: {rel_id}")
            new_name = relation_name.strip() if relation_name is not None and relation_name.strip() else row["relation_name"]
            new_type = relation_type.strip() if relation_type is not None and relation_type.strip() else row["relation_type"]
            # 回归：status 无枚举校验会被任意字符串绕过审核闸门。
            if status is not None and status not in _KG_STATUSES:
                raise ValueError(f"status 必须是 {list(_KG_STATUSES)}")
            new_status = status if status is not None else row["status"]
            # 回归：pending→active 是人工放行动作，补记血缘 reviewed_by='human'
            # （已有血缘如 AI 采纳的 'ai' 不覆盖）。
            new_reviewed_by = row["reviewed_by"]
            if new_status == "active" and row["status"] == "pending" and not (new_reviewed_by or "").strip():
                new_reviewed_by = "human"
            curr_props = self.db.json_loads(row["properties_json"], {}) or {}
            if properties is not None:
                curr_props = dict(properties)
                self._validate_relationship_properties(
                    conn, new_type, row["start_node_id"], row["end_node_id"], curr_props,
                )
            curr_flags = self.db.json_loads(row["quality_flags"], []) or []
            if not isinstance(curr_flags, list):
                curr_flags = []
            resolved_flags: set[str] = set()
            selected_doc = row["doc_id"]
            selected_section = row["source_section"]
            raw_evidence = row["evidence_json"]
            snapshot = self.db.json_loads(raw_evidence, {}) or {}
            if confirm_claim is not None:
                if not review_token or review_token != current_token(row):
                    raise ValueError("关系已变化，请刷新并重新核对")
                if (properties is not None or new_type != row["relation_type"] or row["status"] == "rejected"
                        or not isinstance(snapshot, dict) or status != "active"):
                    raise ValueError("请先保存修改，再单独确认来源和陈述")
                claims = snapshot.get("unreviewed_claims") or snapshot.get("other_statements") or []
                if not 0 <= confirm_claim <= len(claims):
                    raise ValueError("陈述不存在")
                selected = snapshot
                if confirm_claim:
                    claim = claims[confirm_claim - 1]
                    selected = claim.get("span") or {"quote": claim.get("quote")}
                    selected_doc = selected.get("doc_id") or row["doc_id"]
                    selected_section = str(selected.get("section_title") or selected.get("scope_heading") or "")
                    if selected_doc != row["doc_id"] and not conn.execute(
                            "SELECT 1 FROM kg_rel_sources WHERE rel_id=? AND doc_id=? AND status IN ('active','pending')",
                            (rel_id, selected_doc)).fetchone():
                        raise ValueError("陈述来源已变化，请刷新并重新核对")
                    curr_props = dict(claim.get("properties") or {})
                    self._validate_relationship_properties(
                        conn, new_type, row["start_node_id"], row["end_node_id"], curr_props,
                    )
                if not str(selected.get("quote") or "").strip():
                    raise ValueError("缺少原文引句，不能确认")
                # One business relationship can carry only one condition/grade pair.
                # Preserve all other claims locally and never send them as attributes.
                previous = {key: value for key, value in snapshot.items()
                            if key not in ("sources", "review_history", "unreviewed_claims", "other_statements")}
                previous.setdefault("doc_id", row["doc_id"])
                history = list(snapshot.get("review_history") or [])
                history.append({"at": utc_now(), "selected": confirm_claim, "previous": previous,
                                "properties": self.db.json_loads(row["properties_json"], {}),
                                "alternatives": claims, "flags": curr_flags})
                snapshot = {**selected, "support_status": "SUPPORTED", "review_history": history,
                            "doc_id": selected_doc, "sources": snapshot.get("sources", [])}
                snapshot.pop("unreviewed_claims", None)
                remaining = list(claims)
                if confirm_claim:
                    remaining[confirm_claim - 1] = {
                        "quote": previous.get("quote"), "span": previous,
                        "properties": self.db.json_loads(row["properties_json"], {}),
                        "scope": previous.get("scope"), "flags": curr_flags,
                        "support_status": previous.get("support_status", "UNVERIFIED"),
                    }
                if remaining:
                    snapshot["other_statements"] = remaining
                snapshot["scope"] = scope_details(curr_props)
                raw_evidence = self.db.json_dumps(snapshot)
                resolved_flags.update(RELATION_REVIEW_FLAGS)
                new_reviewed_by = "human"
            elif isinstance(snapshot, dict) and (
                    new_type != row["relation_type"] or curr_props != self.db.json_loads(row["properties_json"], {})):
                if new_type != row["relation_type"]:
                    old_claims = snapshot.pop("other_statements", []) or snapshot.pop("unreviewed_claims", [])
                    if old_claims:
                        snapshot.setdefault("review_history", []).append({
                            "at": utc_now(), "relation_type": row["relation_type"], "alternatives": old_claims,
                        })
                if snapshot:
                    snapshot.pop("verification", None)
                    snapshot["scope"] = scope_details(curr_props)
                    raw_evidence = self.db.json_dumps(snapshot)
                if snapshot.get("support_status") == "SUPPORTED":
                    snapshot["support_status"] = "UNVERIFIED"
                    raw_evidence = self.db.json_dumps(snapshot)
            if new_status == "active":
                if new_type == "DISEASE_HAS_DIFFERENTIAL" and "diff_endpoint_no_code" in curr_flags:
                    target = conn.execute(
                        "SELECT dict_term_code FROM kg_nodes WHERE id=? AND status!='rejected'",
                        (row["end_node_id"],),
                    ).fetchone()
                    if not target or not str(target["dict_term_code"] or "").strip():
                        raise ValueError("请先核对并绑定鉴别疾病标准编码")
                    resolved_flags.add("diff_endpoint_no_code")
                risks = live_context_flags(conn, new_type, selected_doc, row["start_node_name"],
                                           row["end_node_name"], raw_evidence, curr_props)
                if risks:
                    raise ValueError(SCOPE_FLAGS.get(risks[0], "请核对疾病归属与原文证据，当前关系不能生效"))
            if clear_review_flags and new_status == "active":
                resolved_flags.update({
                    "basis_evidence_mismatch",
                    "basis_negation_context",
                    "basis_treatment_context",
                    "basis_direction_contradicts_quote",
                    "basis_evidence_unaligned",
                })
            # 手工保存只消除能从已提交字段确认补齐的缺项。
            if new_status == "active" and (properties is not None or clear_review_flags):
                if new_type == "DISEASE_HAS_EXAM_BASIS":
                    direction = curr_props.get("polarity")
                elif new_type == "DISEASE_HAS_LAB_BASIS":
                    direction = curr_props.get("direction")
                else:
                    direction = curr_props.get("direction") or curr_props.get("polarity")
                evidence = curr_props.get("evidence_text")
                if isinstance(direction, str) and direction.strip():
                    resolved_flags.add("basis_no_direction")
                if isinstance(evidence, str) and evidence.strip():
                    resolved_flags.update({"basis_no_evidence", "no_relation_evidence"})
            new_flags = [flag for flag in curr_flags if not isinstance(flag, str) or flag not in resolved_flags]
            now = utc_now()
            conn.execute(
                "UPDATE kg_relationships SET relation_name = ?, relation_type = ?, properties_json = ?, "
                "quality_flags = ?, status = ?, reviewed_by = ?, updated_at = ?, evidence_json = ?, doc_id = ?, source_section = ? WHERE id = ?",
                (new_name, new_type, self.db.json_dumps(curr_props), self.db.json_dumps(new_flags),
                 new_status, new_reviewed_by, now, raw_evidence, selected_doc, selected_section, rel_id),
            )
            # Preserve each other document's independent claim. Only the selected
            # source receives the explicit reviewer decision.
            if selected_doc and ensure_source_tables_exist(conn):
                conn.execute(
                    "UPDATE kg_rel_sources SET status=?,quality_flags=?,updated_at=? WHERE rel_id=? AND doc_id=?",
                    (new_status, self.db.json_dumps(new_flags), now, rel_id, selected_doc),
                )
            if new_status != row["status"] and row["doc_id"]:
                # 关系启停会改变连通性：重算该文件节点的入图资格
                self._refresh_graph_attachment(row["doc_id"], conn)
            updated_row = dict(conn.execute("SELECT * FROM kg_relationships WHERE id = ?", (rel_id,)).fetchone())
            updated_row["properties"] = self.db.json_loads(updated_row.pop("properties_json"), {})
            return updated_row

    def create_kg_relationship(self, payload: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        rel_id = f"rel_{uuid.uuid4().hex[:12]}"
        with self.db.connect() as conn:
            relation_type = payload.get("relation_type") or "RELATED_TO"
            properties = payload.get("properties") or {}
            self._validate_relationship_properties(
                conn, relation_type, payload["start_node_id"], payload["end_node_id"], properties,
            )
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, relation_type, relation_name, properties_json, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rel_id,
                    payload.get("doc_id"),
                    payload["start_node_id"],
                    payload["start_node_name"],
                    payload["end_node_id"],
                    payload["end_node_name"],
                    relation_type,
                    payload.get("relation_name") or payload.get("relation_type") or "关联",
                    self.db.json_dumps(properties),
                    payload.get("status") or "pending",
                    now,
                    now,
                ),
            )
            # 手工加关系是人工断言：active 边落地后按挂靠规则重算该文件的
            # 节点状态——原来孤立的叶子/主干可能因此获得入图资格。
            doc_id = payload.get("doc_id")
            if doc_id and (payload.get("status") or "pending") == "active":
                self._refresh_graph_attachment(doc_id, conn)
            row = dict(conn.execute("SELECT * FROM kg_relationships WHERE id = ?", (rel_id,)).fetchone())
            row["properties"] = self.db.json_loads(row.pop("properties_json"), {})
            return row
    # ── listing / search ──

    def get_disease_graph(self, node_id: str) -> dict[str, Any]:
        def disease_code(node: dict[str, Any]) -> str:
            props = self.db.json_loads(node["properties_json"], {})
            if not isinstance(props, dict):
                props = {}
            return next(
                (str(value).strip() for value in (
                    node["dict_term_code"], node["code"], props.get("code"),
                    props.get("dictTermCode"), props.get("icd10"),
                ) if value is not None and str(value).strip()),
                "",
            )

        with self.db.connect() as conn:
            node = conn.execute(
                "SELECT * FROM kg_nodes WHERE id = ? AND lower(label) = 'disease' AND status = 'active'",
                (node_id,),
            ).fetchone()
            if node is None:
                raise KeyError(node_id)
            code = disease_code(dict(node))
            disease_nodes = [{key: node[key] for key in ("id", "name", "doc_id")}]
            if code:
                candidates = conn.execute(
                    "SELECT id, name, doc_id, dict_term_code, code, properties_json FROM kg_nodes "
                    "WHERE lower(label) = 'disease' AND status = 'active' AND id <> ? ORDER BY doc_id, id",
                    (node_id,),
                )
                disease_nodes.extend(
                    {key: row[key] for key in ("id", "name", "doc_id")}
                    for row in candidates if disease_code(dict(row)) == code
                )
            rows = conn.execute(
                """
                WITH disease_ids AS (SELECT value AS id FROM json_each(?)),
                links AS (
                    SELECT r.*, r.end_node_id AS related_id, r.start_node_name AS disease_name,
                           'outbound' AS direction
                    FROM kg_relationships r JOIN disease_ids d ON d.id = r.start_node_id
                    WHERE r.status = 'active' AND kg_supported(r.evidence_json, r.relation_type, r.doc_id, r.start_node_name, r.end_node_name, r.properties_json)
                    UNION ALL
                    SELECT r.*, r.start_node_id AS related_id, r.end_node_name AS disease_name,
                           'inbound' AS direction
                    FROM kg_relationships r JOIN disease_ids d ON d.id = r.end_node_id
                    WHERE r.status = 'active' AND kg_supported(r.evidence_json, r.relation_type, r.doc_id, r.start_node_name, r.end_node_name, r.properties_json) AND r.start_node_id NOT IN (SELECT id FROM disease_ids)
                )
                SELECT links.id, links.doc_id, links.disease_name, links.direction,
                       links.relation_type, links.relation_name, links.evidence_json,
                       related.id AS node_id, related.name AS node_name, related.label AS node_label,
                       related.doc_id AS node_doc_id
                FROM links JOIN kg_nodes related ON related.id = links.related_id
                WHERE related.status = 'active'
                ORDER BY links.doc_id, related.label, related.name, links.id
                """,
                (self.db.json_dumps([item["id"] for item in disease_nodes]),),
            ).fetchall()

        related = []
        for row in rows:
            item = dict(row)
            evidence = self.db.json_loads(item.pop("evidence_json"), {}) or {}
            if isinstance(evidence, list):
                evidence = {"quote": str(evidence[0])} if evidence else {}
            item["evidence"] = evidence if isinstance(evidence, dict) else {}
            related.append(item)
        return {"disease_code": code, "disease_nodes": disease_nodes, "related": related}

    def list_generated(self, page: int = 1, page_size: int = 50, include_pending: bool = False) -> dict[str, Any]:
        offset = (max(1, page) - 1) * page_size
        status_clause = "status IN ('active', 'pending')" if include_pending else "status = 'active'"
        with self.db.connect() as conn:
            # 排序 = 审核优先级：可疑项优先（见 NODE_RISK_ORDER），同级按质量分升序。
            knowledge_items = [dict(row) for row in conn.execute(f"SELECT * FROM knowledge_items ORDER BY {self.ITEM_RISK_ORDER} LIMIT ? OFFSET ?", (page_size, offset)).fetchall()]
            sections = [dict(row) for row in conn.execute("SELECT * FROM knowledge_sections ORDER BY sort_no LIMIT ? OFFSET ?", (page_size * 3, offset)).fetchall()]
            active_nodes = [dict(row) for row in conn.execute(f"SELECT * FROM kg_nodes WHERE {status_clause} ORDER BY {self.NODE_RISK_ORDER} LIMIT ? OFFSET ?", (page_size, offset)).fetchall()]
            rel_clause = status_clause if include_pending else status_clause + " AND kg_supported(evidence_json, relation_type, doc_id, start_node_name, end_node_name, properties_json)"
            active_rels = [dict(row) for row in conn.execute(f"SELECT * FROM kg_relationships WHERE {rel_clause} ORDER BY {self.REL_RISK_ORDER} LIMIT ? OFFSET ?", (page_size, offset)).fetchall()]
            
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS business_sync_log (
                        local_id TEXT NOT NULL,
                        entity_type TEXT NOT NULL,
                        business_table TEXT NOT NULL,
                        business_id TEXT NOT NULL,
                        batch_id TEXT,
                        synced_at TEXT NOT NULL,
                        PRIMARY KEY (local_id, entity_type)
                    )
                    """
                )
                sync_rows = conn.execute("SELECT local_id, entity_type, synced_at FROM business_sync_log").fetchall()
                sync_log_map = {(r["local_id"], r["entity_type"]): r["synced_at"] for r in sync_rows}
            except Exception:
                sync_log_map = {}

        for item in knowledge_items:
            content = self.db.json_loads(item.pop("content_json"), {})
            if not isinstance(content, dict):
                content = {}
            content.setdefault("properties", {})
            content.setdefault("catalog", [])
            content.setdefault("content", {})
            item["content"] = content
            item["is_synced"] = (item["id"], "knowledge") in sync_log_map or (item["id"], "knowledge_item") in sync_log_map
            item["synced_at"] = sync_log_map.get((item["id"], "knowledge")) or sync_log_map.get((item["id"], "knowledge_item"))
        doc_title_map: dict[str, str] = {}
        node_sources_map: dict[str, list[dict[str, Any]]] = {}
        rel_sources_map: dict[str, list[str]] = {}
        try:
            with self.db.connect() as doc_conn:
                for row in doc_conn.execute("SELECT id, title, filename FROM documents").fetchall():
                    fname = str(row["filename"] or "")
                    doc_title_map[row["id"]] = str(row["title"] or "").strip() or fname.rsplit(".", 1)[0]
                if ensure_source_tables_exist(doc_conn):
                    nids = [n["id"] for n in active_nodes]
                    if nids:
                        ph = ",".join("?" * len(nids))
                        for sr in doc_conn.execute(
                            f"SELECT node_id, doc_id, name, dict_term_code, properties_json, evidence_json, "
                            f"quality_score, source_section, doc_year, updated_at "
                            f"FROM kg_node_sources WHERE node_id IN ({ph}) AND status IN ('active', 'pending') "
                            f"ORDER BY doc_year DESC, quality_score DESC, updated_at DESC",
                            tuple(nids),
                        ).fetchall():
                            did = str(sr["doc_id"] or "")
                            node_sources_map.setdefault(str(sr["node_id"]), []).append({
                                "doc_id": did,
                                "doc_title": doc_title_map.get(did) or did,
                                "doc_year": int(sr["doc_year"] or 0),
                                "name": str(sr["name"] or ""),
                                "dict_term_code": str(sr["dict_term_code"] or ""),
                                "properties": self.db.json_loads(sr["properties_json"], {}) or {},
                                "evidence": self.db.json_loads(sr["evidence_json"], {}) or {},
                                "quality_score": float(sr["quality_score"] or 0.0),
                                "source_section": str(sr["source_section"] or ""),
                                "updated_at": str(sr["updated_at"] or ""),
                            })
                    rids = [r["id"] for r in active_rels]
                    if rids:
                        ph = ",".join("?" * len(rids))
                        for sr in doc_conn.execute(
                            f"SELECT rel_id, doc_id FROM kg_rel_sources "
                            f"WHERE rel_id IN ({ph}) AND status IN ('active', 'pending') "
                            f"ORDER BY doc_year DESC, updated_at DESC",
                            tuple(rids),
                        ).fetchall():
                            rel_sources_map.setdefault(str(sr["rel_id"]), []).append(str(sr["doc_id"] or ""))
        except Exception:
            doc_title_map = {}

        for node in active_nodes:
            node["properties"] = self.db.json_loads(node.pop("properties_json"), {})
            # 分项明细：前端展示“身份/内容/证据”三段分，不再猜公式
            node["score_detail"] = self.db.json_loads(node.pop("score_detail_json", "{}"), {}) or {}
            src_ids = self.db.json_loads(node.pop("source_doc_ids_json", "[]"), []) or []
            if not isinstance(src_ids, list) or not src_ids:
                src_ids = [node["doc_id"]] if node.get("doc_id") else []
            src_details = node_sources_map.get(node["id"]) or []
            if src_details:
                detail_ids = list(dict.fromkeys(s["doc_id"] for s in src_details if s.get("doc_id")))
                if detail_ids:
                    src_ids = detail_ids
            node["source_doc_ids"] = src_ids
            node["source_count"] = max(1, len(src_ids)) if src_ids else int(node.get("source_count") or 1)
            node["sources"] = src_details
            conflicts = self.db.json_loads(node.pop("conflicts_json", "{}"), {}) or {}
            node["conflicts"] = conflicts if isinstance(conflicts, dict) else {}
            resolutions = self.db.json_loads(node.pop("conflict_resolutions_json", "{}"), {}) or {}
            node["conflict_resolutions"] = resolutions if isinstance(resolutions, dict) else {}
            node["is_synced"] = (node["id"], "kg_node") in sync_log_map
            node["synced_at"] = sync_log_map.get((node["id"], "kg_node"))

        for rel in active_rels:
            rel["properties"] = self.db.json_loads(rel.pop("properties_json"), {})
            r_src_ids = self.db.json_loads(rel.pop("source_doc_ids_json", "[]"), []) or []
            if not isinstance(r_src_ids, list) or not r_src_ids:
                r_src_ids = rel_sources_map.get(rel["id"]) or ([rel["doc_id"]] if rel.get("doc_id") else [])
            rel["source_doc_ids"] = r_src_ids
            rel["source_count"] = max(1, len(r_src_ids)) if r_src_ids else int(rel.get("source_count") or 1)
            rel["doc_title"] = doc_title_map.get(str(rel.get("doc_id") or "")) or ""
            rel["source_titles"] = [doc_title_map.get(did) or did for did in r_src_ids]
            rel["is_synced"] = (rel["id"], "kg_relationship") in sync_log_map
            rel["synced_at"] = sync_log_map.get((rel["id"], "kg_relationship"))

        synced_knowledge_count = sum(1 for item in knowledge_items if item.get("is_synced"))
        synced_nodes_count = sum(1 for node in active_nodes if node.get("is_synced"))
        synced_rels_count = sum(1 for rel in active_rels if rel.get("is_synced"))

        return {
            "knowledge_items": knowledge_items,
            "knowledge_sections": sections,
            "kg_nodes": active_nodes,
            "kg_relationships": active_rels,
            "merged_knowledge_items": self.list_merged(page=page, page_size=page_size),
            "sync_stats": {
                "synced_knowledge_count": synced_knowledge_count,
                "synced_nodes_count": synced_nodes_count,
                "synced_relationships_count": synced_rels_count,
            },
        }
    # ── graph template storage ──

    @_serialized_merge
    def merge_documents(
        self,
        doc_ids: list[str],
        knowledge_template_id: str,
        knowledge_type: str,
    ) -> dict[str, Any]:
        """Merge per-document knowledge items into one record per logical item.

        Multi-document accuracy comes from provenance + conflict detection,
        not from feeding every document into one giant prompt.  Property and
        document-meta fields keep the first non-empty value in document order
        and record conflicts; content sections are concatenated (duplicates
        removed) so evidence from every source is preserved.
        """
        if not doc_ids:
            raise ValueError("at least one document is required")
        if not knowledge_template_id:
            raise ValueError("knowledge_template_id is required for merging")
        template = self.get_template(knowledge_template_id)
        spec = self._pick_knowledge_spec(template["payload"], knowledge_type)
        item_key = str(spec.get("item_key") or "").strip()

        placeholders = ",".join("?" * len(doc_ids))
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT id, doc_id, title, content_json FROM knowledge_items "
                f"WHERE doc_id IN ({placeholders}) AND template_id = ?",
                (*doc_ids, knowledge_template_id),
            ).fetchall()

        items_by_doc: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            items_by_doc.setdefault(row["doc_id"], []).append(dict(row))

        merged: dict[str, dict[str, Any]] = {}

        def merge_value(base: dict[str, str], incoming: dict[str, Any], conflicts: dict[str, list[str]], prefix: str) -> None:
            for key, raw in (incoming or {}).items():
                value = str(raw).strip() if raw is not None else ""
                if not value:
                    continue
                existing = base.get(key)
                if not existing:
                    base[key] = value
                elif existing != value:
                    # Accumulate every distinct value so a third source with a
                    # different value does not drop earlier conflict records.
                    conflict_key = f"{prefix}.{key}" if prefix else str(key)
                    seen = set(conflicts.get(conflict_key, [existing]))
                    seen.add(value)
                    conflicts[conflict_key] = sorted(seen)

        def merge_content(base: dict[str, str], incoming: dict[str, Any]) -> None:
            for key, raw in (incoming or {}).items():
                value = str(raw).strip() if raw is not None else ""
                if not value:
                    continue
                existing = base.get(key)
                if not existing:
                    base[key] = value
                elif value not in existing:
                    base[key] = f"{existing}\n{value}"

        for doc_id in doc_ids:
            for item in items_by_doc.get(doc_id, []):
                content = self.db.json_loads(item.get("content_json"), {})
                if not isinstance(content, dict):
                    content = {}
                key = str(content.get("item_key") or "single").strip() or "single"
                group = merged.setdefault(
                    key,
                    {
                        "properties": {},
                        "content": {},
                        "document_meta": {},
                        "conflicts": {},
                        "source_doc_ids": [],
                        "sources": [],
                    },
                )
                if doc_id not in group["source_doc_ids"]:
                    group["source_doc_ids"].append(doc_id)
                group["sources"].append(
                    {"doc_id": doc_id, "title": item.get("title") or "", "knowledge_id": item.get("id")}
                )
                merge_value(group["properties"], content.get("properties"), group["conflicts"], "properties")
                merge_content(group["content"], content.get("content"))
                merge_value(group["document_meta"], content.get("document_meta"), group["conflicts"], "document_meta")

        merge_group = f"{knowledge_template_id}:{knowledge_type or '9999'}"
        now = utc_now()

        persisted = 0
        with self.db.connect() as conn:
            conn.execute("DELETE FROM knowledge_merged_items WHERE merge_group = ?", (merge_group,))
            for key, group in merged.items():
                title = next(
                    (source.get("title") for source in group["sources"] if source.get("title")),
                    key,
                )
                content_json: dict[str, Any] = {
                    "properties": group["properties"],
                    "content": group["content"],
                    "document_meta": group["document_meta"],
                }
                if item_key:
                    content_json["item_key"] = key
                conn.execute(
                    "INSERT INTO knowledge_merged_items"
                    "(id, merge_group, merge_key, title, content_json, source_doc_ids_json, source_count, conflict_fields_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                    (
                        f"merged_{uuid.uuid4().hex[:12]}",
                        merge_group,
                        key,
                        title,
                        self.db.json_dumps(content_json),
                        self.db.json_dumps(group["source_doc_ids"]),
                        len(group["source_doc_ids"]),
                        self.db.json_dumps(group["conflicts"]),
                        now,
                        now,
                    ),
                )
                persisted += 1

        return {
            "merge_group": merge_group,
            "merged_count": persisted,
            "source_doc_count": len(doc_ids),
            "conflict_count": sum(len(group["conflicts"]) for group in merged.values()),
        }

    def list_merged(
        self,
        merge_group: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> list[dict[str, Any]]:
        """List merged knowledge items, decoding JSON payloads."""
        offset = (max(1, page) - 1) * page_size
        sql = "SELECT * FROM knowledge_merged_items"
        args: list[Any] = []
        if merge_group:
            sql += " WHERE merge_group = ?"
            args.append(merge_group)
        sql += " ORDER BY updated_at DESC LIMIT ? OFFSET ?"
        args.extend([page_size, offset])
        with self.db.connect() as conn:
            rows = [dict(row) for row in conn.execute(sql, args).fetchall()]
        for item in rows:
            item["content"] = self.db.json_loads(item.pop("content_json"), {})
            item["source_doc_ids"] = self.db.json_loads(item.pop("source_doc_ids_json"), [])
            item["conflict_fields"] = self.db.json_loads(item.pop("conflict_fields_json"), {})
        return rows
