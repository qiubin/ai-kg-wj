"""专病发布批次服务：审核通过 → 发布预检 → Oracle 写入 → CDSS 消费验证 → 安全撤回。

复用现有 BusinessSyncService（sync_graph / sync_standards / sync_rules /
invalidate_local_entities），在其上增加批次维度追踪：
1. 发布预检：引用链完整性 + 必匹配类真实挂码率与载荷编码对齐 + 同步 dry-run；
2. 批次发布：按专病（支持多 ICD10 病种，如 I21.900 + I21.300x004）统一记录；
3. 失败项局部重试：只重跑 status='failed' 的实体；
4. 安全撤回：对多病种共享的概念节点（如 cTn / ST段抬高）执行引用计数保护，
   仍被其他未撤回批次或活跃边引用时跳过失效，绝不误伤其他已上线专病；
5. CDSS 消费验证：支持配置 CDSS 推荐/回读地址，用固定病例实测验证推进至 verified。
"""

from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.db.schema import ensure_once
from app.services.business_sync_service import BusinessSyncService
from app.services.clinical_support import support_status
from app.services.judgment import standard_requires_context
from app.services.rule_evidence import EVIDENCE_LABELS, execution_flags, standard_link_flags
from app.services.basis_standard_service import invalid_standard_ids
from app.services.dict_bindings import load_bindings
from app.services.graph_evidence_screen import REQUIRED_CODED_LABELS
from app.services.sys_config_service import SysConfigService

logger = logging.getLogger("zoe-cdss")

_DEFAULT_SAMPLE_PATH = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "knowledge-production"
    / "stemi-patient-sample.json"
)


class PublishService:
    def __init__(
        self,
        db: Database,
        settings: Settings,
        sync_service: BusinessSyncService | None = None,
    ):
        self.db = db
        self.settings = settings
        self.sys_config = SysConfigService(db)
        self.sync_service = sync_service or BusinessSyncService(db, settings)
        ensure_once(db.path, "publish-batches", self._ensure_tables)

    def _ensure_tables(self) -> None:
        with self.db.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS publish_batches (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    disease_codes_json TEXT NOT NULL DEFAULT '[]',
                    doc_id TEXT,
                    pack_id TEXT,
                    status TEXT NOT NULL,
                    stage_status_json TEXT NOT NULL DEFAULT '{}',
                    precheck_json TEXT NOT NULL DEFAULT '{}',
                    sync_result_json TEXT NOT NULL DEFAULT '{}',
                    verify_result_json TEXT NOT NULL DEFAULT '{}',
                    operator TEXT NOT NULL DEFAULT 'CDSS_KNOWLEDGE',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_publish_batches_status
                    ON publish_batches(status, created_at);

                CREATE TABLE IF NOT EXISTS publish_batch_items (
                    batch_id TEXT NOT NULL REFERENCES publish_batches(id) ON DELETE CASCADE,
                    entity_type TEXT NOT NULL,
                    local_id TEXT NOT NULL,
                    disease_code TEXT NOT NULL DEFAULT '',
                    label_or_kind TEXT NOT NULL DEFAULT '',
                    name TEXT NOT NULL DEFAULT '',
                    std_code TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    business_id TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (batch_id, entity_type, local_id)
                );
                CREATE INDEX IF NOT EXISTS idx_publish_batch_items_local
                    ON publish_batch_items(entity_type, local_id, status);
                """
            )

    @staticmethod
    def _clean_codes(disease_codes: list[str]) -> list[str]:
        return list(dict.fromkeys(str(c or "").strip() for c in (disease_codes or []) if str(c or "").strip()))

    def _matchable_labels(self) -> set[str]:
        """参与患者数据匹配的必匹配节点类集合：强契约类 ∪ 已启用的字典绑定类。"""
        labels = set(REQUIRED_CODED_LABELS)
        try:
            for class_code, binding in load_bindings(self.db).items():
                if binding.enabled and binding.dict_code:
                    labels.add(str(class_code))
        except Exception as exc:  # 字典绑定不可用时退回核心三类
            logger.warning("load matchable labels fallback: %s", exc)
        return labels

    def _collect_scope(
        self,
        disease_codes: list[str],
        doc_id: str | None = None,
    ) -> dict[str, Any]:
        """按专病 ICD10 编码收集拟发布的图谱节点、关系、单项标准和组合规则。"""
        codes = self._clean_codes(disease_codes)
        if not codes:
            raise ValueError("请至少提供一个病种编码（disease_codes）")

        with self.db.connect() as conn:
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            ph = ",".join("?" * len(codes))
            doc_clause = " AND doc_id = ?" if doc_id else ""
            doc_param = [doc_id] if doc_id else []
            has_node_sources = "kg_node_sources" in tables
            has_rel_sources = "kg_rel_sources" in tables
            node_doc_clause = (
                " AND (doc_id = ? OR EXISTS (SELECT 1 FROM kg_node_sources s WHERE s.node_id = kg_nodes.id AND s.doc_id = ?))"
                if (doc_id and has_node_sources)
                else (" AND doc_id = ?" if doc_id else "")
            )
            node_doc_param = ([doc_id, doc_id] if (doc_id and has_node_sources) else ([doc_id] if doc_id else []))
            rel_doc_clause = (
                " AND (doc_id = ? OR EXISTS (SELECT 1 FROM kg_rel_sources s WHERE s.rel_id = kg_relationships.id AND s.doc_id = ?))"
                if (doc_id and has_rel_sources)
                else (" AND doc_id = ?" if doc_id else "")
            )
            rel_doc_param = ([doc_id, doc_id] if (doc_id and has_rel_sources) else ([doc_id] if doc_id else []))

            # 1) 目标疾病节点
            disease_nodes: list[dict[str, Any]] = []
            if "kg_nodes" in tables:
                disease_nodes = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM kg_nodes WHERE label = 'Disease' "
                        f"AND status != 'rejected' AND (dict_term_code IN ({ph}) OR code IN ({ph}))"
                        f"{node_doc_clause}",
                        [*codes, *codes, *node_doc_param],
                    ).fetchall()
                ]
            disease_node_ids = [str(n["id"]) for n in disease_nodes]
            active_disease_ids = [str(n["id"]) for n in disease_nodes if str(n.get("status") or "") == "active"]

            # 2) 从目标疾病出发的出边及终点节点
            rels: list[dict[str, Any]] = []
            end_nodes: list[dict[str, Any]] = []
            if disease_node_ids and "kg_relationships" in tables:
                dph = ",".join("?" * len(disease_node_ids))
                rels = [
                    dict(r)
                    for r in conn.execute(
                        f"SELECT *, kg_supported(evidence_json, relation_type, doc_id, start_node_name, end_node_name, properties_json) AS supported FROM kg_relationships WHERE start_node_id IN ({dph}) "
                        f"AND status != 'rejected'{rel_doc_clause}",
                        [*disease_node_ids, *rel_doc_param],
                    ).fetchall()
                ]
                end_ids = sorted({str(r["end_node_id"]) for r in rels if r.get("end_node_id")})
                if end_ids:
                    eph = ",".join("?" * len(end_ids))
                    end_nodes = [
                        dict(r)
                        for r in conn.execute(
                            f"SELECT * FROM kg_nodes WHERE id IN ({eph}) AND status != 'rejected'",
                            end_ids,
                        ).fetchall()
                    ]

            nodes_by_id = {str(n["id"]): n for n in [*disease_nodes, *end_nodes]}
            nodes = list(nodes_by_id.values())

            # 3) 关联的单项标准
            standards: list[dict[str, Any]] = []
            if "basis_standards" in tables:
                standards = [
                    dict(r)
                    for r in conn.execute(
                        f"SELECT * FROM basis_standards WHERE disease_code IN ({ph}) "
                        f"AND status != 'rejected'{doc_clause}",
                        [*codes, *doc_param],
                    ).fetchall()
                ]

            # 4) 关联的组合规则
            rules: list[dict[str, Any]] = []
            if "generated_rules" in tables:
                rules = [
                    dict(r)
                    for r in conn.execute(
                        f"SELECT * FROM generated_rules WHERE disease_code IN ({ph}) "
                        f"AND status != 'rejected'{doc_clause}",
                        [*codes, *doc_param],
                    ).fetchall()
                ]

            # 补充读取规则/标准所引用的全库依据边状态（用于精确识别断链）
            ref_edge_ids: set[str] = set()
            for s in standards:
                if s.get("edge_id"):
                    ref_edge_ids.add(str(s["edge_id"]))
            for r in rules:
                for eid in self.db.json_loads(r.get("source_edge_ids"), []) or []:
                    if str(eid or "").strip():
                        ref_edge_ids.add(str(eid).strip())

            ref_edges: dict[str, dict[str, Any]] = {}
            if ref_edge_ids and "kg_relationships" in tables:
                rlist = sorted(ref_edge_ids)
                rph = ",".join("?" * len(rlist))
                for row in conn.execute(
                    "SELECT r.id, r.doc_id, r.status, r.relation_type, r.start_node_id, r.end_node_id, "
                    "       r.evidence_json, kg_supported(r.evidence_json, r.relation_type, r.doc_id, r.start_node_name, r.end_node_name, r.properties_json) AS supported, "
                    "       s.dict_term_code AS start_dict_code, s.code AS start_code, s.name AS start_name, "
                    "       e.dict_term_code AS end_dict_code, e.code AS end_code, e.name AS end_name, "
                    "       e.label AS end_label, e.status AS end_status "
                    "FROM kg_relationships r "
                    "LEFT JOIN kg_nodes s ON s.id = r.start_node_id "
                    "LEFT JOIN kg_nodes e ON e.id = r.end_node_id "
                    f"WHERE r.id IN ({rph})",
                    rlist,
                ).fetchall():
                    ref_edges[str(row["id"])] = dict(row)

            # 补充读取规则叶子所引用的标准（可能跨病种引用）
            ref_std_ids: set[str] = set()
            for rule in rules:
                cond = self.db.json_loads(rule.get("condition_json"), {}) or {}
                for lf in cond.get("leaves") or []:
                    if isinstance(lf, dict) and lf.get("standard_id"):
                        ref_std_ids.add(str(lf["standard_id"]))
            ref_standards: dict[str, dict[str, Any]] = {}
            if ref_std_ids and "basis_standards" in tables:
                slist = sorted(ref_std_ids)
                sph = ",".join("?" * len(slist))
                for row in conn.execute(
                    f"SELECT * FROM basis_standards WHERE id IN ({sph})", slist
                ).fetchall():
                    ref_standards[str(row["id"])] = dict(row)

        return {
            "disease_codes": codes,
            "doc_id": doc_id,
            "disease_nodes": disease_nodes,
            "active_disease_ids": active_disease_ids,
            "nodes": nodes,
            "relationships": rels,
            "standards": standards,
            "rules": rules,
            "ref_edges": ref_edges,
            "ref_standards": ref_standards,
        }

    # ── 1. 发布预检 ────────────────────────────────────────────────────

    def precheck(
        self,
        disease_codes: list[str],
        doc_id: str | None = None,
        include_dry_run: bool = True,
    ) -> dict[str, Any]:
        """三项发布预检：引用链完整性 + 必匹配类业务编码与载荷一致 + 同步 dry-run。"""
        scope = self._collect_scope(disease_codes, doc_id=doc_id)
        blockers: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []

        active_nodes = [n for n in scope["nodes"] if str(n.get("status") or "") == "active"]
        pending_nodes = [n for n in scope["nodes"] if str(n.get("status") or "") != "active"]
        active_rels = [r for r in scope["relationships"] if r["status"] == "active" and r["supported"]]
        blocked_rels = [r for r in scope["relationships"] if r["status"] == "active" and not r["supported"]]
        def blocked_state(edge):
            state = support_status(edge["evidence_json"], edge["relation_type"])
            return "INSUFFICIENT" if state in ("LEGACY", "SUPPORTED") else state

        if blocked_rels:
            warnings.append({
                "code": "unsupported_relationships_excluded",
                "message": f"{len(blocked_rels)} 条已入图关系未通过证据检查，已排除，请核对来源与适用范围",
                "detail": {"relationships": [
                    {"id": r["id"], "support_status": blocked_state(r)}
                    for r in blocked_rels
                ]},
            })
        pending_rels = [r for r in scope["relationships"] if str(r.get("status") or "") != "active"]
        active_stds = [s for s in scope["standards"] if str(s.get("status") or "") == "active"]
        pending_stds = [s for s in scope["standards"] if str(s.get("status") or "") != "active"]
        active_rules = [r for r in scope["rules"] if str(r.get("status") or "") == "active"]
        pending_rules = [r for r in scope["rules"] if str(r.get("status") or "") != "active"]

        with self.db.connect() as conn:
            invalid = invalid_standard_ids(conn, set(scope["ref_standards"]) | {s["id"] for s in active_stds})
        for std in active_stds:
            if std["id"] in invalid:
                blockers.append({"code": "standard_source_invalid", "entity_type": "basis_standard",
                                 "local_id": std["id"], "message": EVIDENCE_LABELS["rule_standard_invalid"]})
            if standard_requires_context(std):
                blockers.append({"code": "derived_measure_requires_context", "entity_type": "basis_standard",
                                 "local_id": std["id"], "message": EVIDENCE_LABELS["rule_derived_measure"]})
        for rule in active_rules:
            cond = self.db.json_loads(rule.get("condition_json"), {}) or {}
            for flag in execution_flags(rule, cond) + standard_link_flags(rule, cond, scope["ref_standards"], invalid):
                blockers.append({"code": flag, "entity_type": "generated_rule",
                                 "local_id": rule["id"], "message": EVIDENCE_LABELS[flag]})

        if not scope["active_disease_ids"]:
            blockers.append({
                "code": "no_active_disease",
                "entity_type": "kg_node",
                "message": f"未找到已审核通过（active）的目标病种节点：{', '.join(scope['disease_codes'])}",
            })

        if pending_nodes or pending_rels or pending_stds or pending_rules:
            warnings.append({
                "code": "pending_items_excluded",
                "message": (
                    f"范围内仍有未审核条目不参与本次发布："
                    f"节点 {len(pending_nodes)} / 关系 {len(pending_rels)} / "
                    f"标准 {len(pending_stds)} / 规则 {len(pending_rules)}"
                ),
                "detail": {
                    "pending_nodes": len(pending_nodes),
                    "pending_rels": len(pending_rels),
                    "pending_standards": len(pending_stds),
                    "pending_rules": len(pending_rules),
                },
            })

        ref_edges = scope["ref_edges"]
        ref_standards = scope["ref_standards"]

        def evidence_blocked(edge, owner, kind):
            if not edge or edge["status"] != "active" or edge["supported"]:
                return False
            state = blocked_state(edge)
            label = "标准" if kind == "standard" else "组合规则"
            blockers.append({
                "code": f"unsupported_{kind}_edge",
                "entity_type": "basis_standard" if kind == "standard" else "generated_rule",
                "local_id": owner["id"], "edge_id": edge["id"], "support_status": state,
                "message": f"{label} {owner['id']} 引用的已入图关系 {edge['id']} 未通过证据检查（{state}）",
            })
            return True

        # ── 校验 1：引用链完整性 ──
        for std in active_stds:
            eid = str(std.get("edge_id") or "")
            edge = ref_edges.get(eid)
            if evidence_blocked(edge, std, "standard"):
                continue
            if not edge or str(edge.get("status") or "") != "active":
                blockers.append({
                    "code": "dangling_standard_edge",
                    "entity_type": "basis_standard",
                    "local_id": std["id"],
                    "name": f"{std.get('disease_name')} · {std.get('item_name')}",
                    "message": f"已启用标准 {std['id']} 引用的依据边 {eid or '(空)'} 不存在或未通过审核",
                })
                continue
            edge_dcode = str(edge.get("start_dict_code") or edge.get("start_code") or "").strip()
            std_dcode = str(std.get("disease_code") or "").strip()
            if edge_dcode and std_dcode and edge_dcode != std_dcode:
                blockers.append({
                    "code": "standard_disease_mismatch",
                    "entity_type": "basis_standard",
                    "local_id": std["id"],
                    "name": f"{std.get('disease_name')} · {std.get('item_name')}",
                    "message": (
                        f"标准 disease_code={std_dcode} 与依据边起点病种码 {edge_dcode}"
                        f"（{edge.get('start_name')}）不一致"
                    ),
                })
            # 检验/检查标准的 item_code 必须与图谱依据节点权威 dict_term_code 一致
            end_code = str(edge.get("end_dict_code") or edge.get("end_code") or "").strip()
            std_item_code = str(std.get("item_code") or "").strip()
            if end_code and std_item_code != end_code:
                blockers.append({
                    "code": "standard_item_code_mismatch",
                    "entity_type": "basis_standard",
                    "local_id": std["id"],
                    "name": f"{std.get('disease_name')} · {std.get('item_name')}",
                    "message": (
                        f"标准 item_code='{std_item_code}' 与图谱终点权威标准码 '{end_code}' 不一致，"
                        "推入 CDSS 后患者数据无法匹配"
                    ),
                })

        for rule in active_rules:
            src_edges = [str(e) for e in (self.db.json_loads(rule.get("source_edge_ids"), []) or []) if str(e or "").strip()]
            for eid in src_edges:
                edge = ref_edges.get(eid)
                if evidence_blocked(edge, rule, "rule"):
                    continue
                if not edge or str(edge.get("status") or "") != "active":
                    blockers.append({
                        "code": "dangling_rule_edge",
                        "entity_type": "generated_rule",
                        "local_id": rule["id"],
                        "name": rule.get("disease_name") or rule["id"],
                        "message": f"已启用组合规则 {rule['id']} 引用的依据边 {eid} 不存在或未通过审核",
                    })
            cond = self.db.json_loads(rule.get("condition_json"), {}) or {}
            for lf in cond.get("leaves") or []:
                if not isinstance(lf, dict):
                    continue
                sid = str(lf.get("standard_id") or "").strip()
                if not sid:
                    continue
                ref_std = ref_standards.get(sid)
                if not ref_std or str(ref_std.get("status") or "") != "active":
                    blockers.append({
                        "code": "dangling_rule_standard",
                        "entity_type": "generated_rule",
                        "local_id": rule["id"],
                        "name": rule.get("disease_name") or rule["id"],
                        "message": f"已启用组合规则 {rule['id']} 的叶子引用了未生效或缺失的标准 {sid}",
                    })
                    continue
                leaf_code = str(lf.get("code") or lf.get("lab_code") or "").strip()
                std_code = str(ref_std.get("item_code") or "").strip()
                if leaf_code and std_code and leaf_code != std_code:
                    blockers.append({
                        "code": "rule_leaf_code_mismatch",
                        "entity_type": "generated_rule",
                        "local_id": rule["id"],
                        "name": rule.get("disease_name") or rule["id"],
                        "message": f"规则叶子编码 '{leaf_code}' 与关联标准编码 '{std_code}' 不一致",
                    })

        # ── 校验 2：必匹配类业务编码与同步载荷一致 ──
        matchable_labels = self._matchable_labels()
        matchable_total = 0
        matchable_coded = 0
        uncoded_matchable: list[dict[str, str]] = []
        for node in active_nodes:
            label = str(node.get("label") or "").strip()
            dict_code = str(node.get("dict_term_code") or "").strip()
            if label in matchable_labels:
                matchable_total += 1
                if dict_code:
                    matchable_coded += 1
                else:
                    uncoded_matchable.append({"id": str(node["id"]), "label": label, "name": str(node.get("name") or "")})
                    if label in REQUIRED_CODED_LABELS:
                        blockers.append({
                            "code": "missing_required_code",
                            "entity_type": "kg_node",
                            "local_id": node["id"],
                            "name": f"{label} · {node.get('name')}",
                            "message": f"强匹配类节点 {label}「{node.get('name')}」缺少标准编码 dict_term_code",
                        })
            if dict_code:
                # 实际序列化业务同步载荷，确认发出去的 code 与标准码一致
                payload = json.loads(self.sync_service._node_properties(node))
                if str(payload.get("code") or "").strip() != dict_code:
                    blockers.append({
                        "code": "payload_code_mismatch",
                        "entity_type": "kg_node",
                        "local_id": node["id"],
                        "name": f"{label} · {node.get('name')}",
                        "message": f"业务载荷 code='{payload.get('code')}' 与本地标准码 '{dict_code}' 不一致",
                    })

        matchable_rate = round(matchable_coded / matchable_total, 4) if matchable_total > 0 else None

        # ── 校验 3：同步 dry-run 预览 ──
        dry_run_preview: dict[str, Any] = {}
        if include_dry_run and scope["active_disease_ids"]:
            try:
                dry_run_preview["graph"] = self.sync_service.sync_graph(
                    node_ids=scope["active_disease_ids"],
                    doc_id=doc_id,
                    dry_run=True,
                )
            except Exception as exc:
                warnings.append({"code": "dry_run_graph_failed", "message": f"图谱 dry-run 失败: {exc}"})
            if active_stds:
                try:
                    dry_run_preview["standards"] = self.sync_service.sync_standards(
                        standard_ids=[str(s["id"]) for s in active_stds],
                        dry_run=True,
                    )
                except Exception as exc:
                    warnings.append({"code": "dry_run_standards_failed", "message": f"标准 dry-run 失败: {exc}"})
            if active_rules:
                try:
                    dry_run_preview["rules"] = self.sync_service.sync_rules(
                        rule_ids=[str(r["id"]) for r in active_rules],
                        dry_run=True,
                    )
                except Exception as exc:
                    warnings.append({"code": "dry_run_rules_failed", "message": f"规则 dry-run 失败: {exc}"})

        passed = len(blockers) == 0
        return {
            "passed": passed,
            "disease_codes": scope["disease_codes"],
            "doc_id": doc_id,
            "stages": {
                "review": "done" if not (pending_nodes or pending_rels or pending_stds or pending_rules) else "partial",
                "precheck": "done" if passed else "failed",
                "oracle_sync": "pending",
                "cdss_verify": "pending",
            },
            "counts": {
                "active_diseases": len(scope["active_disease_ids"]),
                "active_nodes": len(active_nodes),
                "active_relationships": len(active_rels),
                "active_standards": len(active_stds),
                "active_rules": len(active_rules),
                "pending_nodes": len(pending_nodes),
                "pending_relationships": len(pending_rels),
                "evidence_blocked_relationships": len(blocked_rels),
                "pending_standards": len(pending_stds),
                "pending_rules": len(pending_rules),
            },
            "matchable_coding": {
                "total": matchable_total,
                "coded": matchable_coded,
                "uncoded": max(0, matchable_total - matchable_coded),
                "coded_rate": matchable_rate,
                "uncoded_samples": uncoded_matchable[:10],
            },
            "blockers": blockers,
            "warnings": warnings,
            "dry_run": dry_run_preview,
            "scope_ids": {
                "disease_node_ids": scope["active_disease_ids"],
                "node_ids": [str(n["id"]) for n in active_nodes],
                "rel_ids": [str(r["id"]) for r in active_rels],
                "standard_ids": [str(s["id"]) for s in active_stds],
                "rule_ids": [str(r["id"]) for r in active_rules],
            },
        }

    # ── 2. 批次发布（dry_run / 正式写入 Oracle）───────────────────────

    def publish(
        self,
        disease_codes: list[str],
        *,
        name: str | None = None,
        doc_id: str | None = None,
        pack_id: str | None = None,
        operator: str = "CDSS_KNOWLEDGE",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """按专病创建发布批次并执行预检 → Oracle 写入。预检不过硬拒，绝不带病发布。"""
        pre = self.precheck(disease_codes, doc_id=doc_id, include_dry_run=True)
        if not pre["passed"]:
            summary = "; ".join(b["message"] for b in pre["blockers"][:3])
            raise ValueError(f"发布预检未通过（{len(pre['blockers'])} 项阻断）：{summary}")

        scope = self._collect_scope(disease_codes, doc_id=doc_id)
        batch_id = f"pub_{uuid.uuid4().hex[:12]}"
        now = utc_now()
        batch_name = str(name or "").strip() or f"专病发布 ({', '.join(pre['disease_codes'])})"

        active_nodes = [n for n in scope["nodes"] if str(n.get("status") or "") == "active"]
        active_rels = [r for r in scope["relationships"] if r["status"] == "active" and r["supported"]]
        active_stds = [s for s in scope["standards"] if str(s.get("status") or "") == "active"]
        active_rules = [r for r in scope["rules"] if str(r.get("status") or "") == "active"]

        node_disease_map: dict[str, str] = {}
        for dn in scope["disease_nodes"]:
            node_disease_map[str(dn["id"])] = str(dn.get("dict_term_code") or dn.get("code") or "")
        for rel in active_rels:
            dcode = node_disease_map.get(str(rel.get("start_node_id") or ""), "")
            if dcode and str(rel.get("end_node_id") or "") not in node_disease_map:
                node_disease_map[str(rel["end_node_id"])] = dcode

        pathways = []
        if "I42.200" in pre["disease_codes"] and not doc_id:
            from app.services.hcm_golden_rules import bind_and_persist_hcm_golden_rules
            pathways = bind_and_persist_hcm_golden_rules(self.db)
        initial_status = "prechecked" if dry_run else "publishing"
        stages = {
            "review": pre["stages"]["review"],
            "precheck": "done",
            "oracle_sync": "dry_run" if dry_run else "running",
            "cdss_verify": "pending",
        }
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO publish_batches(id, name, disease_codes_json, doc_id, pack_id, status, "
                "stage_status_json, precheck_json, sync_result_json, verify_result_json, operator, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}', '{}', ?, ?, ?)",
                (
                    batch_id,
                    batch_name,
                    self.db.json_dumps(pre["disease_codes"]),
                    doc_id,
                    pack_id,
                    initial_status,
                    self.db.json_dumps(stages),
                    self.db.json_dumps(pre),
                    operator,
                    now,
                    now,
                ),
            )
            item_rows: list[tuple[Any, ...]] = []
            for n in active_nodes:
                item_rows.append((
                    batch_id, "kg_node", str(n["id"]), node_disease_map.get(str(n["id"]), ""),
                    str(n.get("label") or ""), str(n.get("name") or ""),
                    str(n.get("dict_term_code") or n.get("code") or ""),
                    "pending", "", "", now,
                ))
            for r in active_rels:
                item_rows.append((
                    batch_id, "kg_relationship", str(r["id"]),
                    node_disease_map.get(str(r.get("start_node_id") or ""), ""),
                    str(r.get("relation_type") or ""),
                    f"{r.get('start_node_name')} -> {r.get('end_node_name')}",
                    "", "pending", "", "", now,
                ))
            for s in active_stds:
                item_rows.append((
                    batch_id, "basis_standard", str(s["id"]), str(s.get("disease_code") or ""),
                    str(s.get("item_kind") or ""), f"{s.get('disease_name')} · {s.get('item_name')}",
                    str(s.get("item_code") or ""), "pending", "", "", now,
                ))
            for r in active_rules:
                is_diff = str(r.get("rule_category") or "suspected").strip().lower() == "differential"
                tgt_name = str(r.get("target_disease_name") or "").strip()
                rule_label = (
                    f"{r.get('disease_name') or r['id']} → {tgt_name}"
                    if is_diff and tgt_name
                    else str(r.get("disease_name") or r["id"])
                )
                item_rows.append((
                    batch_id, "generated_rule", str(r["id"]), str(r.get("disease_code") or ""),
                    "differential" if is_diff else str(r.get("rule_type") or "combination"),
                    rule_label,
                    str(r.get("content_hash") or ""), "pending", "", "", now,
                ))
            if pathways:
                from app.services.hcm_golden_rules import pathway_releases
                approved = pathway_releases(conn, published=False)
                rel_ids = {r["id"] for r in active_rels}
                for rule in pathways:
                    if rule["id"] not in approved:
                        continue
                    if not rule["bound_edges"] or not all(e["edge_id"] in rel_ids for e in rule["bound_edges"]):
                        raise ValueError(f"{rule['id']} 证据不在本批有效关系内")
                    item_rows.append((batch_id, "clinical_pathway_rule", rule["id"], "I42.200",
                                      "local_pathway", rule["title"], approved[rule["id"]], "pending", "", "", now))
            conn.executemany(
                "INSERT INTO publish_batch_items(batch_id, entity_type, local_id, disease_code, "
                "label_or_kind, name, std_code, status, business_id, error_message, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                item_rows,
            )

        if dry_run:
            return self.get_batch(batch_id)  # type: ignore[return-value]

        return self._execute_batch_sync(
            batch_id,
            disease_node_ids=scope["active_disease_ids"],
            doc_id=doc_id,
            node_ids=[str(n["id"]) for n in active_nodes],
            rel_ids=[str(r["id"]) for r in active_rels],
            std_ids=[str(s["id"]) for s in active_stds],
            rule_ids=[str(r["id"]) for r in active_rules],
        )

    def _execute_batch_sync(
        self,
        batch_id: str,
        *,
        disease_node_ids: list[str],
        doc_id: str | None,
        node_ids: list[str],
        rel_ids: list[str],
        std_ids: list[str],
        rule_ids: list[str],
    ) -> dict[str, Any]:
        """执行（或局部重试）批次内各项的 Oracle 同步，并精确落账每个 item 的成功/失败状态。"""
        sync_summary: dict[str, Any] = {}
        failed_map: dict[tuple[str, str], str] = {}

        # 1) 图谱同步
        if disease_node_ids or node_ids or rel_ids:
            try:
                g_res = self.sync_service.sync_graph(
                    node_ids=disease_node_ids or node_ids,
                    doc_id=doc_id,
                    dry_run=False,
                )
                sync_summary["graph"] = g_res
                for f in g_res.get("failed") or []:
                    fid = str(f.get("id") or "")
                    if fid in set(node_ids):
                        failed_map[("kg_node", fid)] = str(f.get("reason") or "同步失败")
                    elif fid in set(rel_ids):
                        failed_map[("kg_relationship", fid)] = str(f.get("reason") or "同步失败")
            except Exception as exc:
                err = str(exc)
                sync_summary["graph_error"] = err
                for nid in node_ids:
                    failed_map[("kg_node", nid)] = err
                for rid in rel_ids:
                    failed_map[("kg_relationship", rid)] = err

        # 2) 单项标准同步
        if std_ids:
            try:
                s_res = self.sync_service.sync_standards(standard_ids=std_ids, dry_run=False)
                sync_summary["standards"] = s_res
                for f in s_res.get("failed") or []:
                    fid = str(f.get("id") or "")
                    if fid:
                        failed_map[("basis_standard", fid)] = str(f.get("reason") or "同步失败")
            except Exception as exc:
                err = str(exc)
                sync_summary["standards_error"] = err
                for sid in std_ids:
                    failed_map[("basis_standard", sid)] = err

        # 3) 组合规则同步
        if rule_ids:
            try:
                r_res = self.sync_service.sync_rules(rule_ids=rule_ids, dry_run=False)
                sync_summary["rules"] = r_res
                for f in r_res.get("failed") or []:
                    fid = str(f.get("id") or "")
                    if fid:
                        failed_map[("generated_rule", fid)] = str(f.get("reason") or "同步失败")
            except Exception as exc:
                err = str(exc)
                sync_summary["rules_error"] = err
                for rid in rule_ids:
                    failed_map[("generated_rule", rid)] = err

        now = utc_now()
        with self.db.connect() as conn:
            # 读取 business_sync_log 回填已写入的 business_id
            sync_log_biz: dict[tuple[str, str], str] = {}
            has_log = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='business_sync_log'"
            ).fetchone()
            if has_log:
                for row in conn.execute(
                    "SELECT entity_type, local_id, business_id FROM business_sync_log"
                ).fetchall():
                    sync_log_biz[(str(row["entity_type"]), str(row["local_id"]))] = str(row["business_id"] or "")

            targets = [
                *[("kg_node", lid) for lid in node_ids],
                *[("kg_relationship", lid) for lid in rel_ids],
                *[("basis_standard", lid) for lid in std_ids],
                *[("generated_rule", lid) for lid in rule_ids],
            ]
            for etype, lid in targets:
                if (etype, lid) in failed_map:
                    conn.execute(
                        "UPDATE publish_batch_items SET status = 'failed', error_message = ?, updated_at = ? "
                        "WHERE batch_id = ? AND entity_type = ? AND local_id = ?",
                        (failed_map[(etype, lid)][:500], now, batch_id, etype, lid),
                    )
                else:
                    biz_id = sync_log_biz.get((etype, lid), "")
                    conn.execute(
                        "UPDATE publish_batch_items SET status = 'synced', business_id = ?, "
                        "error_message = '', updated_at = ? "
                        "WHERE batch_id = ? AND entity_type = ? AND local_id = ?",
                        (biz_id, now, batch_id, etype, lid),
                    )

            remaining_failed = conn.execute(
                "SELECT COUNT(*) AS c FROM publish_batch_items WHERE batch_id = ? AND status = 'failed'",
                (batch_id,),
            ).fetchone()["c"]
            batch_row = conn.execute(
                "SELECT stage_status_json FROM publish_batches WHERE id = ?", (batch_id,)
            ).fetchone()
            stages = self.db.json_loads(batch_row["stage_status_json"], {}) if batch_row else {}
            if remaining_failed:
                batch_status = "partial_failed"
                stages["oracle_sync"] = "partial_failed"
            else:
                conn.execute("UPDATE publish_batch_items SET status='synced' WHERE batch_id=? AND entity_type='clinical_pathway_rule'", (batch_id,))
                batch_status = "synced_pending_verify"
                stages["oracle_sync"] = "done"
            stages["cdss_verify"] = "pending"
            conn.execute(
                "UPDATE publish_batches SET status = ?, stage_status_json = ?, "
                "sync_result_json = ?, updated_at = ? WHERE id = ?",
                (batch_status, self.db.json_dumps(stages), self.db.json_dumps(sync_summary), now, batch_id),
            )
        return self.get_batch(batch_id)  # type: ignore[return-value]

    # ── 3. 重试失败项 ──────────────────────────────────────────────────

    def retry_failed(self, batch_id: str) -> dict[str, Any]:
        """仅重试该批次内 status='failed' 的条目，不动已成功项。"""
        batch = self.get_batch(batch_id)
        if not batch:
            raise KeyError(batch_id)
        if batch["status"] not in ("partial_failed", "prechecked"):
            raise ValueError(f"当前批次状态 {batch['status']} 无需重试")
        failed_items = [it for it in batch["items"] if it["status"] in ("failed", "pending")]
        if not failed_items:
            raise ValueError("该批次没有需要重试的失败项")

        node_ids = [it["local_id"] for it in failed_items if it["entity_type"] == "kg_node"]
        rel_ids = [it["local_id"] for it in failed_items if it["entity_type"] == "kg_relationship"]
        std_ids = [it["local_id"] for it in failed_items if it["entity_type"] == "basis_standard"]
        rule_ids = [it["local_id"] for it in failed_items if it["entity_type"] == "generated_rule"]
        disease_ids = [
            it["local_id"] for it in batch["items"]
            if it["entity_type"] == "kg_node" and it["label_or_kind"] == "Disease"
            and (it["local_id"] in node_ids or bool(rel_ids))
        ]
        return self._execute_batch_sync(
            batch_id,
            disease_node_ids=disease_ids,
            doc_id=batch.get("doc_id"),
            node_ids=node_ids,
            rel_ids=rel_ids,
            std_ids=std_ids,
            rule_ids=rule_ids,
        )

    # ── 4. CDSS 消费验证 ───────────────────────────────────────────────

    def verify_cdss(
        self,
        batch_id: str,
        *,
        sample_patient: dict[str, Any] | None = None,
        verify_url: str | None = None,
    ) -> dict[str, Any]:
        """调用业务 CDSS 接口用固定病例校验本批专病是否已被正确消费。"""
        batch = self.get_batch(batch_id)
        if not batch:
            raise KeyError(batch_id)
        if batch["status"] not in ("synced_pending_verify", "verified"):
            raise ValueError(f"仅已写入业务库的批次可做 CDSS 验证（当前状态：{batch['status']}）")

        cfg = self.sys_config.get_all_configs() or {}
        url = str(
            verify_url
            or cfg.get("cdss_verify_url")
            or getattr(self.settings, "cdss_verify_url", "")
            or ""
        ).strip()

        patient = sample_patient
        if patient is None and _DEFAULT_SAMPLE_PATH.exists():
            try:
                patient = json.loads(_DEFAULT_SAMPLE_PATH.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                patient = None

        now = utc_now()
        if not url:
            result = {
                "verified": False,
                "status": "not_configured",
                "message": "尚未配置 CDSS 验证地址（cdss_verify_url），请传入 verify_url 或在系统配置中设置后再验",
                "checked_at": now,
            }
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE publish_batches SET verify_result_json = ?, updated_at = ? WHERE id = ?",
                    (self.db.json_dumps(result), now, batch_id),
                )
            return {**result, "batch": self.get_batch(batch_id)}

        disease_codes = batch.get("disease_codes") or []
        disease_names = [
            it["name"] for it in batch["items"]
            if it["entity_type"] == "kg_node" and it["label_or_kind"] == "Disease" and it["name"]
        ]
        try:
            import httpx

            resp = httpx.post(url, json=patient or {"diseaseCodes": disease_codes}, timeout=15.0)
            body_text = resp.text[:4000]
            matched_codes = [c for c in disease_codes if c and c in body_text]
            matched_names = [n for n in disease_names if n and n in body_text]
            ok = (200 <= resp.status_code < 300) and bool(matched_codes or matched_names)
            result = {
                "verified": ok,
                "status": "passed" if ok else "mismatch",
                "http_status": resp.status_code,
                "verify_url": url,
                "matched_disease_codes": matched_codes,
                "matched_disease_names": matched_names,
                "response_excerpt": body_text[:500],
                "message": "CDSS 消费验证通过" if ok else "CDSS 响应中未命中目标专病编码或名称",
                "checked_at": now,
            }
        except Exception as exc:
            result = {
                "verified": False,
                "status": "error",
                "verify_url": url,
                "message": f"调用 CDSS 验证接口失败：{exc}",
                "checked_at": now,
            }

        with self.db.connect() as conn:
            stages = dict(batch.get("stages") or {})
            next_status = batch["status"]
            if result["verified"]:
                stages["cdss_verify"] = "done"
                next_status = "verified"
            else:
                stages["cdss_verify"] = "failed"
                next_status = "synced_pending_verify"
            conn.execute(
                "UPDATE publish_batches SET status = ?, stage_status_json = ?, "
                "verify_result_json = ?, updated_at = ? WHERE id = ?",
                (next_status, self.db.json_dumps(stages), self.db.json_dumps(result), now, batch_id),
            )
        return {**result, "batch": self.get_batch(batch_id)}

    # ── 5. 安全撤回（带共享概念节点引用计数保护）──────────────────────

    def rollback_batch(self, batch_id: str, force: bool = False) -> dict[str, Any]:
        """沿批次撤回业务库影响：保护被其他未撤回批次或活跃边共享的概念节点。"""
        batch = self.get_batch(batch_id)
        if not batch:
            raise KeyError(batch_id)
        if batch["status"] == "rolled_back":
            return {"batch_id": batch_id, "already_rolled_back": True, "invalidated": 0, "skipped_shared_nodes": []}

        synced_items = [it for it in batch["items"] if it["status"] == "synced"]
        if not synced_items:
            now = utc_now()
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE publish_batches SET status = 'rolled_back', updated_at = ? WHERE id = ?",
                    (now, batch_id),
                )
            return {"batch_id": batch_id, "invalidated": 0, "skipped_shared_nodes": []}

        batch_rel_ids = {it["local_id"] for it in synced_items if it["entity_type"] == "kg_relationship"}
        to_invalidate: list[str] = []
        skipped_shared_nodes: list[dict[str, str]] = []

        with self.db.connect() as conn:
            # 1) 规则、标准、关系均为本批专有，全部纳入失效
            for it in synced_items:
                if it["entity_type"] in ("generated_rule", "basis_standard", "kg_relationship"):
                    to_invalidate.append(it["local_id"])

            # 2) 节点必须检查共享引用计数：仍被其他未撤回批次或其他 active 关系引用的节点不失效
            for it in synced_items:
                if it["entity_type"] != "kg_node":
                    continue
                nid = it["local_id"]
                other_batch_ref = conn.execute(
                    "SELECT COUNT(*) AS c FROM publish_batch_items i "
                    "JOIN publish_batches b ON b.id = i.batch_id "
                    "WHERE i.entity_type = 'kg_node' AND i.local_id = ? "
                    "AND i.status = 'synced' AND i.batch_id != ? AND b.status != 'rolled_back'",
                    (nid, batch_id),
                ).fetchone()["c"]
                other_active_rel = 0
                has_rel_tbl = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='kg_relationships'"
                ).fetchone()
                if has_rel_tbl:
                    if batch_rel_ids:
                        ph = ",".join("?" * len(batch_rel_ids))
                        other_active_rel = conn.execute(
                            "SELECT COUNT(*) AS c FROM kg_relationships "
                            f"WHERE status = 'active' AND (start_node_id = ? OR end_node_id = ?) "
                            f"AND id NOT IN ({ph})",
                            [nid, nid, *sorted(batch_rel_ids)],
                        ).fetchone()["c"]
                    else:
                        other_active_rel = conn.execute(
                            "SELECT COUNT(*) AS c FROM kg_relationships "
                            "WHERE status = 'active' AND (start_node_id = ? OR end_node_id = ?)",
                            (nid, nid),
                        ).fetchone()["c"]
                if other_batch_ref > 0 or other_active_rel > 0:
                    skipped_shared_nodes.append({
                        "local_id": nid,
                        "label": it["label_or_kind"],
                        "name": it["name"],
                        "reason": f"仍被 {other_batch_ref} 个其他已发布批次 / {other_active_rel} 条其他活跃关系引用",
                    })
                else:
                    to_invalidate.append(nid)

        invalidation_stats: dict[str, Any] = {}
        if to_invalidate and not force:
            try:
                invalidation_stats = self.sync_service.invalidate_local_entities(to_invalidate) or {}
                if int(invalidation_stats.get("failed") or 0) > 0:
                    raise RuntimeError(f"业务库失效有 {invalidation_stats['failed']} 项未确认")
            except Exception as exc:
                logger.error("publish batch rollback invalidation failed: %s", exc)
                return {
                    "batch_id": batch_id,
                    "invalidation_failed": True,
                    "invalidation_detail": f"业务库失效失败（{exc}），批次保持原状态以便重试",
                    "invalidated": 0,
                    "skipped_shared_nodes": skipped_shared_nodes,
                }

        now = utc_now()
        skipped_ids = {s["local_id"] for s in skipped_shared_nodes}
        with self.db.connect() as conn:
            for it in synced_items:
                next_st = "skipped_shared" if (it["entity_type"] == "kg_node" and it["local_id"] in skipped_ids) else "rolled_back"
                conn.execute(
                    "UPDATE publish_batch_items SET status = ?, updated_at = ? "
                    "WHERE batch_id = ? AND entity_type = ? AND local_id = ?",
                    (next_st, now, batch_id, it["entity_type"], it["local_id"]),
                )
            stages = dict(batch.get("stages") or {})
            stages["oracle_sync"] = "rolled_back"
            stages["cdss_verify"] = "rolled_back"
            conn.execute(
                "UPDATE publish_batches SET status = 'rolled_back', stage_status_json = ?, updated_at = ? "
                "WHERE id = ?",
                (self.db.json_dumps(stages), now, batch_id),
            )
        return {
            "batch_id": batch_id,
            "invalidated": len(to_invalidate),
            "invalidation_stats": invalidation_stats,
            "invalidation_skipped": bool(to_invalidate and force),
            "skipped_shared_nodes": skipped_shared_nodes,
        }

    # ── 6. 批次查询 ────────────────────────────────────────────────────

    def get_batch(self, batch_id: str) -> dict[str, Any] | None:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM publish_batches WHERE id = ?", (batch_id,)).fetchone()
            if row is None:
                return None
            items = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM publish_batch_items WHERE batch_id = ? "
                    "ORDER BY entity_type ASC, disease_code ASC, name ASC",
                    (batch_id,),
                ).fetchall()
            ]
        b = dict(row)
        return {
            "id": b["id"],
            "name": b["name"],
            "disease_codes": self.db.json_loads(b["disease_codes_json"], []),
            "doc_id": b["doc_id"],
            "pack_id": b["pack_id"],
            "status": b["status"],
            "stages": self.db.json_loads(b["stage_status_json"], {}),
            "precheck": self.db.json_loads(b["precheck_json"], {}),
            "sync_result": self.db.json_loads(b["sync_result_json"], {}),
            "verify_result": self.db.json_loads(b["verify_result_json"], {}),
            "operator": b["operator"],
            "created_at": b["created_at"],
            "updated_at": b["updated_at"],
            "items": items,
        }

    def list_batches(self, limit: int = 30) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM publish_batches ORDER BY created_at DESC LIMIT ?",
                (max(1, min(int(limit or 30), 200)),),
            ).fetchall()
            counts_by_batch: dict[str, dict[str, int]] = {}
            for r in conn.execute(
                "SELECT batch_id, status, COUNT(*) AS c FROM publish_batch_items GROUP BY batch_id, status"
            ).fetchall():
                counts_by_batch.setdefault(str(r["batch_id"]), {})[str(r["status"])] = int(r["c"])
        result: list[dict[str, Any]] = []
        for row in rows:
            b = dict(row)
            result.append({
                "id": b["id"],
                "name": b["name"],
                "disease_codes": self.db.json_loads(b["disease_codes_json"], []),
                "doc_id": b["doc_id"],
                "pack_id": b["pack_id"],
                "status": b["status"],
                "stages": self.db.json_loads(b["stage_status_json"], {}),
                "item_counts": counts_by_batch.get(str(b["id"]), {}),
                "verify_result": self.db.json_loads(b["verify_result_json"], {}),
                "operator": b["operator"],
                "created_at": b["created_at"],
                "updated_at": b["updated_at"],
            })
        return result

    @staticmethod
    def published_entity_ids(conn: Any, entity_type: str, local_ids: list[str]) -> set[str]:
        """查询哪些实体当前属于未撤回的已发布批次（供重抽写保护调用）。"""
        if not local_ids:
            return set()
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='publish_batch_items'"
        ).fetchone()
        if not has_tbl:
            return set()
        ph = ",".join("?" * len(local_ids))
        rows = conn.execute(
            "SELECT DISTINCT i.local_id FROM publish_batch_items i "
            "JOIN publish_batches b ON b.id = i.batch_id "
            f"WHERE i.entity_type = ? AND i.status = 'synced' "
            f"AND b.status != 'rolled_back' AND i.local_id IN ({ph})",
            [entity_type, *local_ids],
        ).fetchall()
        return {str(r["local_id"]) for r in rows}
