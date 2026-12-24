"""GraphSchemaMixin：图谱类目录/闭包扩展/质量分/入图挂靠结算。"""

import json
import logging
from typing import Any

from app.templating import build_v3_graph_templates

from app.db.database import utc_now

logger = logging.getLogger("zoe-cdss")


class GraphSchemaMixin:
    # ── L1 quality gate (review filtering) ──

    # Node-class property codes managed by the platform itself (identity /
    # lifecycle fields); the LLM never fills them, so they are excluded from
    # completeness scoring and from the extraction schema.
    GRAPH_NODE_SYSTEM_PROPS = {
        "id", "code", "name", "entityType", "status", "schema_version",
        "source", "valid_from", "valid_to", "display_name",
        # 字典链接系统属性：不属于模板属性，不进属性视图/期望列表
        "dictCode", "dictTermCode", "dictMatchExact", "standardTerm",
    }

    # 列表排序：可疑项排前面。信号全部来自已有字段，零额外 LLM 成本。
    # 未挂接标签 > 缺依据 > 缺标准码 > 其余；同级按质量分升序、时间倒序。
    NODE_RISK_ORDER = (
        "CASE "
        "WHEN COALESCE(quality_flags, '') LIKE '%unknown_type%' THEN 0 "
        "WHEN COALESCE(quality_flags, '') LIKE '%orphan_alias%' THEN 1 "
        "WHEN COALESCE(quality_flags, '') LIKE '%props_empty%' THEN 2 "
        "WHEN COALESCE(quality_flags, '') LIKE '%no_evidence%' THEN 3 "
        "WHEN COALESCE(quality_flags, '') LIKE '%no_code%' THEN 4 "
        "ELSE 5 END ASC, COALESCE(quality_score, 1.0) ASC, created_at DESC"
    )
    ITEM_RISK_ORDER = (
        "CASE "
        "WHEN COALESCE(quality_flags, '') LIKE '%low_fill%' THEN 0 "
        "WHEN COALESCE(quality_flags, '') LIKE '%doc_level_fallback%' THEN 1 "
        "WHEN COALESCE(quality_flags, '') LIKE '%select_out_of_dict%' THEN 2 "
        "ELSE 3 END ASC, COALESCE(quality_score, 1.0) ASC, created_at DESC"
    )
    REL_RISK_ORDER = "COALESCE(quality_score, 1.0) ASC, created_at DESC"

    def _graph_class_catalog(self) -> dict[str, dict[str, Any]]:
        """classCode -> 类定义（含 properties），取自全部图谱模板声明过的类。

        模板族是"一类一模板"，把每个模板声明的那一个类汇总起来就是完整的类目录
        （Disease/Symptom/ExamItem/…），属性定义与抽取时使用的完全同源。
        2026-11-04 起 v3 内置模板精简为仅检验/检查依据两个，DB 为空时兜底也只
        带出这两个类——完整类目录随模板表（tpl_biz_* 等）存在，不在代码里。
        """
        catalog: dict[str, dict[str, Any]] = {}

        def _add(node_class: Any) -> None:
            if not isinstance(node_class, dict):
                return
            code = str(
                node_class.get("classCode") or node_class.get("code") or node_class.get("label") or ""
            ).strip()
            if code and code not in catalog:
                catalog[code] = node_class

        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM knowledge_templates WHERE template_type = 'graph'"
            ).fetchall()
        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (json.JSONDecodeError, TypeError):
                continue
            for node_class in payload.get("node_classes") or payload.get("nodeClasses") or []:
                _add(node_class)
        if not catalog:
            for template in build_v3_graph_templates():
                for node_class in template.get("node_classes") or []:
                    _add(node_class)
        return catalog

    def _expand_graph_template_closure(self, payload: dict[str, Any]) -> dict[str, Any]:
        """把关系模板引用到、但未声明的节点类补进 node_classes（迭代闭包）。

        单类模板（如 `疾病 图谱模型` 只声明 Disease）的 32 条关系里有 31 条指向
        Symptom/Sign/ExamItem/… —— 这些不是抽取范围声明，只是关系类型约束。端点
        类不在 node_classes 里时：模型拿不到它们的属性定义、`_generate_relation_candidates`
        也找不到目标节点，于是关系恒为 0，疾病节点拿不到关系分（上限 0.30 < 0.55）。

        补类的同时把新增类的出边关系也并入关系集合（迭代到不动点）：
        Disease -> TREATMENT_PALN 补进方案类后，方案 -> 药品/治疗项目/手术
        （TREATMENT_PALN_HAS_*）必须一并可用，否则方案节点仍是孤立叶子，
        二层结构（疾病-方案-药品）抽不出来。

        用户侧不需要改选择：选「疾病」即自动带出它关系里的症状/体征/检查/检验/
        药物/并发症等类。元数据/规则类由 graph_closure_exclude_classes 排除。
        """
        if not bool(self._get_config("graph_closure_enabled", True)):
            return payload
        node_classes = list(payload.get("node_classes") or payload.get("nodeClasses") or [])
        relation_templates = list(
            payload.get("relation_templates") or payload.get("relationTemplates") or []
        )
        if not node_classes or not relation_templates:
            return payload

        def _code_of(node_class: dict[str, Any]) -> str:
            return str(
                node_class.get("classCode") or node_class.get("code") or node_class.get("label") or ""
            ).strip()

        def _rel_codes(relations: list[dict[str, Any]]) -> set[tuple[str, str, str]]:
            codes: set[tuple[str, str, str]] = set()
            for relation in relations or []:
                code = str(relation.get("relationCode") or relation.get("code") or "").strip()
                src = str(relation.get("sourceClassCode") or relation.get("source_class_code") or "").strip()
                tgt = str(relation.get("targetClassCode") or relation.get("target_class_code") or "").strip()
                if code and src and tgt:
                    codes.add((code, src, tgt))
            return codes

        excluded = {
            item.strip()
            for item in str(self._get_config("graph_closure_exclude_classes", "") or "").split(",")
            if item.strip()
        }
        catalog = self._graph_class_catalog()

        declared = {code for code in (_code_of(nc) for nc in node_classes) if code}
        existing_rels = _rel_codes(relation_templates)
        added: list[str] = []
        added_rels: list[dict[str, Any]] = []

        # 迭代闭包：新补的类可能还有出边（治疗方案 -> 药品），继续并入
        # 直到不再出现缺失类。每轮先补类，再并入新类的出边关系。
        while True:
            needed: set[str] = set()
            for relation in relation_templates + added_rels:
                for key in ("sourceClassCode", "source_class_code", "targetClassCode", "target_class_code"):
                    code = str(relation.get(key) or "").strip()
                    if code:
                        needed.add(code)
            missing = sorted(needed - declared - excluded)
            if not missing and not added_rels:
                break
            if not missing:
                break
            round_added = False
            for code in missing:
                node_class = catalog.get(code)
                if node_class is None:
                    logger.warning(
                        "graph closure: class %s 无定义可补（跳过其关系）", code
                    )
                    continue
                node_classes.append(node_class)
                declared.add(code)
                added.append(code)
                round_added = True
                # 并入该类的出边关系（类目录模板里声明的关系）
                for rel in self._graph_class_relations(code):
                    key = (
                        str(rel.get("relationCode") or rel.get("code") or "").strip(),
                        str(rel.get("sourceClassCode") or rel.get("source_class_code") or "").strip(),
                        str(rel.get("targetClassCode") or rel.get("target_class_code") or "").strip(),
                    )
                    if key in existing_rels:
                        continue
                    existing_rels.add(key)
                    added_rels.append(rel)
            if not round_added:
                break

        if not added and not added_rels:
            return payload

        logger.info(
            "graph closure: declared=%d added=%d classes=%s rels_added=%d excluded=%s",
            len(declared) - len(added), len(added), added, len(added_rels),
            sorted(excluded & needed),
        )
        merged = dict(payload)
        merged["node_classes"] = node_classes
        merged["relation_templates"] = relation_templates + added_rels
        return merged

    def _graph_class_relations(self, class_code: str) -> list[dict[str, Any]]:
        """classCode -> 该类模板声明的关系模板（出边），供闭包扩展并入。

        模板族一类一模板（tpl_biz_*），模板声明的唯一 node_class 的
        relation_templates 就是该类的全部出边定义。
        """
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM knowledge_templates WHERE template_type = 'graph'"
            ).fetchall()
        relations: list[dict[str, Any]] = []
        for row in rows:
            try:
                tpl = json.loads(row["payload_json"] or "{}")
            except (json.JSONDecodeError, TypeError):
                continue
            classes = tpl.get("node_classes") or tpl.get("nodeClasses") or []
            codes = {
                str(nc.get("classCode") or nc.get("code") or nc.get("label") or "").strip()
                for nc in classes
            }
            if class_code in codes:
                relations.extend(tpl.get("relation_templates") or tpl.get("relationTemplates") or [])
        return relations

    @staticmethod
    def _class_expected_props(
        node_classes: list[dict[str, Any]],
    ) -> dict[str, list[str]]:
        """label -> 必填属性 codes。

        只统计模板声明为必填（required 不是 False）的属性；历史模板没有
        required 字段，按必填处理。可选属性（年龄/性别限制、方案描述等）
        在真实指南里几乎不产出，计入分母只会让整类节点统一扣分。
        """
        expected: dict[str, list[str]] = {}
        for nc in node_classes or []:
            label = str(nc.get("classCode") or nc.get("code") or nc.get("label") or "")
            if not label:
                continue
            codes: list[str] = []
            for p in nc.get("properties") or []:
                code = str(p.get("code") or p.get("id") or "")
                if (
                    code
                    and code not in GraphSchemaMixin.GRAPH_NODE_SYSTEM_PROPS
                    and p.get("required") is not False
                ):
                    codes.append(code)
            expected[label] = codes
        return expected

    @staticmethod
    def _graph_root_classes(
        relation_templates: list[dict[str, Any]] | None,
    ) -> set[str]:
        """按模板数据推导"根类"：只当关系起点、从不被别的类指向的类。

        单类模板经 `_expand_graph_template_closure` 补全后，根类自然就是
        Disease / EXAM_PLAN / TREATMENT_PALN；以后新增三层模板
        （检验方案 → 检验项目 → 检验细项）时，检验方案会自动成为根，不用
        回来改代码。关系成环（A→B、B→A）时退化为"所有起点类"。
        """
        sources: set[str] = set()
        targets: set[str] = set()
        for rel in relation_templates or []:
            src = str(rel.get("sourceClassCode") or rel.get("source_class_code") or "").strip()
            tgt = str(rel.get("targetClassCode") or rel.get("target_class_code") or "").strip()
            if src:
                sources.add(src)
            # 自反关系（如 Disease -> Disease 鉴别诊断）不把自身消出根类集合
            if tgt and tgt != src:
                targets.add(tgt)
        return (sources - targets) or sources

    def _graph_root_classes_from_store(self, conn: Any) -> set[str]:
        """库里全部图谱模板的根类并集（人工改/删后重算状态时用）。

        逐模板推导再取并集：同一个类（如 EXAM_PLAN）在"检查方案"模板里是
        根、在"疾病"模板里是别的关系的终点，并集后两种模板都能正确结算。
        """
        roots: set[str] = set()
        for row in conn.execute(
            "SELECT payload_json FROM knowledge_templates WHERE template_type = 'graph'"
        ).fetchall():
            payload = self.db.json_loads(row["payload_json"], {}) or {}
            if not isinstance(payload, dict):
                continue
            roots |= self._graph_root_classes(
                payload.get("relation_templates") or payload.get("relationTemplates") or []
            )
        return roots

    # 历史模板没有 required 字段；下列属性属于“可选限制”，抽取几乎不产出
    #（实测 Check 41/41、LabCheck 25/25、Operation 4/4 全空），迁移时标
    # required=False，不再计入内容分母。
    GRAPH_OPTIONAL_PROP_CODES = {
        "sexLimit", "ageLimitH", "ageLimitL", "examPlanCode", "examPlanDesc",
    }

    def _dict_codable_label(self, label: str) -> bool:
        """该节点类别有没有字典绑定（决定缺码算缺陷还是常态）。

        ``dict_bindings`` 表是唯一权威口径：表里的类（疾病/症状/药品/检验/
        检查/治疗/手术…）应该有标准码；依据、别名、检查方案、治疗方案、
        影像表现这些类没有对应字典，缺码是设计如此。
        """
        code = str(label or "").strip()
        try:
            from app.services import dict_bindings

            return dict_bindings.binding_for(self.db, code) is not None
        except Exception:  # 表不可用时退回内置默认，不误标
            from app.services.dict_bindings import BUILTIN_CATEGORIES

            return code in BUILTIN_CATEGORIES

    def _graph_node_quality(
        self,
        label: str,
        props: dict[str, Any],
        expected_map: dict[str, list[str]],
        *,
        has_code: bool = False,
        has_evidence: bool = False,
        codable: bool = True,
        min_score: float = 0.6,
        reject_score: float = 0.3,
    ) -> tuple[float, list[str], dict[str, Any]]:
        """节点质量 = 抽取可信度，不含拓扑/边数。

        - 身份 25：名称 15 + 标准编码 10
        - 内容 15：模板必填属性填充率；类没有必填属性时 N/A
        - 证据 25：原文出处

        边数是入库后才产生的结果，不能回头给节点打分；“有没有挂上”
        由入图资格单独判断。总分只用于打标和排序。

        ``codable=False`` 用于本来就没有字典身份的类（依据 / 别名 /
        检查方案 / 治疗方案 / 影像表现）：这类节点缺码不是缺陷，
        标记 ``non_codable`` 而不是 ``no_code``，避免审核队列和覆盖率
        统计被永久污染。
        """
        flags: list[str] = []
        identity = 0.25 if has_code else 0.15
        if not has_code:
            flags.append("no_code" if codable else "non_codable")

        evidence = 0.25 if has_evidence else 0.0
        if not has_evidence:
            flags.append("no_evidence")

        expected = expected_map.get(label)
        content_ratio: float | None
        filled = 0
        if expected is None:
            # 类不在本次抽取模板内；状态层会直接拒绝，这里只保证分数可算。
            content_ratio = None
            flags.append("unknown_type")
        elif not expected:
            # 名称型类：模板只声明了 name/code，内容维度不适用。
            content_ratio = None
            flags.append("name_only_class")
        else:
            filled = sum(
                1 for code in expected if str((props or {}).get(code) or "").strip()
            )
            content_ratio = filled / len(expected)
            if filled == 0:
                flags.append("props_empty")
            elif content_ratio < 0.3:
                flags.append("low_fill")

        if content_ratio is None:
            score = (identity + evidence) / 0.50
            detail: dict[str, Any] = {
                "identity": round(identity, 3),
                "content": None,
                "evidence": round(evidence, 3),
                "content_expected": 0,
                "content_filled": 0,
            }
        else:
            score = (identity + content_ratio * 0.15 + evidence) / 0.65
            detail = {
                "identity": round(identity, 3),
                "content": round(content_ratio, 3),
                "evidence": round(evidence, 3),
                "content_expected": len(expected),
                "content_filled": filled,
            }

        score = round(min(1.0, score), 3)
        if score < reject_score:
            flags.append("weak_quality")
        elif score < min_score:
            flags.append("low_quality")

        detail["score"] = score
        detail["version"] = 2
        return score, flags, detail

    # ── 入图资格（status）──────────────────────────────────────────────
    # 状态只回答“能不能进知识图谱”，与质量分解耦：分数说“抽得可不可信”，
    # 状态说“挂没挂上”。根类由模板关系推导（`_graph_root_classes`），必须有
    # ≥1 条 active 出边；叶子经 active 关系连到根（允许跨叶子中转）即入图。
    # 孤立节点留在 pending（前端叫“未挂接”），等人工补一条关系。

    def _graph_attached_ids(
        self, conn, doc_id: str, roots: set[str] | None = None
    ) -> set[str]:
        """纯计算：该文档内已挂靠根类的节点 id 集合（不写库）。

        兼容全局唯一主表：通过 kg_node_sources / kg_rel_sources 识别属于
        doc_id 的节点与边，老库无 sources 表时退回按 doc_id 列查询。
        """
        has_sources = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'kg_node_sources'"
            ).fetchone()
        )
        if has_sources:
            node_rows = conn.execute(
                "SELECT DISTINCT n.id, n.label, n.name FROM kg_nodes n "
                "WHERE n.status IN ('active', 'pending') AND COALESCE(n.merged_into, '') = '' "
                "AND (n.doc_id = ? OR EXISTS ("
                "  SELECT 1 FROM kg_node_sources s "
                "  WHERE s.node_id = n.id AND s.doc_id = ? AND s.status IN ('active', 'pending')"
                "))",
                (doc_id, doc_id),
            ).fetchall()
        else:
            node_rows = conn.execute(
                "SELECT id, label, name FROM kg_nodes WHERE doc_id = ? "
                "AND status IN ('active', 'pending')",
                (doc_id,),
            ).fetchall()
        if not node_rows:
            return set()
        ids = {row["id"] for row in node_rows}
        name_to_id: dict[str, str] = {}
        for row in node_rows:
            name_to_id.setdefault(str(row["name"] or ""), row["id"])
        edges: list[tuple[str, str]] = []
        if has_sources:
            rel_rows = conn.execute(
                "SELECT DISTINCT r.start_node_id, r.start_node_name, r.end_node_id, r.end_node_name "
                "FROM kg_relationships r WHERE r.status = 'active' "
                "AND (r.doc_id = ? OR EXISTS ("
                "  SELECT 1 FROM kg_rel_sources s "
                "  WHERE s.rel_id = r.id AND s.doc_id = ? AND s.status = 'active'"
                "))",
                (doc_id, doc_id),
            ).fetchall()
        else:
            rel_rows = conn.execute(
                "SELECT start_node_id, start_node_name, end_node_id, end_node_name "
                "FROM kg_relationships WHERE doc_id = ? AND status = 'active'",
                (doc_id,),
            ).fetchall()
        for rel in rel_rows:
            start = rel["start_node_id"] or name_to_id.get(str(rel["start_node_name"] or ""))
            end = rel["end_node_id"] or name_to_id.get(str(rel["end_node_name"] or ""))
            if start in ids and end in ids:
                edges.append((start, end))

        adjacency: dict[str, set[str]] = {}
        out_degree: dict[str, int] = {}
        for start, end in edges:
            adjacency.setdefault(start, set()).add(end)
            adjacency.setdefault(end, set()).add(start)
            out_degree[start] = out_degree.get(start, 0) + 1

        root_classes = (
            roots if roots is not None else self._graph_root_classes_from_store(conn)
        )
        backbone = {
            row["id"] for row in node_rows
            if str(row["label"] or "").strip() in root_classes
        }
        seeds = {nid for nid in backbone if out_degree.get(nid, 0) > 0}
        if not backbone:
            # 整篇没有根类节点（例如只抽检验依据的模板）：退化为“有边即有
            # 挂靠”，否则这类文档永远停在未挂接，知识进不了同步队列。
            seeds = set(out_degree)
        attached = set(seeds)
        queue = list(seeds)
        head = 0
        while head < len(queue):
            cur = queue[head]
            head += 1
            for nxt in adjacency.get(cur, ()):
                if nxt not in attached:
                    attached.add(nxt)
                    queue.append(nxt)
        return attached

    def _collect_detached_candidates(self, conn: Any, doc_id: str, node_ids: list[str]) -> int:
        """失去挂靠的节点被连带清除前，把名称留给字典补充：字典里没有的词落成候选。"""
        try:
            from app.services.dict_candidates import collect_document

            ph = ",".join("?" * len(node_ids))
            nodes = []
            for row in conn.execute(
                f"SELECT id, label, name, dict_term_code, evidence_json, source_section "
                f"FROM kg_nodes WHERE id IN ({ph})",
                node_ids,
            ):
                evidence = self.db.json_loads(row["evidence_json"], {}) or {}
                quote = str((evidence.get("mention") or {}).get("quote") or "") if isinstance(evidence, dict) else ""
                nodes.append({"id": row["id"], "label": row["label"], "name": row["name"],
                              "dict_term_code": row["dict_term_code"] or "", "evidence": quote,
                              "section": row["source_section"] or ""})
            return collect_document(self.db, doc_id, nodes=nodes, conn=conn, include_persisted=False)
        except Exception:
            logger.exception("detached candidate collection skipped for doc=%s", doc_id)
            return 0

    def release_basis_gate(self, conn: Any, node_ids: set[str]) -> dict[str, int]:
        """节点补上字典码后，放行原先只因为缺码被卡住的依据节点和依据边。

        - 节点：去掉 basis_no_dict_code；挂得上主病种的转 active；
        - 依据边：终点已补码的边去掉 basis_endpoint_no_code；没有其他告警且起点已入图的转 active。
        """
        if not node_ids:
            return {"nodes": 0, "relationships": 0}
        now = utc_now()
        ph = ",".join("?" * len(node_ids))
        params = sorted(node_ids)
        doc_by_node: dict[str, str] = {}
        for row in conn.execute(
            f"SELECT id, doc_id, quality_flags FROM kg_nodes "
            f"WHERE id IN ({ph}) AND status IN ('active', 'pending')", params,
        ).fetchall():
            flags = self.db.json_loads(row["quality_flags"], [])
            if not isinstance(flags, list) or "basis_no_dict_code" not in flags:
                continue
            conn.execute(
                "UPDATE kg_nodes SET quality_flags = ?, updated_at = ? WHERE id = ?",
                (self.db.json_dumps([flag for flag in flags if flag != "basis_no_dict_code"]), now, row["id"]),
            )
            doc_by_node[str(row["id"])] = str(row["doc_id"] or "")
        relationships = 0
        for rel in conn.execute(
            f"SELECT r.id, r.quality_flags, s.status AS start_status FROM kg_relationships r "
            f"LEFT JOIN kg_nodes s ON s.id = r.start_node_id "
            f"WHERE r.end_node_id IN ({ph}) AND r.status = 'pending' "
            f"AND r.relation_type IN ('DISEASE_HAS_LAB_BASIS', 'DISEASE_HAS_EXAM_BASIS')", params,
        ).fetchall():
            flags = self.db.json_loads(rel["quality_flags"], [])
            if not isinstance(flags, list) or "basis_endpoint_no_code" not in flags:
                continue
            flags = [flag for flag in flags if flag != "basis_endpoint_no_code"]
            if not flags and str(rel["start_status"] or "") == "active":
                conn.execute(
                    "UPDATE kg_relationships SET status = 'active', quality_flags = ?, "
                    "reviewed_by = 'human', updated_at = ? WHERE id = ?",
                    (self.db.json_dumps(flags), now, rel["id"]),
                )
            else:
                conn.execute(
                    "UPDATE kg_relationships SET quality_flags = ?, updated_at = ? WHERE id = ?",
                    (self.db.json_dumps(flags), now, rel["id"]),
                )
            relationships += 1
        nodes = 0
        attached_cache: dict[str, set[str]] = {}
        for node_id, doc_id in doc_by_node.items():
            status = conn.execute("SELECT status FROM kg_nodes WHERE id = ?", (node_id,)).fetchone()
            if not status or status[0] != "pending":
                continue
            attached = attached_cache.setdefault(
                doc_id, self._graph_attached_ids(conn, doc_id) if doc_id else set(),
            )
            if node_id in attached:
                conn.execute(
                    "UPDATE kg_nodes SET status = 'active', reviewed_by = 'human', updated_at = ? WHERE id = ?",
                    (now, node_id),
                )
                nodes += 1
        return {"nodes": nodes, "relationships": relationships}

    def _refresh_graph_attachment(self, doc_id: str, conn=None, keep_ids: set[str] | None = None) -> int:
        """按挂靠规则重算节点 status，返回状态变化数。

        **2026-11 决策：未挂接即删除。** 人工删掉一条关系后，失去唯一挂靠的节点
        不再退回 pending 等待（没有人会去补），而是连带删除 —— 否则"挂不上"的
        数据会永远留在库里，任何 CDSS 查询都到不了它。
        """
        if conn is None:
            with self.db.connect() as own:
                return self._refresh_graph_attachment(doc_id, own, keep_ids)
        attached = self._graph_attached_ids(conn, doc_id)
        rows = conn.execute(
            "SELECT id, status, quality_flags FROM kg_nodes WHERE doc_id = ? AND status IN ('active', 'pending')",
            (doc_id,),
        ).fetchall()
        changed = 0
        now = utc_now()
        demoted: list[str] = []
        for row in rows:
            if row["id"] in attached:
                if row["status"] != "active":
                    # 重新挂上后去掉「未挂接」标记；其余告警保留，留给对应的问题处理入口
                    flags = self.db.json_loads(row["quality_flags"], [])
                    cleaned = [flag for flag in flags if flag != "unattached"] if isinstance(flags, list) else None
                    conn.execute(
                        "UPDATE kg_nodes SET status = 'active', quality_flags = ?, updated_at = ? WHERE id = ?",
                        (self.db.json_dumps(cleaned) if cleaned is not None else row["quality_flags"], now, row["id"]),
                    )
                    changed += 1
            elif row["status"] == "active" and row["id"] not in (keep_ids or set()):
                demoted.append(row["id"])
        if demoted:
            # 全局唯一主表保护：若某节点在其它文档仍有 active 边，或仍有待核对的 pending 边挂接，
            # 不能因编辑/删除其它关系而连带误删节点及其待核对关系。
            globally_connected: set[str] = set()
            placeholders = ",".join("?" * len(demoted))
            for rel in conn.execute(
                f"SELECT start_node_id, end_node_id FROM kg_relationships "
                f"WHERE status IN ('active', 'pending') AND (start_node_id IN ({placeholders}) OR end_node_id IN ({placeholders}))",
                (*demoted, *demoted),
            ).fetchall():
                globally_connected.add(str(rel["start_node_id"]))
                globally_connected.add(str(rel["end_node_id"]))
            demoted = [nid for nid in demoted if nid not in globally_connected]
        if demoted:
            self._collect_detached_candidates(conn, doc_id, demoted)
            placeholders = ",".join("?" * len(demoted))
            conn.execute(
                f"DELETE FROM kg_relationships WHERE "
                f"start_node_id IN ({placeholders}) OR end_node_id IN ({placeholders})",
                (*demoted, *demoted),
            )
            has_sources = bool(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'kg_node_sources'"
                ).fetchone()
            )
            if has_sources:
                conn.execute(
                    f"DELETE FROM kg_node_sources WHERE node_id IN ({placeholders})",
                    tuple(demoted),
                )
            conn.execute(
                f"DELETE FROM kg_nodes WHERE id IN ({placeholders})", tuple(demoted)
            )
            changed += len(demoted)
            logger.info(
                "attachment refresh: deleted %d detached node(s) for doc=%s",
                len(demoted), doc_id,
            )
        return changed
