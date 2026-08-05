import json
import uuid
from typing import Any

from app.clients.llm_client import LLMClient
from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.prompt_service import PromptService


class KnowledgeCenterService:
    """Knowledge extraction and graph construction (LLM-only, no regex fallback).

    Extraction always requires an LLM API. Regex fallback was removed because
    degraded data is unreliable for CDSS knowledge production.
    """

    def __init__(self, db: Database, settings: Settings, vector_service: Any = None):
        self.db = db
        self.settings = settings
        self.vector_service = vector_service
        self.llm = LLMClient(settings)
        self.prompt_service = PromptService(db)
        self.ensure_tables()

    def ensure_tables(self) -> None:
        with self.db.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS knowledge_templates (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    template_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS knowledge_items (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    knowledge_type TEXT NOT NULL,
                    template_id TEXT,
                    content_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS knowledge_sections (
                    id TEXT PRIMARY KEY,
                    knowledge_id TEXT NOT NULL,
                    section_id TEXT NOT NULL,
                    label TEXT NOT NULL,
                    content TEXT NOT NULL,
                    sort_no INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kg_node_classes (
                    id TEXT PRIMARY KEY,
                    template_id TEXT,
                    class_code TEXT NOT NULL,
                    class_name TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kg_relation_templates (
                    id TEXT PRIMARY KEY,
                    template_id TEXT,
                    source_class_code TEXT,
                    target_class_code TEXT,
                    relation_code TEXT NOT NULL,
                    relation_name TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kg_nodes (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT,
                    label TEXT NOT NULL,
                    name TEXT NOT NULL,
                    code TEXT,
                    properties_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kg_relationships (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT,
                    start_node_id TEXT NOT NULL,
                    start_node_name TEXT NOT NULL,
                    end_node_id TEXT NOT NULL,
                    end_node_name TEXT NOT NULL,
                    relation_type TEXT NOT NULL,
                    relation_name TEXT NOT NULL,
                    properties_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS knowledge_extraction_jobs (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    knowledge_template_id TEXT,
                    graph_template_id TEXT,
                    status TEXT NOT NULL,
                    message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            # Ponytail migration: existing kg_nodes / kg_relationships predate the
            # status column. Add it idempotently and backfill legacy rows.
            for table in ("kg_nodes", "kg_relationships"):
                cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if "status" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
            for table in ("kg_nodes", "kg_relationships"):
                conn.execute(f"UPDATE {table} SET status='active' WHERE status IS NULL OR status=''")

            self._seed_default_templates(conn)

    def _seed_default_templates(self, conn: Any) -> None:
        count = conn.execute("SELECT COUNT(*) FROM knowledge_templates").fetchone()[0]
        if count > 0:
            return

        now = utc_now()
        preset_knowledge = {
            "tpl_disease": {
                "name": "疾病知识模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "疾病知识",
                    "properties": [
                        {"id": "alias", "label": "别名"},
                        {"id": "engName", "label": "英文名"},
                        {"id": "commonPathogeny", "label": "常见病因"},
                        {"id": "commonSymptom", "label": "常见症状"},
                        {"id": "frequentCrowd", "label": "多发群体"},
                        {"id": "diseasePosition", "label": "常见发病部位"},
                        {"id": "heredity", "label": "是否遗传"},
                        {"id": "contagion", "label": "是否传染"},
                        {"id": "spreadChannel", "label": "传播途径"}
                    ],
                    "catalog": [
                        {"id": "summary", "label": "概述"},
                        {"id": "pathogeny", "label": "病因"},
                        {"id": "clinicalFeatures", "label": "临床表现"},
                        {"id": "symptom", "label": "症状"},
                        {"id": "examine", "label": "检查"},
                        {"id": "diagnostic", "label": "诊断"},
                        {"id": "diagnosticIdentify", "label": "鉴别诊断"},
                        {"id": "treatment", "label": "治疗"},
                        {"id": "concurrentDisease", "label": "并发疾病"},
                        {"id": "prevention", "label": "预防"},
                        {"id": "prognosis", "label": "预后"}
                    ]
                }
            },
            "tpl_drug": {
                "name": "药品说明书模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "药品说明书",
                    "properties": [
                        {"id": "genericName", "label": "通用名"},
                        {"id": "productName", "label": "商品名"},
                        {"id": "engName", "label": "英文名"},
                        {"id": "otcFlag", "label": "是否OTC"},
                        {"id": "bestBeforeDate", "label": "有效期"}
                    ],
                    "catalog": [
                        {"id": "summary", "label": "概述", "required": True},
                        {"id": "mainIngredients", "label": "成份"},
                        {"id": "indications", "label": "适应症", "required": True},
                        {"id": "usageDosage", "label": "用法用量"},
                        {"id": "contraindication", "label": "禁忌", "required": True},
                        {"id": "untowardEffect", "label": "不良反应"},
                        {"id": "mattersNeedAttention", "label": "注意事项", "required": True},
                        {"id": "drugInteraction", "label": "药物相互作用"},
                        {"id": "pregnantUseDrug", "label": "孕妇及哺乳期妇女用药"},
                        {"id": "childrenUseDrug", "label": "儿童用药"},
                        {"id": "oldManUseDrug", "label": "老人用药"},
                        {"id": "drugPharmacology", "label": "药理作用"},
                        {"id": "storage", "label": "贮藏"},
                        {"id": "manufacturer", "label": "生产企业"}
                    ]
                }
            },
            "tpl_symptom": {
                "name": "症状知识模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "症状知识",
                    "properties": [],
                    "catalog": [
                        {"id": "summary", "label": "概述"},
                        {"id": "pathogeny", "label": "病因"},
                        {"id": "clinicalFeatures", "label": "临床表现"},
                        {"id": "examine", "label": "检查"},
                        {"id": "diagnosticIdentify", "label": "鉴别诊断"},
                        {"id": "mitigationMethods", "label": "缓解方法"},
                        {"id": "commonDisease", "label": "常见疾病"},
                        {"id": "symptomaticDrugs", "label": "对症药品"}
                    ]
                }
            },
            "tpl_treatment": {
                "name": "治疗/处置知识模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "治疗知识",
                    "properties": [],
                    "catalog": [
                        {"id": "objective", "label": "目的"},
                        {"id": "preparationOfMaterials", "label": "用物准备"},
                        {"id": "operatingProcedures", "label": "操作程序"},
                        {"id": "mattersNeedAttention", "label": "注意事项"}
                    ]
                }
            },
            "tpl_surgery": {
                "name": "手术知识模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "手术知识",
                    "properties": [],
                    "catalog": [
                        {"id": "summary", "label": "概述"},
                        {"id": "indications", "label": "适应症"},
                        {"id": "contraindication", "label": "禁忌症"},
                        {"id": "preoperativePre", "label": "术前准备"},
                        {"id": "anaesthesiaWay", "label": "麻醉方式"},
                        {"id": "operativeSteps", "label": "手术步骤"},
                        {"id": "afterOpeCare", "label": "术后护理"},
                        {"id": "complication", "label": "并发症"}
                    ]
                }
            },
            "tpl_lab_test": {
                "name": "检验说明书模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "检验说明书",
                    "properties": [
                        {"id": "engName", "label": "英文缩写"},
                        {"id": "sexLimit", "label": "性别限制"},
                        {"id": "resultClass", "label": "结果类型"}
                    ],
                    "catalog": [
                        {"id": "summary", "label": "概述", "required": True},
                        {"id": "sampleGather", "label": "标本采集", "required": True},
                        {"id": "referenceScope", "label": "参考范围"},
                        {"id": "clinicalMean", "label": "临床意义"},
                        {"id": "mattersNeedAttention", "label": "注意事项"}
                    ]
                }
            },
            "tpl_general": {
                "name": "通用知识模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "通用知识模板",
                    "properties": [
                        {"id": "guideType", "label": "分类"},
                        {"id": "guideAuthor", "label": "作者"},
                        {"id": "publishTime", "label": "发布时间"}
                    ],
                    "catalog": [
                        {"id": "abstract", "label": "摘要"},
                        {"id": "summary", "label": "概述"},
                        {"id": "mainBody", "label": "正文"},
                        {"id": "references", "label": "参考文献"}
                    ]
                }
            }
        }

        preset_graph = {
            "tpl_graph_cdss": {
                "name": "CDSS 医疗知识图谱模板",
                "template_type": "graph",
                "payload": {
                    "node_classes": [
                        {"classCode": "Disease", "className": "疾病", "properties": [{"id": "alias", "label": "别名"}]},
                        {"classCode": "Symptom", "className": "症状", "properties": []},
                        {"classCode": "Drug", "className": "药品", "properties": []},
                        {"classCode": "Treatment", "className": "治疗手段", "properties": []},
                        {"classCode": "Exam", "className": "检查项目", "properties": []},
                        {"classCode": "Department", "className": "科室", "properties": []}
                    ],
                    "relation_templates": [
                        {"relationCode": "HAS_SYMPTOM", "relationName": "常见症状", "sourceClassCode": "Disease", "targetClassCode": "Symptom"},
                        {"relationCode": "TREAT_WITH_DRUG", "relationName": "治疗药物", "sourceClassCode": "Disease", "targetClassCode": "Drug"},
                        {"relationCode": "TREAT_WITH_METHOD", "relationName": "治疗手段", "sourceClassCode": "Disease", "targetClassCode": "Treatment"},
                        {"relationCode": "NEED_EXAM", "relationName": "相关检查", "sourceClassCode": "Disease", "targetClassCode": "Exam"},
                        {"relationCode": "BELONGS_TO_DEPT", "relationName": "就诊科室", "sourceClassCode": "Disease", "targetClassCode": "Department"}
                    ]
                }
            }
        }

        for tpl_id, item in preset_knowledge.items():
            conn.execute(
                "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (tpl_id, item["name"], item["template_type"], json.dumps(item["payload"], ensure_ascii=False), now, now),
            )

        for tpl_id, item in preset_graph.items():
            conn.execute(
                "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (tpl_id, item["name"], item["template_type"], json.dumps(item["payload"], ensure_ascii=False), now, now),
            )
            node_classes = item["payload"]["node_classes"]
            relation_templates = item["payload"]["relation_templates"]
            for nc in node_classes:
                conn.execute(
                    "INSERT INTO kg_node_classes(id, template_id, class_code, class_name, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (f"nc_{uuid.uuid4().hex[:12]}", tpl_id, nc["classCode"], nc["className"], json.dumps(nc, ensure_ascii=False), now),
                )
            for rt in relation_templates:
                conn.execute(
                    "INSERT INTO kg_relation_templates(id, template_id, source_class_code, target_class_code, relation_code, relation_name, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (f"rt_{uuid.uuid4().hex[:12]}", tpl_id, rt["sourceClassCode"], rt["targetClassCode"], rt["relationCode"], rt["relationName"], json.dumps(rt, ensure_ascii=False), now),
                )

    # ── template CRUD ──

    def save_template(self, name: str, template_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        if template_type not in {"knowledge", "graph"}:
            raise ValueError("template_type must be knowledge or graph")
        template_id = f"tpl_{uuid.uuid4().hex[:12]}"
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (template_id, name, template_type, self.db.json_dumps(payload), now, now),
            )
        if template_type == "graph":
            self._store_graph_template(template_id, payload)
        return self.get_template(template_id)

    def list_templates(self, template_type: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM knowledge_templates"
        args: tuple[Any, ...] = ()
        if template_type:
            sql += " WHERE template_type = ?"
            args = (template_type,)
        sql += " ORDER BY created_at DESC"
        with self.db.connect() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [self._map_template(dict(row)) for row in rows]

    def get_template(self, template_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM knowledge_templates WHERE id = ?", (template_id,)).fetchone()
        if not row:
            raise KeyError(f"Template not found: {template_id}")
        return self._map_template(dict(row))

    def update_template(self, template_id: str, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE knowledge_templates SET name = ?, payload_json = ?, updated_at = ? WHERE id = ?",
                (name, self.db.json_dumps(payload), now, template_id),
            )
        template = self.get_template(template_id)
        if template["template_type"] == "graph":
            self._store_graph_template(template_id, payload)
        return template

    def delete_template(self, template_id: str) -> None:
        with self.db.connect() as conn:
            conn.execute("DELETE FROM knowledge_templates WHERE id = ?", (template_id,))
            conn.execute("DELETE FROM kg_node_classes WHERE template_id = ?", (template_id,))

    # ── extraction ──

    async def extract_document(
        self,
        doc_id: str,
        knowledge_template_id: str | None,
        graph_template_id: str | None,
        knowledge_type: str,
    ) -> dict[str, Any]:
        if not knowledge_template_id and not graph_template_id:
            raise ValueError("至少需要选择一种模板（知识结构或图谱节点）")
        if not self.settings.llm_api_url:
            raise ValueError("未配置 LLM API（llm_api_url），知识/图谱抽取必须使用模型，禁止降级")

        text, title = self._document_text(doc_id)
        knowledge_template = self.get_template(knowledge_template_id) if knowledge_template_id else None
        graph_template = self.get_template(graph_template_id) if graph_template_id else None
        knowledge_spec = self._pick_knowledge_spec(knowledge_template["payload"], knowledge_type) if knowledge_template else {}

        now = utc_now()
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO knowledge_extraction_jobs(id, doc_id, knowledge_template_id, graph_template_id, status, message, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (job_id, doc_id, knowledge_template_id, graph_template_id, "running", "", now, now),
            )

        try:
            knowledge_id = None
            section_records: list[dict[str, Any]] = []
            prop_records: list[tuple[str, str, str]] = []
            nodes = []
            relationships = []

            # LLM-only extraction (no regex fallback — degraded data is unreliable)
            if knowledge_template_id and knowledge_template:
                knowledge_id, section_records, prop_records = await self._extract_with_llm(
                    doc_id, title, knowledge_type, knowledge_template_id, knowledge_spec, text
                )
            if graph_template_id and graph_template:
                nodes, relationships = await self._extract_graph_with_llm(
                    doc_id, title, text, graph_template["payload"]
                )

            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE knowledge_extraction_jobs SET status = ?, message = ?, updated_at = ? WHERE id = ?",
                    ("success", f"sections={len(section_records)}", utc_now(), job_id),
                )
            return {
                "job_id": job_id, "status": "success", "knowledge_count": 1,
                "section_count": len(section_records), "node_count": len(nodes),
                "relationship_count": len(relationships), "indexed_count": 0,
            }
        except Exception as exc:
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE knowledge_extraction_jobs SET status = ?, message = ?, updated_at = ? WHERE id = ?",
                    ("failed", str(exc), utc_now(), job_id),
                )
            raise

    async def _extract_with_llm(
        self, doc_id: str, title: str, knowledge_type: str,
        template_id: str, spec: dict[str, Any], text: str,
    ) -> tuple[str, list[dict[str, Any]], list[tuple[str, str, str]]]:
        """LLM-powered structured knowledge extraction.

        Returns (knowledge_id, section_records, property_records) where
        property_records is a list of (prop_id, label, value) tuples suitable
        for vector indexing.
        """
        catalog = spec.get("catalog") or [{"id": "summary", "label": "summary"}]
        properties = spec.get("properties") or []
        section_ids = [str(item.get("id") or f"section_{i}") for i, item in enumerate(catalog)]
        section_labels = [str(item.get("label") or sid) for sid, item in zip(section_ids, catalog)]
        prop_ids = [str(p.get("id") or f"prop_{i}") for i, p in enumerate(properties)]
        prop_labels = [str(p.get("label") or pid) for pid, p in zip(prop_ids, properties)]

        # Build prompt using PromptService (global config + template-level override)
        template_payload = self.get_template(template_id)["payload"] if template_id else {}
        prop_fields = dict(zip(prop_ids, prop_labels))
        section_fields = dict(zip(section_ids, section_labels))
        system, prompt = self.prompt_service.build_knowledge_prompt(
            template_payload=template_payload,
            prop_fields=prop_fields,
            section_fields=section_fields,
            document_text=text[:8000],
        )

        try:
            result_text = await self.llm._chat(prompt, system=system, temperature=0.0, max_tokens=4096)
            import json as _json
            parsed = _json.loads(self.llm._extract_json(result_text))
        except Exception as exc:
            raise RuntimeError(f"LLM 知识抽取失败（不降级）: {exc}") from exc

        if not isinstance(parsed, dict):
            raise RuntimeError("LLM 知识抽取返回格式非法（不降级，请检查提示词与模型输出）")

        prop_values = parsed.get("properties") or {}
        if not isinstance(prop_values, dict):
            prop_values = {}
        content_values = parsed.get("content") or {}
        if not isinstance(content_values, dict):
            content_values = {}

        # Keep only declared keys; coerce to string; drop empty.
        clean_props = {pid: str(prop_values.get(pid, "")).strip() for pid in prop_ids}
        clean_props = {k: v for k, v in clean_props.items() if v}
        clean_content = {sid: str(content_values.get(sid, "")).strip() for sid in section_ids}
        clean_content = {k: v for k, v in clean_content.items() if v}

        knowledge_id = f"knowledge_{uuid.uuid4().hex[:12]}"
        sections = []
        for i, sid in enumerate(section_ids):
            section_text = clean_content.get(sid, "")
            if section_text:
                sections.append({
                    "id": f"section_{uuid.uuid4().hex[:12]}",
                    "knowledge_id": knowledge_id,
                    "section_id": sid,
                    "label": section_labels[i],
                    "content": section_text[: self.settings.chunk_size],
                    "sort_no": i,
                })

        now = utc_now()
        with self.db.connect() as conn:
            conn.execute("DELETE FROM knowledge_items WHERE doc_id = ?", (doc_id,))
            conn.execute(
                "INSERT INTO knowledge_items(id, doc_id, title, knowledge_type, template_id, content_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (knowledge_id, doc_id, title, knowledge_type, template_id,
                 self.db.json_dumps({"properties": clean_props, "catalog": catalog, "content": clean_content}),
                 now, now),
            )
            for section in sections:
                conn.execute(
                    "INSERT INTO knowledge_sections(id, knowledge_id, section_id, label, content, sort_no, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (section["id"], knowledge_id, section["section_id"], section["label"],
                     section["content"], section["sort_no"], now),
                )
        prop_records = [
            (pid, prop_labels[i], clean_props[pid])
            for i, pid in enumerate(prop_ids)
            if pid in clean_props
        ]
        return knowledge_id, sections, prop_records

    async def _extract_graph_with_llm(
        self, doc_id: str, title: str, text: str, payload: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """LLM-powered graph extraction."""
        node_classes = payload.get("node_classes") or payload.get("nodeClasses") or []
        relation_templates = payload.get("relation_templates") or payload.get("relationTemplates") or []

        # Build prompt using PromptService (global config + template-level override)
        system, prompt = self.prompt_service.build_graph_prompt(
            template_payload=payload,
            node_classes=node_classes,
            relation_templates=relation_templates,
            document_text=text[:6000],
        )

        try:
            result_text = await self.llm._chat(prompt, system=system, temperature=0.0, max_tokens=4096)
            import json as _json
            data = _json.loads(self.llm._extract_json(result_text))
        except Exception as exc:
            raise RuntimeError(f"LLM 图谱抽取失败（不降级）: {exc}") from exc

        nodes = []
        relationships = []
        now = utc_now()
        node_map: dict[str, str] = {}

        with self.db.connect() as conn:
            # Delete only the still-pending rows from previous runs of this doc.
            # Active nodes/relationships are preserved (this is an additive
            # workflow: extract → review → approve).
            conn.execute("DELETE FROM kg_nodes WHERE doc_id = ? AND status = 'pending'", (doc_id,))
            conn.execute("DELETE FROM kg_relationships WHERE doc_id = ? AND status = 'pending'", (doc_id,))

            for n in (data.get("nodes") or []):
                nid = f"kg_node_{uuid.uuid4().hex[:12]}"
                label = str(n.get("label", ""))
                name = str(n.get("name", ""))
                node_map[name] = nid
                nodes.append({"id": nid, "doc_id": doc_id, "label": label, "name": name, "code": "", "properties": n.get("properties", {})})
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (nid, doc_id, label, name, "", self.db.json_dumps(n.get("properties", {})), "pending", now, now),
                )

            for r in (data.get("relationships") or []):
                rid = f"kg_rel_{uuid.uuid4().hex[:12]}"
                start_name = str(r.get("start", ""))
                end_name = str(r.get("end", ""))
                rel_type = str(r.get("type", ""))
                start_id = node_map.get(start_name, "")
                end_id = node_map.get(end_name, "")
                relationships.append({
                    "id": rid, "doc_id": doc_id, "start_node_id": start_id, "start_node_name": start_name,
                    "end_node_id": end_id, "end_node_name": end_name,
                    "relation_type": rel_type, "relation_name": rel_type, "properties": r.get("properties", {}),
                })
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, relation_type, relation_name, properties_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (rid, doc_id, start_id, start_name, end_id, end_name, rel_type, rel_type,
                     self.db.json_dumps(r.get("properties", {})), "pending", now, now),
                )

        return nodes, relationships

    # ── graph review workflow ──

    async def approve_pending_graph(self, doc_id: str, node_ids: list[str] | None = None) -> dict[str, int]:
        """Flip pending nodes/relationships for a doc to active and index them.

        If `node_ids` is None, all pending rows for the doc are approved. If a
        list is provided, only those nodes plus their relationships where
        BOTH endpoints are approved-or-in-the-list are activated.
        """
        with self.db.connect() as conn:
            if node_ids:
                placeholders = ",".join("?" * len(node_ids))
                pending_nodes = [dict(r) for r in conn.execute(
                    f"SELECT * FROM kg_nodes WHERE doc_id = ? AND status = 'pending' AND id IN ({placeholders})",
                    (doc_id, *node_ids),
                ).fetchall()]
            else:
                pending_nodes = [dict(r) for r in conn.execute(
                    "SELECT * FROM kg_nodes WHERE doc_id = ? AND status = 'pending'", (doc_id,),
                ).fetchall()]
            if not pending_nodes:
                return {"approved_nodes": 0, "approved_relationships": 0}
            approved_ids = {n["id"] for n in pending_nodes}
            now = utc_now()
            conn.execute(
                "UPDATE kg_nodes SET status = 'active', updated_at = ? "
                "WHERE doc_id = ? AND status = 'pending' AND id IN ({})".format(",".join("?" * len(approved_ids))),
                (now, doc_id, *approved_ids),
            )
            # Activate relationships where both endpoints are now active.
            active_names = {n["name"] for n in pending_nodes}
            pending_rels = [dict(r) for r in conn.execute(
                "SELECT * FROM kg_relationships WHERE doc_id = ? AND status = 'pending'", (doc_id,),
            ).fetchall()]
            activable_rels = [r for r in pending_rels
                              if r["start_node_name"] in active_names and r["end_node_name"] in active_names]
            if activable_rels:
                rel_ids = [r["id"] for r in activable_rels]
                conn.execute(
                    "UPDATE kg_relationships SET status = 'active', updated_at = ? "
                    "WHERE doc_id = ? AND status = 'pending' AND id IN ({})".format(",".join("?" * len(rel_ids))),
                    (now, doc_id, *rel_ids),
                )
        return {"approved_nodes": len(pending_nodes), "approved_relationships": len(activable_rels)}

    def reject_pending_graph(self, doc_id: str, node_ids: list[str] | None = None) -> dict[str, int]:
        """Discard pending graph rows for a doc (or specific nodes).

        If `node_ids` is None, all pending rows for the doc are removed. If a
        list is provided, only those nodes are removed; relationships whose
        endpoints are all removed also go away, others stay pending.
        """
        with self.db.connect() as conn:
            if node_ids:
                placeholders = ",".join("?" * len(node_ids))
                deleted_nodes = conn.execute(
                    f"DELETE FROM kg_nodes WHERE doc_id = ? AND status = 'pending' AND id IN ({placeholders})",
                    (doc_id, *node_ids),
                ).rowcount or 0
                kept_node_names = {row["name"] for row in conn.execute(
                    "SELECT name FROM kg_nodes WHERE doc_id = ? AND status = 'pending'", (doc_id,),
                ).fetchall()}
                pending_rels = [dict(r) for r in conn.execute(
                    "SELECT * FROM kg_relationships WHERE doc_id = ? AND status = 'pending'", (doc_id,),
                ).fetchall()]
                orphans = [r["id"] for r in pending_rels
                           if r["start_node_name"] not in kept_node_names
                           or r["end_node_name"] not in kept_node_names]
                deleted_rels = 0
                if orphans:
                    rel_ph = ",".join("?" * len(orphans))
                    deleted_rels = conn.execute(
                        f"DELETE FROM kg_relationships WHERE doc_id = ? AND status = 'pending' AND id IN ({rel_ph})",
                        (doc_id, *orphans),
                    ).rowcount or 0
                return {"deleted_nodes": int(deleted_nodes), "deleted_relationships": int(deleted_rels)}
            n = conn.execute("DELETE FROM kg_nodes WHERE doc_id = ? AND status = 'pending'", (doc_id,)).rowcount or 0
            r = conn.execute("DELETE FROM kg_relationships WHERE doc_id = ? AND status = 'pending'", (doc_id,)).rowcount or 0
        return {"deleted_nodes": int(n), "deleted_relationships": int(r)}

    # ── cascade & per-row delete ──

    def delete_document_cascade(self, doc_id: str) -> dict[str, int]:
        """Hard-delete every knowledge / graph artefact tied to a document.

        Knowledge property chunks (id = `<kid>_prop_<pid>`) are not in
        `knowledge_sections` and become orphans here — acceptable for MVP
        because their `source_id` no longer points anywhere in SQLite, so
        search results won't surface them.
        """
        with self.db.connect() as conn:
            section_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM knowledge_sections WHERE knowledge_id IN "
                "(SELECT id FROM knowledge_items WHERE doc_id = ?)", (doc_id,),
            ).fetchall()]
            node_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM kg_nodes WHERE doc_id = ?", (doc_id,),
            ).fetchall()]
            rel_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM kg_relationships WHERE doc_id = ?", (doc_id,),
            ).fetchall()]
            d_sections = conn.execute(
                "DELETE FROM knowledge_sections WHERE knowledge_id IN "
                "(SELECT id FROM knowledge_items WHERE doc_id = ?)", (doc_id,),
            ).rowcount or 0
            d_items = conn.execute(
                "DELETE FROM knowledge_items WHERE doc_id = ?", (doc_id,),
            ).rowcount or 0
            d_rels = conn.execute("DELETE FROM kg_relationships WHERE doc_id = ?", (doc_id,)).rowcount or 0
            d_nodes = conn.execute("DELETE FROM kg_nodes WHERE doc_id = ?", (doc_id,)).rowcount or 0
        vector_ids = section_ids + node_ids + rel_ids
        deleted_vectors = self.vector_service.delete_by_ids(vector_ids) if self.vector_service else 0
        return {
            "deleted_sections": int(d_sections),
            "deleted_knowledge_items": int(d_items),
            "deleted_kg_nodes": int(d_nodes),
            "deleted_kg_relationships": int(d_rels),
            "deleted_vectors": int(deleted_vectors),
        }

    def delete_knowledge_item(self, item_id: str) -> dict[str, int]:
        """Delete a single knowledge_item + its sections + section vector chunks.

        Property chunks for this item become orphans (see `delete_document_cascade`).
        """
        with self.db.connect() as conn:
            if not conn.execute("SELECT 1 FROM knowledge_items WHERE id = ?", (item_id,)).fetchone():
                raise KeyError(f"Knowledge item not found: {item_id}")
            section_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM knowledge_sections WHERE knowledge_id = ?", (item_id,),
            ).fetchall()]
            d_sections = conn.execute("DELETE FROM knowledge_sections WHERE knowledge_id = ?", (item_id,)).rowcount or 0
            d_items = conn.execute("DELETE FROM knowledge_items WHERE id = ?", (item_id,)).rowcount or 0
        deleted_vectors = self.vector_service.delete_by_ids(section_ids) if self.vector_service else 0
        return {"deleted_sections": int(d_sections), "deleted_knowledge_items": int(d_items), "deleted_vectors": int(deleted_vectors)}

    def delete_kg_node(self, node_id: str) -> dict[str, int]:
        """Delete a single kg_node + its relationships (active + pending) + vector chunks."""
        with self.db.connect() as conn:
            if not conn.execute("SELECT 1 FROM kg_nodes WHERE id = ?", (node_id,)).fetchone():
                raise KeyError(f"KG node not found: {node_id}")
            rel_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM kg_relationships WHERE start_node_id = ? OR end_node_id = ?", (node_id, node_id),
            ).fetchall()]
            d_rels = conn.execute(
                "DELETE FROM kg_relationships WHERE start_node_id = ? OR end_node_id = ?", (node_id, node_id),
            ).rowcount or 0
            d_nodes = conn.execute("DELETE FROM kg_nodes WHERE id = ?", (node_id,)).rowcount or 0
        deleted_vectors = self.vector_service.delete_by_ids([node_id, *rel_ids]) if self.vector_service else 0
        return {"deleted_kg_nodes": int(d_nodes), "deleted_kg_relationships": int(d_rels), "deleted_vectors": int(deleted_vectors)}

    def delete_kg_relationship(self, rel_id: str) -> dict[str, int]:
        with self.db.connect() as conn:
            if not conn.execute("SELECT 1 FROM kg_relationships WHERE id = ?", (rel_id,)).fetchone():
                raise KeyError(f"KG relationship not found: {rel_id}")
            d = conn.execute("DELETE FROM kg_relationships WHERE id = ?", (rel_id,)).rowcount or 0
        deleted_vectors = self.vector_service.delete_by_ids([rel_id]) if self.vector_service else 0
        return {"deleted_kg_relationships": int(d), "deleted_vectors": int(deleted_vectors)}

    # ── listing / search ──

    def list_generated(self, page: int = 1, page_size: int = 50) -> dict[str, list[dict[str, Any]]]:
        offset = (max(1, page) - 1) * page_size
        with self.db.connect() as conn:
            knowledge_items = [dict(row) for row in conn.execute("SELECT * FROM knowledge_items ORDER BY created_at DESC LIMIT ? OFFSET ?", (page_size, offset)).fetchall()]
            sections = [dict(row) for row in conn.execute("SELECT * FROM knowledge_sections ORDER BY sort_no LIMIT ? OFFSET ?", (page_size * 3, offset)).fetchall()]
            active_nodes = [dict(row) for row in conn.execute("SELECT * FROM kg_nodes WHERE status = 'active' ORDER BY created_at DESC LIMIT ? OFFSET ?", (page_size, offset)).fetchall()]
            active_rels = [dict(row) for row in conn.execute("SELECT * FROM kg_relationships WHERE status = 'active' ORDER BY created_at DESC LIMIT ? OFFSET ?", (page_size, offset)).fetchall()]
            pending_nodes = [dict(row) for row in conn.execute("SELECT * FROM kg_nodes WHERE status = 'pending' ORDER BY created_at DESC LIMIT ? OFFSET ?", (page_size, offset)).fetchall()]
            pending_rels = [dict(row) for row in conn.execute("SELECT * FROM kg_relationships WHERE status = 'pending' ORDER BY created_at DESC LIMIT ? OFFSET ?", (page_size, offset)).fetchall()]
        for item in knowledge_items:
            content = self.db.json_loads(item.pop("content_json"), {})
            if not isinstance(content, dict):
                content = {}
            content.setdefault("properties", {})
            content.setdefault("catalog", [])
            content.setdefault("content", {})
            item["content"] = content
        for node in (*active_nodes, *pending_nodes):
            node["properties"] = self.db.json_loads(node.pop("properties_json"), {})
        for rel in (*active_rels, *pending_rels):
            rel["properties"] = self.db.json_loads(rel.pop("properties_json"), {})
        return {
            "knowledge_items": knowledge_items,
            "knowledge_sections": sections,
            "kg_nodes": active_nodes,
            "kg_relationships": active_rels,
            "kg_pending_nodes": pending_nodes,
            "kg_pending_relationships": pending_rels,
        }

    # ── graph template storage ──

    def _store_graph_template(self, template_id: str, payload: dict[str, Any]) -> None:
        now = utc_now()
        node_classes = payload.get("node_classes") or payload.get("nodeClasses") or []
        relation_templates = payload.get("relation_templates") or payload.get("relationTemplates") or []
        with self.db.connect() as conn:
            conn.execute("DELETE FROM kg_node_classes WHERE template_id = ?", (template_id,))
            conn.execute("DELETE FROM kg_relation_templates WHERE template_id = ?", (template_id,))
            for item in node_classes:
                class_code = item.get("classCode") or item.get("class_code") or item.get("code") or item.get("label") or ""
                class_name = item.get("className") or item.get("class_name") or item.get("name") or class_code
                conn.execute(
                    "INSERT INTO kg_node_classes(id, template_id, class_code, class_name, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (f"node_class_{uuid.uuid4().hex[:12]}", template_id, class_code, class_name, self.db.json_dumps(item), now),
                )
            for item in relation_templates:
                relation_code = item.get("relationCode") or item.get("relation_code") or item.get("code") or item.get("type") or ""
                relation_name = item.get("relationName") or item.get("relation_name") or item.get("name") or relation_code
                conn.execute(
                    "INSERT INTO kg_relation_templates(id, template_id, source_class_code, target_class_code, relation_code, relation_name, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (f"rel_tpl_{uuid.uuid4().hex[:12]}", template_id,
                     item.get("sourceClassCode") or item.get("source_class_code") or "",
                     item.get("targetClassCode") or item.get("target_class_code") or "",
                     relation_code, relation_name, self.db.json_dumps(item), now),
                )

    # ── internal helpers ──

    def _document_text(self, doc_id: str) -> tuple[str, str]:
        with self.db.connect() as conn:
            doc = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
            rows = conn.execute(
                "SELECT content, chunk_index, metadata_json FROM chunks WHERE doc_id = ?",
                (doc_id,),
            ).fetchall()
        if not doc:
            raise KeyError(f"Document not found: {doc_id}")
        # Tables first, then text; within each, preserve chunk_index order.
        # LLM extraction truncates to first 6000-8000 chars, so table content must lead.
        typed: list[tuple[int, int, str]] = []
        for r in rows:
            meta = self.db.json_loads(r["metadata_json"], {})
            priority = 0 if meta.get("content_type") == "table" else 1
            typed.append((priority, r["chunk_index"], r["content"]))
        typed.sort(key=lambda x: (x[0], x[1]))
        text = "\n\n".join(content for _, _, content in typed)
        if not text.strip():
            raise ValueError("Document has no parsed chunks")
        return text, doc["title"]

    @staticmethod
    def _map_template(row: dict[str, Any]) -> dict[str, Any]:
        row["payload"] = Database.json_loads(row.pop("payload_json"), {})
        return row

    @staticmethod
    def _pick_knowledge_spec(payload: dict[str, Any], knowledge_type: str) -> dict[str, Any]:
        default = {"comment": "General Knowledge", "properties": [], "catalog": [{"id": "summary", "label": "summary"}], "content": {}}
        if knowledge_type in payload and isinstance(payload[knowledge_type], dict):
            return payload[knowledge_type]
        # User's template format: {comment, properties:[...], catalog:[...], content:{...}}
        # at top level. Return the payload itself only when it carries a
        # non-empty template (otherwise we'd lose the catalog fallback).
        if isinstance(payload.get("properties"), list) and payload["properties"]:
            return payload
        if isinstance(payload.get("catalog"), list) and payload["catalog"]:
            return payload
        # Legacy format: each value is a knowledge-type dict.
        for value in payload.values():
            if isinstance(value, dict):
                return value
        return default


if __name__ == "__main__":
    # ponytail self-check: _pick_knowledge_spec must always return a dict
    default = {"comment": "General Knowledge", "properties": [], "catalog": [{"id": "summary", "label": "summary"}], "content": {}}
    cases = [
        ("9999 with all-string values falls through to default", {"comment": "疾病知识", "catalog": []}, "9999", default),
        ("knowledge_type matches a dict key", {"1": {"comment": "ok", "catalog": []}}, "1", {"comment": "ok", "catalog": []}),
        ("empty payload", {}, "9999", default),
        ("non-dict knowledge_type value falls through to default", {"9999": "string-not-dict"}, "9999", default),
        ("mixed: first value is string, second is dict", {"comment": "x", "spec": {"catalog": []}}, "9999", {"catalog": []}),
    ]
    for name, payload, kt, expected in cases:
        result = KnowledgeCenterService._pick_knowledge_spec(payload, kt)
        assert isinstance(result, dict), f"{name}: expected dict, got {type(result).__name__} {result!r}"
        assert result == expected, f"{name}: expected {expected!r}, got {result!r}"
    print(f"OK: {len(cases)} cases all returned correct dicts")
