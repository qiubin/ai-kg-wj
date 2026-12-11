"""Rule source backfill service.

Reads CDSS rules (zycdss.r_rules) within a user-specified scope, loads each
rule's detail rows (zycdss.r_rules_detail.CONTENT, the rule condition text)
as extra prompt anchors, uses the LLM to extract source/origin info
(sourceName, publishTime, sourceText, sourceUrl) from a parsed document, and
writes back only the *missing* fields into `type=="result"` node data of
FLOW_CONTENT.

Guarantees:
- Never overwrites existing values (per-field "fill-if-missing").
- Only touches rules in the given scope (rule IDs array or CLASS_ID).
- Only updates rules with VALID_FLAG = 1.
- Rule detail CONTENT rows (e.g. "诊断项等于子宫肿物，且患者性别等于男…")
  are injected into the LLM prompt so extraction anchors on the precise
  rule logic, not just the rule name.
- sourceUrl is taken from the uploaded document's stored file path.
"""

import json
import logging
import re
from typing import Any

from app.clients.llm_client import LLMClient
from app.core.config import Settings
from app.db.database import Database
from app.db.oracle import config_from_mapping, connect as oracle_connect
from app.services.document_service import DocumentService
from app.services.prompt_service import PromptService
from app.services.sys_config_service import SysConfigService, resolve_config

logger = logging.getLogger("zoe-cdss")

SOURCE_FIELDS = ("sourceName", "publishTime", "sourceText", "sourceUrl")
# Rules per LLM batch (each rule carries its result nodes as anchors).
RULE_BATCH_SIZE = 30


class RuleSourceService:
    """Backfill missing source/origin fields of CDSS rules from documents."""

    def _get_config(self, key: str, default: Any = None) -> Any:
        """页面配置优先,其次 env。设置页暴露的键必须经此读取。"""
        return resolve_config(self.settings, getattr(self, "sys_config", None), key, default)

    def __init__(self, db: Database, settings: Settings, document_service: DocumentService):
        self.db = db
        self.settings = settings
        self.document_service = document_service
        self.sys_config = SysConfigService(db)
        self.llm = LLMClient(settings, self.sys_config)
        self.prompt_service = PromptService(db)

    # ── Oracle helpers ──
    # The Oracle connection is page-configured (系统设置 → 数据库配置) and stored
    # in sys_configs; it is deliberately NOT read from env vars.

    @staticmethod
    def _parse_dsn(oracle_url: str | None) -> str | None:
        """Convert jdbc:oracle:thin:@host:port:SID into an oracledb Easy Connect DSN.

        Legacy helper kept for reference/tests; the live connection reads the
        structured host/port/service settings from sys_configs instead.
        """
        if not oracle_url:
            return None
        m = re.search(r"@(.+)$", oracle_url.strip())
        dsn = m.group(1) if m else oracle_url.strip()
        # jdbc style `host:port:SID` -> easy connect `host:port/SID`
        head, sep, tail = dsn.rpartition(":")
        if sep and tail and ":" in head:
            dsn = f"{head}/{tail}"
        return dsn

    def _connect(self) -> "oracledb.Connection":
        """Connect to the Oracle database using the page-configured settings."""
        config = config_from_mapping(self.sys_config.get_all_configs())
        return oracle_connect(config)

    def fetch_rules(self, rule_ids: list[str] | None = None, class_id: str | None = None) -> list[dict[str, Any]]:
        """Load rules in scope with VALID_FLAG = 1."""
        if not rule_ids and not class_id:
            raise ValueError("至少需要提供规则 ID 数组或 CLASS_ID")
        conds: list[str] = []
        params: list[str] = []
        if rule_ids:
            placeholders = ", ".join(f":{i + 1}" for i in range(len(rule_ids)))
            conds.append(f"ID IN ({placeholders})")
            params.extend(rule_ids)
        if class_id:
            conds.append(f"CLASS_ID = :{len(params) + 1}")
            params.append(class_id)
        sql = (
            "SELECT ID, RULE_NAME, CLASS_ID, FLOW_CONTENT FROM zycdss.r_rules "
            f"WHERE VALID_FLAG = 1 AND ({' OR '.join(conds)})"
        )
        rules: list[dict[str, Any]] = []
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(sql, params)
            for row in cur:
                rules.append(
                    {
                        "id": row[0],
                        "rule_name": row[1],
                        "class_id": row[2],
                        "flow_content": row[3].read() if row[3] is not None else None,
                    }
                )
            # Rule details (r_rules_detail.CONTENT) are the rule condition texts
            # ("把content作为提示词"): fetch them per rule and feed to the LLM as
            # additional anchor context during source extraction.
            if rules:
                detail_map = self._fetch_rule_details(cur, [r["id"] for r in rules])
                for rule in rules:
                    rule["details"] = detail_map.get(rule["id"]) or []
        return rules

    @staticmethod
    def _fetch_rule_details(cur: Any, rule_ids: list[str]) -> dict[str, list[str]]:
        """Load VALID_FLAG=1 detail CONTENT rows grouped by RULE_ID."""
        placeholders = ", ".join(f":{i + 1}" for i in range(len(rule_ids)))
        cur.execute(
            "SELECT RULE_ID, CONTENT FROM zycdss.r_rules_detail "
            f"WHERE VALID_FLAG = 1 AND RULE_ID IN ({placeholders})",
            list(rule_ids),
        )
        detail_map: dict[str, list[str]] = {}
        for rule_id, content in cur:
            if content is None:
                continue
            text = str(content).strip()
            if text:
                detail_map.setdefault(str(rule_id), []).append(text)
        return detail_map

    def update_rule_flow_content(self, rule_id: str, flow_content: str) -> None:
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE zycdss.r_rules SET FLOW_CONTENT = :1, MODIFY_TIME = SYSDATE WHERE ID = :2",
                (flow_content, rule_id),
            )
            conn.commit()

    # ── source URL ──

    def _build_source_url(self, doc: dict[str, Any]) -> str:
        """Build the full source URL for a document.

        Prefers {file_base_url}/files/<filename> (HTTP-accessible) when
        file_base_url is configured; falls back to the stored file path.
        """
        file_path = str(doc.get("file_path") or "").replace("\\", "/")
        if not file_path:
            return ""
        base = (self.settings.file_base_url or "").strip().rstrip("/")
        if base:
            filename = file_path.rsplit("/", 1)[-1]
            return f"{base}/files/{filename}"
        return file_path

    # ── flow_content parsing ──

    @staticmethod
    def _parse_flow_content(flow_content: str | None) -> dict[str, Any] | None:
        if not flow_content:
            return None
        try:
            data = json.loads(flow_content)
        except (json.JSONDecodeError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _result_nodes(data: dict[str, Any]) -> list[dict[str, Any]]:
        nodes = data.get("nodeList") or []
        return [n for n in nodes if isinstance(n, dict) and n.get("type") == "result"]

    # ── document text ──

    def _document_text(self, doc_id: str) -> tuple[str, str]:
        """Return (text, title) assembled from chunks, mirroring KnowledgeCenterService."""
        with self.db.connect() as conn:
            doc = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
            rows = conn.execute(
                "SELECT content FROM extraction_chunks WHERE doc_id = ? ORDER BY chunk_index",
                (doc_id,),
            ).fetchall()
        if not doc:
            raise KeyError(f"Document not found: {doc_id}")
        text = "\n\n".join(row["content"] for row in rows if row["content"])
        return text, doc["title"]

    def _split_text(self, text: str) -> list[str]:
        """Split a long document into overlapping segments for extraction."""
        limit = self._get_config("llm_max_input_chars", 15000)
        if len(text) <= limit:
            return [text]
        overlap = self._get_config("llm_extract_overlap", 2000)
        segments = []
        start = 0
        while start < len(text):
            segments.append(text[start : start + limit])
            start += limit - overlap
        return segments

    # ── LLM extraction ──

    async def _llm_extract_sources(
        self, anchors: list[dict[str, Any]], document_text: str, model: str
    ) -> dict[str, dict[str, str]]:
        """Extract source fields per result node; merge across segments (first non-empty wins)."""
        merged: dict[str, dict[str, str]] = {}
        for segment in self._split_text(document_text):
            system, user = self.prompt_service.build_rule_source_prompt(anchors, segment)
            try:
                result_text = await self.llm._chat(
                    user, system=system, model=model, temperature=0.0,
                    max_tokens=self._get_config("llm_extract_max_tokens", 4096), json_mode=True,
                )
                data = json.loads(self.llm._extract_json(result_text))
            except Exception as exc:
                raise RuntimeError(f"LLM 规则出处提取失败: {exc}") from exc
            items = data.get("results") if isinstance(data, dict) else None
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                node_id = str(item.get("nodeId") or "").strip()
                if not node_id:
                    continue
                rec = merged.setdefault(node_id, {})
                for field in ("sourceName", "publishTime", "sourceText"):
                    value = str(item.get(field) or "").strip()
                    if value and not str(rec.get(field) or "").strip():
                        rec[field] = value
        return merged

    # ── main entry ──

    async def backfill(
        self,
        doc_id: str,
        rule_ids: list[str] | None = None,
        class_id: str | None = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Backfill missing source fields of in-scope rules from the document.

        Args:
            doc_id: Document ID.
            rule_ids: Optional list of rule IDs.
            class_id: Optional class ID.
            overwrite: If True, extract and overwrite existing source fields when matched.
        """
        # 1. Document: auto-parse when not parsed yet; sourceUrl = full URL of stored file.
        doc = self.document_service.get_document(doc_id)
        if doc.get("chunk_count", 0) == 0:
            await self.document_service.parse_document(doc_id)
        text, title = self._document_text(doc_id)
        source_url = self._build_source_url(doc)

        # 2. Rules in scope.
        rules = self.fetch_rules(rule_ids, class_id)
        total = len(rules)
        if total == 0:
            return {
                "status": "success", "message": "范围内未找到有效规则（VALID_FLAG=1）",
                "total": 0, "updated": 0, "skipped": 0, "failed": [],
                "field_counts": {f: 0 for f in SOURCE_FIELDS},
            }

        # 3. Build anchors for result nodes (all nodes if overwrite=True, else only those with missing fields).
        anchors: list[dict[str, Any]] = []
        skip_count = 0
        failed: list[dict[str, str]] = []
        for rule in rules:
            data = self._parse_flow_content(rule["flow_content"])
            if data is None:
                failed.append({"rule_id": rule["id"], "reason": "FLOW_CONTENT 不是合法 JSON，跳过"})
                continue
            nodes = []
            for node in self._result_nodes(data):
                nd = node.get("data") or {}
                if overwrite:
                    nodes.append(
                        {
                            "nodeId": node.get("id", ""),
                            "nodeName": node.get("name", ""),
                            "nodeValue": str((nd.get("value") or "")),
                            "missingFields": list(SOURCE_FIELDS),
                        }
                    )
                else:
                    missing = [f for f in SOURCE_FIELDS if not str(nd.get(f) or "").strip()]
                    if missing:
                        nodes.append(
                            {
                                "nodeId": node.get("id", ""),
                                "nodeName": node.get("name", ""),
                                "nodeValue": str((nd.get("value") or "")),
                                "missingFields": missing,
                            }
                        )
            if not nodes:
                skip_count += 1
                continue
            anchors.append(
                {
                    "ruleId": rule["id"],
                    "ruleName": rule["rule_name"] or "",
                    "classId": rule["class_id"] or "",
                    # 规则明细（r_rules_detail.CONTENT，规则条件原文）作为提示词锚点。
                    "ruleDetails": [d for d in (rule.get("details") or []) if d],
                    "nodes": nodes,
                }
            )

        if not anchors:
            return {
                "status": "success", "message": "范围内规则出处字段已齐全，无需回填",
                "total": total, "updated": 0, "skipped": skip_count, "failed": failed,
                "field_counts": {f: 0 for f in SOURCE_FIELDS},
            }

        # 4. LLM extraction in rule batches (merge per node across batches).
        model = self.llm.model_for()
        extracted: dict[str, dict[str, str]] = {}
        for i in range(0, len(anchors), RULE_BATCH_SIZE):
            batch = anchors[i : i + RULE_BATCH_SIZE]
            logger.info("rule source backfill: batch %d..%d of %d", i, i + len(batch), len(anchors))
            extracted.update(await self._llm_extract_sources(batch, text, model))

        # 5. Fill fields per rule and write back.
        field_counts = {f: 0 for f in SOURCE_FIELDS}
        updated = 0
        for rule in rules:
            data = self._parse_flow_content(rule["flow_content"])
            if data is None:
                continue
            changed = False
            for node in self._result_nodes(data):
                nd = node.get("data")
                if not isinstance(nd, dict):
                    continue
                node_id = str(node.get("id", "")).strip()
                node_extracted = extracted.get(node_id) or {}
                # 只有当大模型从本文档提取到了有效出处依据（sourceText / sourceName / publishTime 至少一项非空）时，
                # 才视为本文档与该规则结论匹配，允许回填提取字段及 sourceUrl；未匹配到依据时跳过不回填。
                has_match = any(
                    bool(str(node_extracted.get(f) or "").strip())
                    for f in ("sourceName", "publishTime", "sourceText")
                )
                if not has_match:
                    continue

                for field in SOURCE_FIELDS:
                    if not overwrite and str(nd.get(field) or "").strip():
                        continue
                    value = ""
                    if field == "sourceUrl":
                        value = source_url
                    else:
                        value = str(node_extracted.get(field) or "").strip()
                    if value and nd.get(field) != value:
                        nd[field] = value
                        field_counts[field] += 1
                        changed = True
            if changed:
                try:
                    self.update_rule_flow_content(rule["id"], json.dumps(data, ensure_ascii=False))
                    updated += 1
                except Exception as exc:
                    logger.exception("update rule %s failed", rule["id"])
                    failed.append({"rule_id": rule["id"], "reason": f"写回失败: {exc}"})

        return {
            "status": "success",
            "message": f"文档《{title}》溯源完成",
            "total": total,
            "updated": updated,
            "skipped": skip_count + (total - skip_count - len(anchors)),
            "failed": failed,
            "field_counts": field_counts,
        }
