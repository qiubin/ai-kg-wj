"""检验检查依据标准（basis_standards）：一条依据边的判定规格。

判定口径的识别/展示/校验统一走 app.services.judgment（单一实现）。
生命周期：抽取后自动起草 → pending → 人审/编辑 → active；边语义变化 → stale。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from typing import Any

from app.db.schema import ensure_once
from app.services.judgment import judge_from_quote, judgment_text, validate_judgment

logger = logging.getLogger("zoe-cdss")


def _utc_now() -> str:
    from app.db.database import utc_now

    return utc_now()


def _judgment_hash(judgment: dict[str, Any], evidence_text: str = "") -> str:
    """标准内容指纹 = 判定口径 + 引句。

    引句是判定的出处：引句变了（即使口径值不变），审核人必须重新核对
    "指南是否还这么写"——所以引句纳入指纹，变化即置 stale。
    """
    payload = {"judgment": judgment, "evidence": str(evidence_text or "").strip()}
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:32]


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
                    edge_id TEXT NOT NULL UNIQUE,
                    doc_id TEXT,
                    disease_code TEXT NOT NULL,
                    disease_name TEXT NOT NULL,
                    item_kind TEXT NOT NULL,
                    item_code TEXT NOT NULL,
                    item_name TEXT NOT NULL,
                    judgment_json TEXT NOT NULL,
                    evidence_text TEXT,
                    source_name TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    content_hash TEXT NOT NULL,
                    reject_reason TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_basis_standards_disease
                    ON basis_standards(disease_code);
                CREATE INDEX IF NOT EXISTS idx_basis_standards_status
                    ON basis_standards(status);
                """
            )

    # ── 口径识别（引句 → 判定口径）────────────────────────────────────

    def _judge_from_quote(self, edge: dict[str, Any]) -> dict[str, Any]:
        """从引句识别判定口径（共享实现，禁止本地另写一套）。"""
        return judge_from_quote(edge.get("evidence_text") or "", edge.get("direction") or "")

    # ── 起草（幂等，edge_id 唯一）──────────────────────────────────────

    def generate_from_edges(self, doc_id: str | None = None) -> dict[str, int]:
        """为已审依据边起草/刷新标准。边语义变化 → 已批标准置 stale。"""
        edges = self._load_edges(doc_id)
        result = {"edges": len(edges), "created": 0, "staled": 0, "skipped": 0}
        now = _utc_now()
        with self.db.connect() as conn:
            for e in edges:
                judgment = self._judge_from_quote(e)
                content = _judgment_hash(judgment, e.get("evidence_text") or "")
                existing = conn.execute(
                    "SELECT id, status, content_hash FROM basis_standards WHERE edge_id = ?",
                    (e["edge_id"],),
                ).fetchone()
                if existing:
                    if existing["content_hash"] == content and existing["status"] in ("pending", "active"):
                        result["skipped"] += 1
                        continue
                    conn.execute(
                        "UPDATE basis_standards SET judgment_json = ?, evidence_text = ?, "
                        "source_name = ?, status = 'stale', content_hash = ?, updated_at = ? "
                        "WHERE edge_id = ?",
                        (
                            json.dumps(judgment, ensure_ascii=False),
                            e.get("evidence_text") or "",
                            e.get("source_name") or "",
                            content, now, e["edge_id"],
                        ),
                    )
                    result["staled"] += 1
                    continue
                conn.execute(
                    "INSERT INTO basis_standards(id, edge_id, doc_id, disease_code, disease_name, "
                    "item_kind, item_code, item_name, judgment_json, evidence_text, source_name, "
                    "status, content_hash, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
                    (
                        f"bstd_{uuid.uuid4().hex[:12]}", e["edge_id"], e.get("doc_id"),
                        e["disease_code"], e["disease_name"],
                        "lab" if e.get("relation_type", "").endswith("LAB_BASIS") else "exam",
                        e["lab_code"], e["lab_name"],
                        json.dumps(judgment, ensure_ascii=False),
                        e.get("evidence_text") or "", e.get("source_name") or "",
                        content, now, now,
                    ),
                )
                result["created"] += 1
        logger.info("basis standards drafted: %s", result)
        return result

    def _load_edges(self, doc_id: str | None = None) -> list[dict[str, Any]]:
        """已审（active）依据边，含端点码与属性。与草稿生成同口径。"""
        sql = (
            "SELECT r.id AS edge_id, r.doc_id, r.relation_type, r.properties_json, "
            "       s.name AS disease_name, s.code AS disease_code, s.properties_json AS sprops, "
            "       e.name AS lab_name, e.code AS lab_code, e.properties_json AS eprops "
            "FROM kg_relationships r "
            "JOIN kg_nodes s ON s.id = r.start_node_id "
            "JOIN kg_nodes e ON e.id = r.end_node_id "
            "WHERE r.status = 'active' "
            "AND r.relation_type IN ('DISEASE_HAS_LAB_BASIS', 'DISEASE_HAS_EXAM_BASIS')"
        )
        params: list[Any] = []
        if doc_id:
            sql += " AND r.doc_id = ?"
            params.append(doc_id)
        rows: list[dict[str, Any]] = []
        with self.db.connect() as conn:
            for r in conn.execute(sql, params).fetchall():
                rel = dict(r)
                props = json.loads(rel.get("properties_json") or "{}")
                direction = str(
                    props.get("direction" if rel["relation_type"].endswith("LAB_BASIS") else "polarity") or ""
                ).strip().upper()
                sprops = json.loads(rel.get("sprops") or "{}")
                eprops = json.loads(rel.get("eprops") or "{}")
                disease_code = str(
                    rel.get("disease_code") or sprops.get("code") or sprops.get("icd10") or ""
                ).strip()
                lab_code = str(
                    rel.get("lab_code") or eprops.get("code") or ""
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
                        "evidence_text": str(props.get("evidence_text") or "").strip(),
                        "source_name": str(props.get("source_name") or "").strip(),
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
    ) -> dict[str, Any]:
        where, params = [], []
        if status:
            where.append("status = ?")
            params.append(status)
        if disease_code:
            where.append("disease_code = ?")
            params.append(disease_code)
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
        items = []
        for r in rows:
            item = dict(r)
            item["judgment"] = json.loads(item.pop("judgment_json") or "{}")
            item["judgment_text"] = judgment_text(item["judgment"])
            items.append(item)
        return {"total": total, "items": items}

    # ── 编辑 / 审批 ───────────────────────────────────────────────────

    def update_judgment(self, standard_id: str, judgment: dict[str, Any]) -> dict[str, Any]:
        """人工编辑判定口径（"建立自己的标准"的核心入口）。

        编辑后回到 pending 等审（人改的也要人确认——改与审可以是同一人，
        但状态流转保持一致）。content_hash 以新口径计算。
        """
        err = self._validate_judgment(judgment)
        if err:
            return {"ok": False, "error": err}
        now = _utc_now()
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT evidence_text FROM basis_standards WHERE id = ?", (standard_id,)
            ).fetchone()
            if not row:
                return {"ok": False, "error": "标准条目未找到"}
            content = _judgment_hash(judgment, row["evidence_text"] or "")
            updated = conn.execute(
                "UPDATE basis_standards SET judgment_json = ?, status = 'pending', "
                "content_hash = ?, updated_at = ? WHERE id = ?",
                (json.dumps(judgment, ensure_ascii=False), content, now, standard_id),
            ).rowcount or 0
        return {"ok": bool(updated)}

    @staticmethod
    def _validate_judgment(judgment: dict[str, Any]) -> str | None:
        return validate_judgment(judgment)

    def approve(self, standard_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            updated = conn.execute(
                "UPDATE basis_standards SET status = 'active', updated_at = ? "
                "WHERE id = ? AND status IN ('pending', 'stale')",
                (_utc_now(), standard_id),
            ).rowcount or 0
        return {"ok": bool(updated)}

    def reject(self, standard_id: str, reason: str = "") -> dict[str, Any]:
        with self.db.connect() as conn:
            updated = conn.execute(
                "UPDATE basis_standards SET status = 'rejected', reject_reason = ?, updated_at = ? "
                "WHERE id = ? AND status IN ('pending', 'stale')",
                (str(reason)[:300], _utc_now(), standard_id),
            ).rowcount or 0
        return {"ok": bool(updated)}
