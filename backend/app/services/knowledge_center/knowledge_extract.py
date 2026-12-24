"""KnowledgeExtractionMixin：知识链路（编排→检索抽取→质量分→落库）。"""

import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from typing import Any, Callable

from app.clients.llm_client import LLMProviderError, LLMTransientError, LLMTruncationError
from app.db.database import utc_now
from app.services.evidence_aligner import EvidenceAligner
from app.services.evidence_retrieval_service_v2 import (
    EvidenceRetriever,
    FieldQuery,
    build_evidence_text,
    _terms,
)
from app.templating import (
    SchemaValidator,
    compile_document_meta_schema,
    compile_knowledge_schema,
)

logger = logging.getLogger("zoe-cdss")


class KnowledgeExtractionMixin:
    # ── extraction ──

    async def extract_document(
        self,
        doc_id: str,
        knowledge_template_id: str | None,
        graph_template_id: str | None,
        knowledge_type: str,
        job_id: str | None = None,
        pack_categories: list[str] | None = None,
        focus_diseases: list[str] | None = None,
        task_job_id: str | None = None,
        defer_conflict_resolve: bool = False,
    ) -> dict[str, Any]:
        if not knowledge_template_id and not graph_template_id:
            raise ValueError("至少需要选择一种模板（知识结构或图谱节点）")
        # Both API URL and model may be overridden in sys_configs at runtime.
        self.llm.api_url()
        # 长驻单例 service 的并发门建于启动时,这里按当前页面配置同步一次,
        # 让「设置页改并发」无需重启即可生效。
        self._llm_gate.set_max(int(self._get_config("llm_extract_max_concurrency", 8)))

        text, title = self._document_text(doc_id)
        knowledge_template = self.get_template(knowledge_template_id) if knowledge_template_id else None
        graph_template = self.get_template(graph_template_id) if graph_template_id else None

        # Auto-infer knowledge_type from template name if default 9999
        if knowledge_type == "9999" and knowledge_template:
            tpl_name = str(knowledge_template.get("name") or "")
            if tpl_name.endswith("-检查") or tpl_name.endswith("检查") or "检查" in tpl_name:
                knowledge_type = "8-2"
            elif tpl_name.endswith("-检验") or tpl_name.endswith("检验") or "检验" in tpl_name:
                knowledge_type = "8-1"
            elif "药品" in tpl_name:
                knowledge_type = "6"
            elif "症状" in tpl_name:
                knowledge_type = "9"
            elif "手术" in tpl_name:
                knowledge_type = "11"
            elif "治疗" in tpl_name:
                knowledge_type = "3"
            elif "疾病" in tpl_name:
                knowledge_type = "1"

        knowledge_spec = self._pick_knowledge_spec(knowledge_template["payload"], knowledge_type) if knowledge_template else {}

        # Cache key: doc content + template + requested model. In-memory cache,
        # so changing the model in the ARK console invalidates on restart.
        content_hash = hashlib.md5(text.encode("utf-8")).hexdigest()[:16]
        model = self.llm.model_for()

        now = utc_now()
        job_id = job_id or f"job_{uuid.uuid4().hex[:12]}"
        manages_status = job_id != task_job_id
        with self.db.connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM knowledge_extraction_jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO knowledge_extraction_jobs(id, doc_id, knowledge_template_id, graph_template_id, knowledge_type, status, message, progress, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (job_id, doc_id, knowledge_template_id, graph_template_id, knowledge_type, "running", "", 0, now, now),
                )
            elif manages_status:
                conn.execute(
                    "UPDATE knowledge_extraction_jobs SET status = ?, message = ?, updated_at = ? WHERE id = ?",
                    ("running", "", now, job_id),
                )

        _last_progress_time = 0.0
        _last_progress_pct = -1

        def progress(message: str, percent: int | None = None) -> None:
            """Throttled progress update: persist job message + broadcast
            via WebSocket. Avoids high-frequency DB UPDATE and WebSocket churn."""
            nonlocal _last_progress_time, _last_progress_pct
            now_ts = time.perf_counter()
            is_terminal = percent in (0, 100) or message.endswith("completed") or message.startswith("items=")
            pct_changed = percent is not None and (percent - _last_progress_pct >= 5 or percent < _last_progress_pct)
            time_elapsed = (now_ts - _last_progress_time) >= 1.5

            if not (is_terminal or pct_changed or time_elapsed):
                return

            _last_progress_time = now_ts
            if percent is not None:
                _last_progress_pct = percent

            try:
                with self.db.connect() as conn:
                    conn.execute(
                        "UPDATE knowledge_extraction_jobs SET message = ?, updated_at = ?, progress = COALESCE(?, progress) WHERE id = ?",
                        (message, utc_now(), percent, job_id),
                    )
                if task_job_id and task_job_id != job_id:
                    return
                from app.core.notifier import notifier
                loop = asyncio.get_running_loop()
                payload = {
                    "type": "extract_status",
                    "job_id": job_id,
                    "doc_id": doc_id,
                    "status": "extracting",
                    "message": message,
                }
                if percent is not None:
                    payload["progress"] = percent
                loop.create_task(notifier.broadcast(payload))
            except RuntimeError:
                pass

        try:
            # B1: knowledge + graph extraction are independent LLM calls — run in parallel.
            tasks = []
            idx_knowledge: int | None = None
            idx_graph: int | None = None
            if knowledge_template_id and knowledge_template:
                idx_knowledge = len(tasks)
                tasks.append(self._extract_with_llm(
                    doc_id, title, knowledge_type, knowledge_template_id, knowledge_spec, text, content_hash, model,
                    progress=progress,
                ))
            if graph_template_id and graph_template:
                idx_graph = len(tasks)
                tasks.append(self._extract_graph_with_llm(
                    doc_id, title, text, graph_template["payload"], graph_template_id, content_hash, model,
                    progress=progress, pack_categories=pack_categories, focus_diseases=focus_diseases,
                    candidate_job_id=task_job_id or job_id or "",
                    defer_conflict_resolve=defer_conflict_resolve,
                ))

            results = await self._gather_or_raise(tasks) if tasks else []

            knowledge_id = section_records = prop_records = None
            nodes, relationships = [], []
            knowledge_count = 0
            if idx_knowledge is not None:
                knowledge_id, section_records, prop_records = results[idx_knowledge]
                if isinstance(knowledge_id, list):
                    knowledge_count = len(knowledge_id)
                elif knowledge_id is not None:
                    knowledge_count = 1
                else:
                    knowledge_count = 0
            if idx_graph is not None:
                nodes, relationships = results[idx_graph]

            sec_count = len(section_records or [])
            if idx_knowledge is not None and knowledge_count == 0 and not nodes:
                job_msg = "items=0 sections=0 (无合格条目，已按质量门禁过滤)"
            else:
                job_msg = f"items={knowledge_count} sections={sec_count}"

            # Graph per-status stats: 'success' must tell apart "extracted
            # good data" from "extracted lots of low-quality data".
            stats: dict[str, Any] = {}
            if idx_graph is not None:
                node_statuses = [str(n.get("status") or "") for n in nodes]
                rel_statuses = [str(r.get("status") or "") for r in relationships]
                stats = {
                    "node_total": len(nodes),
                    "node_active": node_statuses.count("active"),
                    "node_pending": node_statuses.count("pending"),
                    "node_rejected": node_statuses.count("rejected"),
                    "relationship_total": len(relationships),
                    "relationship_active": rel_statuses.count("active"),
                    "relationship_pending": rel_statuses.count("pending"),
                    "relationship_rejected": rel_statuses.count("rejected"),
                }
                job_msg += (
                    f" nodes={stats['node_total']}(active={stats['node_active']} "
                    f"pending={stats['node_pending']} rejected={stats['node_rejected']}) "
                    f"rels={stats['relationship_total']}(active={stats['relationship_active']} "
                    f"pending={stats['relationship_pending']})"
                )

            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE knowledge_extraction_jobs SET status = CASE WHEN ? THEN 'success' ELSE status END, "
                    "message = ?, stats_json = ?, updated_at = ? WHERE id = ?",
                    (
                        manages_status,
                        job_msg,
                        self.db.json_dumps(stats) if stats else "",
                        utc_now(), job_id,
                    ),
                )
            return {
                "job_id": job_id, "status": "success", "knowledge_count": knowledge_count,
                "section_count": len(section_records or []), "node_count": len(nodes),
                "relationship_count": len(relationships), "indexed_count": 0,
                # 计数消息随返回值上抛，避免上层用「完成」覆盖掉它。
                "message": job_msg, "stats": stats,
                "graph_ids": (
                    {n["id"] for n in nodes if n.get("id") and n.get("status") != "rejected"},
                    {r["id"] for r in relationships if r.get("id") and r.get("status") != "rejected"},
                ),
            }
        except Exception as exc:
            if manages_status:
                with self.db.connect() as conn:
                    conn.execute(
                        "UPDATE knowledge_extraction_jobs SET status = ?, message = ?, updated_at = ? WHERE id = ?",
                        ("failed", str(exc), utc_now(), job_id),
                    )
            raise
    @staticmethod
    def _payload_fingerprint(payload: dict[str, Any]) -> str:
        """Stable 16-hex fingerprint of a JSON payload (sort_keys)."""
        return hashlib.md5(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]

    def _knowledge_cache_strategy(self, spec: dict[str, Any]) -> str:
        """Knowledge-side cache strategy, incl. template-spec fingerprint.

        模板改动必须击穿缓存：strategy 只含检索/门限参数时，改模板后重抽
        会命中旧结果（图谱侧同型事故：方案模板关系被清空后重抽仍为空，
        旧缓存把修复完全掩盖）。k 侧用 spec 指纹，v2 起并入。
        """
        return (
            f"retrieval-v2:tpl={self._payload_fingerprint(spec)}:"
            f"{min(3, max(1, self._get_config('llm_retrieval_top_k', 3)))}:"
            f"{max(1, self._get_config('llm_retrieval_group_fields', 6))}:"
            f"{self._get_config('llm_retrieval_max_context_chars', 10000)}:"
            f"{self._get_config('llm_extract_max_tokens', 4096)}:"
            f"evf={1 if self._get_config('llm_entity_evidence_filter', True) else 0}:"
            f"cov={self._get_config('llm_min_evidence_coverage', 0.6)}:"
            f"minq={self._get_config('llm_min_quality_score', 0.6)}"
        )
    async def _extract_with_llm(
        self, doc_id: str, title: str, knowledge_type: str,
        template_id: str, spec: dict[str, Any], text: str,
        content_hash: str, model: str,
        progress: Callable[..., None] | None = None,
    ) -> tuple[str, list[dict[str, Any]], list[tuple[str, str, str]]]:
        """LLM knowledge extraction with cache + optional long-doc map-reduce.

        Returns (knowledge_id, section_records, property_records) where
        property_records is a list of (prop_id, label, value) tuples suitable
        for vector indexing.
        """
        strategy = self._knowledge_cache_strategy(spec)
        cache_key = self._cache_key(
            "k", doc_id, template_id, model, f"{content_hash}:{strategy}"
        )
        parsed = self._cache_get(cache_key)
        if parsed is None:
            parsed = await self._llm_extract_knowledge(
                doc_id, text, spec, model, template_id,
                progress=progress, checkpoint_key=cache_key,
            )
            self._cache_put(cache_key, parsed)
        if isinstance(parsed.get("items"), list):
            return self._persist_knowledge_multi(
                doc_id, title, knowledge_type, template_id, spec, parsed
            )
        return self._persist_knowledge(doc_id, title, knowledge_type, template_id, spec, parsed)
    # ── extraction internals (cache, chunking, json_schema) ──

    CLINICAL_FACET_KEYWORDS = {
        "概述", "定义", "病因", "发病机制", "机制", "流行病学", "临床表现", "表现", "症状", "体征",
        "诊断", "鉴别诊断", "诊断标准", "辅助检查", "实验室检查", "影像学检查", "检查", "检验",
        "治疗", "治疗原则", "药物治疗", "非药物治疗", "手术治疗", "用药", "急诊处理",
        "预防", "预后", "随访", "监测", "并发症", "危险因素", "风险分层", "分型", "分期",
        "注意事项", "禁忌证", "总结", "参考文献", "指南", "共识", "编写专家组", "说明",
    }

    def _detect_document_layout(
        self, chunks: list[dict[str, Any]], text: str
    ) -> dict[str, Any]:
        """Classify document into 'single_entity_focus' or 'multi_entity_catalog'
        based on chunk headings and chapter structures."""
        headings: list[str] = []
        for c in chunks:
            st = str(c.get("section_title") or "").strip()
            if st and st not in headings:
                headings.append(st)

        if not headings and text:
            found = re.findall(
                r"^(?:#{1,3}|\d+\.|\([一二三四五六七八九十0-9]+\)|[一二三四五六七八九十]+[、.])\s*(.+)$",
                text,
                flags=re.MULTILINE,
            )
            headings = list(dict.fromkeys(h.strip() for h in found if h.strip()))

        if not headings:
            return {"layout": "single_entity_focus", "facet_ratio": 1.0, "section_entities": []}

        facet_count = 0
        non_facet_headings: list[str] = []
        for h in headings:
            h_clean = re.sub(r"^[\d\.\、\s\(\)一二三四五六七八九十]+", "", h).strip()
            if any(k in h_clean for k in self.CLINICAL_FACET_KEYWORDS):
                facet_count += 1
            else:
                if len(h_clean) >= 2:
                    non_facet_headings.append(h_clean)

        facet_ratio = facet_count / max(1, len(headings))

        if len(non_facet_headings) >= 3 and facet_ratio < 0.45:
            return {
                "layout": "multi_entity_catalog",
                "facet_ratio": round(facet_ratio, 2),
                "section_entities": non_facet_headings,
            }

        return {
            "layout": "single_entity_focus",
            "facet_ratio": round(facet_ratio, 2),
            "section_entities": non_facet_headings,
        }

    async def _llm_extract_knowledge(
        self, doc_id: str, text: str, spec: dict[str, Any], model: str,
        template_id: str | None = None,
        progress: Callable[..., None] | None = None,
        checkpoint_key: str | None = None,
    ) -> dict[str, Any]:
        """Retrieve 2-3 focused chunks per field, then extract in small groups.

        The old implementation sent every chapter to the model with the entire
        template.  A 22-field/400k-character document therefore produced more
        than 30 large calls.  Retrieval-first extraction scans chunks locally,
        while the LLM sees only evidence relevant to four fields at a time.
        """
        catalog = spec.get("catalog") or [{"id": "summary", "label": "summary"}]
        properties = spec.get("properties") or []
        section_ids = [str(item.get("id") or f"section_{i}") for i, item in enumerate(catalog)]
        section_labels = [str(item.get("label") or sid) for sid, item in zip(section_ids, catalog)]
        prop_ids = [str(p.get("id") or f"prop_{i}") for i, p in enumerate(properties)]
        prop_labels = [str(p.get("label") or pid) for pid, p in zip(prop_ids, properties)]
        template_payload = spec
        chunks = self._retrieval_chunks(doc_id, text)
        retriever = EvidenceRetriever(chunks)
        top_k = max(1, min(3, self.settings.llm_retrieval_top_k))

        # Entity-level extraction: the template declares an item_key field
        # (e.g. examName for a lab-test template); the document is split into
        # one knowledge item per distinct entity value.
        item_key = str(spec.get("item_key") or "").strip()
        if item_key:
            return await self._llm_extract_entities(
                doc_id, text, spec, item_key, model, template_id, progress=progress
            )

        expansions = await self._expanded_queries(template_id, [*prop_labels, *section_labels])
        prop_queries = [
            self._field_query(item, prop_ids[index], prop_labels[index], "property",
                              expansions.get(prop_labels[index], ""))
            for index, item in enumerate(properties)
        ]
        section_queries = [
            self._field_query(item, section_ids[index], section_labels[index], "content",
                              expansions.get(section_labels[index], ""))
            for index, item in enumerate(catalog)
        ]
        fields = [*prop_queries, *section_queries]
        content_top_k = min(6, max(3, self.settings.llm_retrieval_top_k + 2))
        evidence = {}
        for field in fields:
            field_top_k = content_top_k if field.kind == "content" else top_k
            evidence[field.field_id] = retriever.retrieve(field, field_top_k)

        # Document metadata is also retrieval-based instead of receiving the
        # whole document or an arbitrary prefix.
        document_meta: dict[str, Any] = {}
        doc_schema = compile_document_meta_schema(template_payload)
        if doc_schema:
            meta_items = template_payload.get("document_fields") or []
            meta_queries = [
                self._field_query(
                    item,
                    str(item.get("id") or f"document_field_{index}"),
                    str(item.get("label") or item.get("id") or f"document_field_{index}"),
                    "document_meta",
                )
                for index, item in enumerate(meta_items)
            ]
            meta_evidence = {
                field.field_id: retriever.retrieve(field, top_k) for field in meta_queries
            }
            meta_input = build_evidence_text(
                meta_queries,
                meta_evidence,
                self.settings.llm_retrieval_max_context_chars,
            )
            async with self._llm_gate:
                document_meta = await self._llm_document_meta(
                    meta_input, template_payload, doc_schema, model
                )

        group_size = max(1, int(self._get_config("llm_retrieval_group_fields", 4)))
        field_groups = [fields[index : index + group_size] for index in range(0, len(fields), group_size)]

        # P5 per-group checkpoint: every completed group is persisted under
        # "<checkpoint_key>:grp:<i>", so retrying a failed job re-extracts
        # only the groups that never finished instead of the whole document.
        checkpoint_on = bool(self.settings.llm_group_checkpoint_enabled and checkpoint_key)
        results: list[Any] = [None] * len(field_groups)
        pending: list[tuple[int, list]] = []
        resumed = 0
        for gi, group in enumerate(field_groups):
            cached = (
                self._cache_get(f"{checkpoint_key}:grp:{gi}") if checkpoint_on else None
            )
            if isinstance(cached, dict):
                results[gi] = cached
                resumed += 1
            else:
                pending.append((gi, group))

        async def _run_group(gi: int, group: list) -> dict[str, Any]:
            group_result = await self._extract_field_group(
                group, evidence, template_payload, properties, catalog,
                prop_ids, section_ids, model,
            )
            if checkpoint_on:
                self._cache_put(f"{checkpoint_key}:grp:{gi}", group_result)
            return group_result

        if pending and progress:
            progress(
                f"knowledge field extraction starting "
                f"({len(pending)}/{len(field_groups)} groups"
                + (f", resumed {resumed}" if resumed else "") + ")",
                20,
            )
        logger.info(
            "retrieval extraction doc=%s chunks=%s fields=%s groups=%d "
            "resumed=%d pending=%d top_k=%s model=%s",
            doc_id, len(chunks), len(fields), len(field_groups),
            resumed, len(pending), top_k, model,
        )
        if pending:
            done = await self._gather_or_raise([
                _run_group(gi, group) for gi, group in pending
            ])
            for (gi, _group), group_result in zip(pending, done):
                results[gi] = group_result
        if progress:
            progress(f"knowledge field extraction completed ({len(field_groups)} groups)", 60)
        results = [item for item in results if item is not None]
        parsed = self._merge_knowledge(results, section_ids, prop_ids)

        # P2 targeted recall pass: fields still empty whose best evidence
        # score is below the gate get one wider retrieval sweep and one more
        # LLM call before being given up on.
        if self.settings.llm_second_pass_enabled:
            parsed = await self._second_pass_weak_fields(
                doc_id=doc_id,
                fields=fields,
                evidence=evidence,
                retriever=retriever,
                parsed=parsed,
                template_payload=template_payload,
                properties=properties,
                catalog=catalog,
                prop_ids=prop_ids,
                section_ids=section_ids,
                model=model,
                progress=progress,
            )

        parsed["document_meta"] = document_meta
        return parsed

    @staticmethod
    def _max_evidence_score(matches: list[Any]) -> float:
        return max((match.score for match in matches or []), default=0.0)

    async def _second_pass_weak_fields(
        self, *, doc_id: str, fields: list, evidence: dict[str, list],
        retriever: Any, parsed: dict[str, Any], template_payload: dict[str, Any],
        properties: list[dict[str, Any]], catalog: list[dict[str, Any]],
        prop_ids: list[str], section_ids: list[str], model: str,
        progress: Callable[..., None] | None = None,
    ) -> dict[str, Any]:
        """One bounded recall sweep over empty fields with weak evidence."""
        merged_props = parsed.get("properties") or {}
        merged_content = parsed.get("content") or {}
        min_score = float(self.settings.llm_second_pass_min_score)
        weak: list = []
        for field in fields:
            filled = (
                str(merged_props.get(field.field_id) or "").strip()
                if field.kind == "property"
                else str(merged_content.get(field.field_id) or "").strip()
            )
            if filled:
                continue
            if self._max_evidence_score(evidence.get(field.field_id)) >= min_score:
                continue
            weak.append(field)
        if not weak:
            return parsed

        boost_top_k = max(1, int(self.settings.llm_second_pass_top_k))
        boosted = {
            field.field_id: retriever.retrieve(field, boost_top_k) for field in weak
        }
        sweep_size = max(1, int(self._get_config("llm_retrieval_group_fields", 4)))
        sweeps = [weak[i : i + sweep_size] for i in range(0, len(weak), sweep_size)]
        if progress:
            progress(f"knowledge second pass on {len(weak)} weak fields", 55)
        logger.info(
            "knowledge second pass doc=%s weak_fields=%d sweeps=%d boost_top_k=%d",
            doc_id, len(weak), len(sweeps), boost_top_k,
        )

        async def _run_sweep(sweep: list) -> dict[str, Any]:
            return await self._extract_field_group(
                sweep, boosted, template_payload, properties, catalog,
                prop_ids, section_ids, model,
            )

        extra_results = await self._gather_or_raise([_run_sweep(sweep) for sweep in sweeps])
        before = len(merged_props) + len([v for v in merged_content.values() if str(v).strip()])
        merged = self._merge_knowledge([parsed, *extra_results], section_ids, prop_ids)
        after_props = merged.get("properties") or {}
        after_content = merged.get("content") or {}
        after = len(after_props) + len([v for v in after_content.values() if str(v).strip()])
        if after > before:
            logger.info(
                "knowledge second pass doc=%s recovered %d previously-empty fields",
                doc_id, after - before,
            )
        return merged

    async def _extract_field_group(
        self,
        group: list[FieldQuery],
        evidence: dict[str, list[Any]],
        template_payload: dict[str, Any],
        properties: list[dict[str, Any]],
        catalog: list[dict[str, Any]],
        prop_ids: list[str],
        section_ids: list[str],
        model: str,
    ) -> dict[str, Any]:
        """Run one LLM call for a group of template fields (shared by the
        document-level and entity-level extraction paths)."""
        group_prop_ids = [field.field_id for field in group if field.kind == "property"]
        group_section_ids = [field.field_id for field in group if field.kind == "content"]
        group_prop_set = set(group_prop_ids)
        group_section_set = set(group_section_ids)
        group_payload = {
            "comment": template_payload.get("comment", ""),
            "prompt_config": template_payload.get("prompt_config") or {},
            "properties": [
                item for index, item in enumerate(properties) if prop_ids[index] in group_prop_set
            ],
            "catalog": [
                item for index, item in enumerate(catalog) if section_ids[index] in group_section_set
            ],
        }
        compiled = (
            compile_knowledge_schema(group_payload, include_document_meta=False)
            if self._get_config("llm_json_schema", False) else None
        )
        source_text = build_evidence_text(
            group,
            evidence,
            self.settings.llm_retrieval_max_context_chars,
        )
        try:
            async with self._llm_gate:
                return await self._llm_knowledge_segment(
                    source_text,
                    group_payload,
                    {field.field_id: field.label for field in group if field.kind == "property"},
                    {field.field_id: field.label for field in group if field.kind == "content"},
                    group_prop_ids,
                    group_section_ids,
                    model,
                    compiled,
                )
        except LLMTruncationError:
            # Output budget exceeded. Splitting the scope is the only reliable
            # fix (the repair model shares the same budget), so halve the
            # field group and retry each half; a lone field that still does
            # not fit gets one call with a doubled output budget.
            pass
        if len(group) >= 2:
            mid = len(group) // 2
            halves = [group[:mid], group[mid:]]
            logger.info(
                "field group truncated (%d fields); splitting into %d + %d",
                len(group), len(halves[0]), len(halves[1]),
            )
            sub_results = await self._gather_or_raise([
                self._extract_field_group(
                    half, evidence, template_payload, properties, catalog,
                    prop_ids, section_ids, model,
                )
                for half in halves
            ])
            merged: dict[str, Any] = {"properties": {}, "content": {}}
            for sub in sub_results:
                merged["properties"].update(sub.get("properties") or {})
                merged["content"].update(sub.get("content") or {})
            return merged
        boosted = min(max(self._get_config("llm_extract_max_tokens", 4096) * 4, 8192), 16384)
        logger.info(
            "single field truncated; retrying with doubled output budget (%d tokens)",
            boosted,
        )
        async with self._llm_gate:
            return await self._llm_knowledge_segment(
                source_text,
                group_payload,
                {field.field_id: field.label for field in group if field.kind == "property"},
                {field.field_id: field.label for field in group if field.kind == "content"},
                group_prop_ids,
                group_section_ids,
                model,
                compiled,
                max_tokens_override=boosted,
            )

    # ── entity-level extraction (template item_key) ──

    async def _llm_extract_entities(
        self, doc_id: str, text: str, spec: dict[str, Any], item_key: str, model: str,
        template_id: str | None = None,
        progress: Callable[..., None] | None = None,
    ) -> dict[str, Any]:
        """Split the document into one knowledge item per entity.

        Pipeline: identify every distinct entity value of `item_key` (one LLM
        call over retrieval evidence), then extract one full record per entity
        (field-group calls scoped by the entity name).
        """
        catalog = spec.get("catalog") or [{"id": "summary", "label": "summary"}]
        properties = spec.get("properties") or []
        section_ids = [str(item.get("id") or f"section_{i}") for i, item in enumerate(catalog)]
        section_labels = [str(item.get("label") or sid) for sid, item in zip(section_ids, catalog)]
        prop_ids = [str(p.get("id") or f"prop_{i}") for i, p in enumerate(properties)]
        prop_labels = [str(p.get("label") or pid) for pid, p in zip(prop_ids, properties)]

        chunks = self._retrieval_chunks(doc_id, text)
        layout_info = self._detect_document_layout(chunks, text)
        doc_layout = layout_info.get("layout", "single_entity_focus")
        logger.info(
            "detected document layout doc=%s layout=%s facet_ratio=%.2f headings=%d",
            doc_id, doc_layout, layout_info.get("facet_ratio", 0.0), len(layout_info.get("section_entities", []))
        )
        retriever = EvidenceRetriever(chunks)
        top_k = max(1, min(3, self.settings.llm_retrieval_top_k))

        # Document metadata, entity identification, and expanded queries run in parallel
        async def _run_doc_meta() -> dict[str, Any]:
            doc_schema = compile_document_meta_schema(spec)
            if not doc_schema:
                return {}
            meta_items = spec.get("document_fields") or []
            meta_queries = [
                self._field_query(
                    item,
                    str(item.get("id") or f"document_field_{index}"),
                    str(item.get("label") or item.get("id") or f"document_field_{index}"),
                    "document_meta",
                )
                for index, item in enumerate(meta_items)
            ]
            meta_evidence = {
                field.field_id: retriever.retrieve(field, top_k) for field in meta_queries
            }
            meta_input = build_evidence_text(
                meta_queries,
                meta_evidence,
                self.settings.llm_retrieval_max_context_chars,
            )
            async with self._llm_gate:
                return await self._llm_document_meta(
                    meta_input, spec, doc_schema, model
                )

        async def _run_identify() -> list[dict[str, str]]:
            return await self._identify_entities(
                retriever, spec, item_key, model,
                doc_layout=doc_layout,
                section_entities=layout_info.get("section_entities", []),
            )

        async def _run_expansions() -> dict[str, str]:
            return await self._expanded_queries(template_id, [*prop_labels, *section_labels])

        meta_res, entities, expansions = await self._gather_or_raise([
            _run_doc_meta(),
            _run_identify(),
            _run_expansions(),
        ])
        document_meta: dict[str, Any] = meta_res if isinstance(meta_res, dict) else {}
        expansions = expansions if isinstance(expansions, dict) else {}
        entities = entities if isinstance(entities, list) else []
        logger.info(
            "entity extraction doc=%s item_key=%s entities=%d",
            doc_id, item_key, len(entities),
        )
        if progress:
            progress(f"entity identification completed ({len(entities)} items)", 20)

        total = len(entities)
        done = 0
        failed_count = 0
        pre_skipped_count = 0

        async def extract_one(entity: dict[str, str]) -> dict[str, Any] | None:
            """Extract one entity; a single failure must not sink the whole
            document (isolation): the entity is skipped with a log entry and
            the remaining entities still persist."""
            nonlocal done, failed_count, pre_skipped_count
            try:
                result = await self._extract_entity(
                    retriever, spec, item_key, entity, model,
                    prop_ids, prop_labels, section_ids, section_labels, top_k,
                    expansions,
                    doc_layout=doc_layout,
                )
                if result is None:
                    pre_skipped_count += 1
            except Exception as exc:
                failed_count += 1
                logger.warning(
                    "entity extraction failed name=%s: %s", entity.get("name"), exc,
                )
                result = None
            done += 1
            if progress:
                percent = 20 + int(50 * done / max(1, total))
                progress(f"knowledge item {done}/{total}: {entity.get('name', '')}", percent)
            return result

        item_results = await self._gather_bounded(
            [extract_one(entity) for entity in entities],
            self._get_config("llm_extract_max_concurrency", 8),
        )
        item_results = [result for result in item_results if result is not None]
        skipped = len(entities) - len(item_results)
        if skipped:
            logger.info(
                "entity extraction skipped %d/%d entities (pre_skipped=%d, failed=%d)",
                skipped, len(entities), pre_skipped_count, failed_count,
            )
        if not item_results:
            if failed_count > 0 and pre_skipped_count == 0:
                raise RuntimeError("所有实体抽取均异常失败（不降级）")
            logger.info("所有实体均因证据覆盖率低于阈值被跳过（共 %d 个）", pre_skipped_count)
            return {"items": [], "document_meta": document_meta, "pre_skipped_count": pre_skipped_count}
        return {"items": item_results, "document_meta": document_meta, "pre_skipped_count": pre_skipped_count}

    async def _identify_entities(
        self,
        retriever: EvidenceRetriever,
        spec: dict[str, Any],
        item_key: str,
        model: str,
        doc_layout: str = "single_entity_focus",
        section_entities: list[str] | None = None,
    ) -> list[dict[str, str]]:
        """List all distinct entity values of the item_key field.

        Entity recall is recall-first: the query is broadened with synonyms
        (e.g. 检验/检查/实验室) and more candidates are retrieved than for
        field extraction, because missing an entity loses an entire item.
        """
        properties = spec.get("properties") or []
        item_def = next(
            (p for p in properties if str(p.get("id")) == item_key), {}
        )
        label = str(item_def.get("label") or item_key)
        base = self._field_query(item_def, item_key, label, "property")
        broad = FieldQuery(
            item_key, label, "property",
            f"{base.query} 检查 检验 项目 实验室 指标 名称 检测",
        )
        evidence = retriever.retrieve(broad, top_k=50)
        source = build_evidence_text(
            [broad], {item_key: evidence}, self.settings.llm_retrieval_max_context_chars
        )
        mode = str(self._get_config("llm_entity_identify_mode", "auto")).strip().lower()
        # 知识抽取按实体逐条产出条目（一篇指南 = 多条疾病知识，各自带章节
        # 与证据），auto 默认列全量实体：宁多勿漏，由证据覆盖门禁 +
        # 人工审核过滤噪音。需要旧行为（只抽文档核心 1~3 个实体）时在
        # 配置里显式设 core_only；doc_layout 仅作参考信息保留。
        effective_mode = "all" if mode == "auto" else mode

        if effective_mode in ("core_only", "single_entity_focus"):
            system = (
                "你是一个精确的中文医学知识提取助手。你的任务是只提取文档作为主要对象进行详细阐述的核心实体名称。\n"
                "规则：\n"
                "1. 只提取文档主体深入阐述的核心主要实体（通常 1~3 个），不要提取仅在鉴别诊断、并发症、伴随疾病中顺带提及的次要实体\n"
                "2. 只从原文中提取，名称与原文表述一致，不要改写\n"
                "3. 只返回 JSON 对象，不要使用 markdown 代码块，不要包含额外文字"
            )
            prompt = (
                f"从下方文档证据中，提取本篇文档重点阐述的核心「{label}」主体名称。"
                f"不要提取仅在鉴别诊断或并发症中顺带提及的次要实体。\n\n"
                f'返回格式：{{"items": [{{"name": "实体名称"}}]}}\n\n'
                f"文档证据：\n{source}"
            )
        else:
            hint_str = ""
            if section_entities:
                hint_sample = "、".join(section_entities[:15])
                hint_str = f"\n参考章节实体提示：{hint_sample}\n"
            system = (
                "你是一个精确的中文医学知识提取助手。你的任务是列出文档中出现的全部实体名称。\n"
                "规则：\n"
                "1. 只从原文中提取，名称与原文表述一致，不要改写\n"
                "2. 去重，宁全勿漏\n"
                "3. 只返回 JSON 对象，不要使用 markdown 代码块，不要包含额外文字"
            )
            prompt = (
                f"从下方文档证据中，列出所有「{label}」实体的名称。"
                f"如果文档包含多个{label}，必须全部列出。{hint_str}\n\n"
                f'返回格式：{{"items": [{{"name": "实体名称"}}]}}\n\n'
                f"文档证据：\n{source}"
            )
        max_tokens = int(self._get_config("llm_graph_identify_max_tokens", 4096))
        async with self._llm_gate:
            try:
                # allow_partial: a truncated entity list is still a usable
                # candidate set (names parsed from the salvageable prefix);
                # failing the whole job over the tail of a long list is worse
                # than extracting the entities it did produce.
                result_text = await self.llm._chat(
                    prompt, system=system, model=model, temperature=0.0,
                    max_tokens=max_tokens, json_mode=True,
                    allow_partial=True,
                )
            except LLMTransientError:
                self._llm_gate.on_failure()
                raise
        # 回归背景：识别轻调用成功后也计量 on_success（与 on_failure 对称），
        # 避免门收缩后恢复迟钝；锁外调用保障安全。
        self._llm_gate.on_success()
        data: dict[str, Any] = {}
        candidates: list[Any] = []
        try:
            data = SchemaValidator.parse_llm_json(result_text)
            candidates = data.get("items") or data.get("entities") or data.get("names") or []
        except ValueError:
            pass
        if not candidates and result_text:
            # Truncated output can (a) raise, or (b) parse into a stray inner
            # object while the items array itself was cut off. Either way,
            # name strings survive truncation — salvage them by pattern.
            # The trailing name may lack its closing quote (cut mid-value),
            # so the closing quote is optional; a clipped last name is still
            # worth extracting and downstream gates filter junk anyway.
            salvaged = re.findall(r'"name"\s*:\s*"([^"]+)"?', result_text)
            if salvaged:
                logger.warning(
                    "entity identification output truncated/unparseable; "
                    "salvaged %d names by pattern",
                    len(salvaged),
                )
                candidates = [{"name": name} for name in salvaged]
        names: list[str] = []
        for candidate in candidates if isinstance(candidates, list) else []:
            if isinstance(candidate, dict):
                name = str(candidate.get("name") or candidate.get("value") or "").strip()
            else:
                name = str(candidate).strip()
            if name:
                names.append(name)
        dedup = list(dict.fromkeys(names))
        if not dedup:
            raise RuntimeError("LLM 实体识别结果为空（不降级，请检查文档与提示词）")
        return [{"name": name} for name in dedup]

    async def _extract_entity(
        self,
        retriever: EvidenceRetriever,
        spec: dict[str, Any],
        item_key: str,
        entity: dict[str, str],
        model: str,
        prop_ids: list[str],
        prop_labels: list[str],
        section_ids: list[str],
        section_labels: list[str],
        top_k: int,
        expansions: dict[str, str] | None = None,
        doc_layout: str = "single_entity_focus",
    ) -> dict[str, Any]:
        """Extract one full record for a single entity value."""
        name = entity["name"]
        name_key = re.sub(r"\s+", "", name)
        expansions = expansions or {}
        properties = spec.get("properties") or []
        catalog = spec.get("catalog") or []

        # Check for section-scoped chunks (e.g. heading containing entity name)
        scoped_chunks = [
            c for c in getattr(retriever, "_chunks", [])
            if name_key in re.sub(r"\s+", "", str(c.get("section_title") or ""))
        ]
        has_dedicated_section = len(scoped_chunks) >= 1
        active_retriever = EvidenceRetriever(scoped_chunks) if has_dedicated_section else retriever

        fields: list[FieldQuery] = []
        for index, item in enumerate(properties):
            # The item_key field is the entity identity, already known from
            # identification; do not spend an LLM slot (or its tokens) on it.
            if str(item.get("id") or prop_ids[index]) == item_key:
                continue
            base = self._field_query(item, prop_ids[index], prop_labels[index], "property",
                                     expansions.get(prop_labels[index], ""))
            fields.append(
                FieldQuery(prop_ids[index], prop_labels[index], "property", f"{name} {base.query}")
            )
        for index, item in enumerate(catalog):
            base = self._field_query(item, section_ids[index], section_labels[index], "content",
                                     expansions.get(section_labels[index], ""))
            fields.append(
                FieldQuery(section_ids[index], section_labels[index], "content", f"{name} {base.query}")
            )
        content_top_k = min(6, max(3, self.settings.llm_retrieval_top_k + 2))
        evidence = {}
        for field in fields:
            field_top_k = content_top_k if field.kind == "content" else top_k
            evidence[field.field_id] = active_retriever.retrieve(field, field_top_k)

        # Entity-scoped evidence filter: keep only fields whose evidence
        # mentions the entity (whitespace-insensitive). Everything else would
        # be answered with an empty string anyway, so skipping them cuts the
        # per-entity call count from ceil(fields/group) to ceil(relevant/group).
        if self.settings.llm_entity_evidence_filter:
            kept: list[FieldQuery] = []
            for field in fields:
                field_terms = [t for t in _terms(field.query) if t != name and t not in name]
                label_key = re.sub(r"\s+", "", field.label)
                matches = []
                for chunk in (evidence.get(field.field_id) or []):
                    c_text = re.sub(r"\s+", "", f"{chunk.section_title or ''}{chunk.content or ''}")
                    if name_key in c_text or (has_dedicated_section and (not field_terms or any(t in c_text for t in field_terms))):
                        if not field_terms or (label_key and label_key in c_text) or any(t in c_text for t in field_terms) or has_dedicated_section:
                            matches.append(chunk)
                if matches:
                    kept.append(field)
            evidence = {field.field_id: evidence[field.field_id] for field in kept}

            # Pre-gate: compute evidence coverage against template-declared items
            has_item_key_prop = any(str(p.get("id")) == item_key for p in properties)
            kept_props = sum(1 for f in kept if f.kind == "property") + (1 if has_item_key_prop else 0)
            kept_sections = sum(1 for f in kept if f.kind == "content")
            rates: list[float] = []
            if prop_ids:
                rates.append(kept_props / len(prop_ids))
            if section_ids:
                rates.append(kept_sections / len(section_ids))
            evidence_coverage = round(sum(rates) / len(rates), 3) if rates else (len(kept) / max(1, len(fields)))

            group_fields_cfg = max(1, int(self._get_config("llm_retrieval_group_fields", 4)))
            logger.debug(
                "entity evidence fields name=%s kept=%d/%d coverage=%.2f groups=%d",
                name, len(kept), len(fields), evidence_coverage,
                -(-len(kept) // group_fields_cfg),
            )

            configured_min_cov = float(self._get_config("llm_min_evidence_coverage", 0.6))
            # If entity has its own dedicated section in catalog, adaptively relax coverage threshold
            min_evidence_coverage = max(0.25, configured_min_cov * 0.5) if has_dedicated_section else configured_min_cov
            if min_evidence_coverage > 0 and evidence_coverage < min_evidence_coverage:
                logger.info(
                    "entity evidence coverage below threshold name=%s coverage=%.2f < %.2f (kept=%d/%d), skipping LLM extraction",
                    name, evidence_coverage, min_evidence_coverage, len(kept), len(fields),
                )
                return None

            fields = kept

        group_size = max(1, int(self._get_config("llm_retrieval_group_fields", 4)))
        field_groups = [
            fields[index : index + group_size] for index in range(0, len(fields), group_size)
        ]
        results = await self._gather_or_raise([
            self._extract_field_group(
                group, evidence, spec, properties, catalog,
                prop_ids, section_ids, model,
            )
            for group in field_groups
        ])
        parsed = self._merge_knowledge(results, section_ids, prop_ids)
        # The identity property is known without an LLM call; backfill it so
        # the persisted record stays exactly as complete as before.
        if any(str(p.get("id")) == item_key for p in properties):
            parsed.setdefault("properties", {})[item_key] = name
        parsed["item_key_value"] = name
        return parsed

    def _retrieval_chunks(self, doc_id: str, fallback_text: str) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT content, page_no, section_title, chunk_index, "
                "CASE WHEN substr(content,1,7) = '[TABLE]' THEN "
                "json_extract(metadata_json, '$.section_title') END AS table_section, "
                "json_extract(metadata_json, '$.source_page_offsets') AS source_page_offsets FROM extraction_chunks "
                "WHERE doc_id = ? ORDER BY chunk_index",
                (doc_id,),
            ).fetchall()
            if not rows and conn.execute("SELECT 1 FROM chunks WHERE doc_id = ? LIMIT 1", (doc_id,)).fetchone():
                raise ValueError("文档没有可用于抽取的切片")
        if rows:
            chunks = []
            for row in rows:
                chunk = dict(row)
                if not chunk.get("table_section"):
                    chunk.pop("table_section", None)
                offsets = chunk.pop("source_page_offsets", None)
                if offsets:
                    chunk["source_page_offsets"] = json.loads(offsets)
                chunks.append(chunk)
            return chunks
        # Direct service calls normally have chunks, but retain a safe fallback
        # that is still retrieval-based rather than sending the whole text.
        return [
            {
                "content": segment,
                "page_no": 0,
                "section_title": "",
                "chunk_index": index,
            }
            for index, segment in enumerate(self._split_text(fallback_text))
        ]

    @staticmethod
    def _field_query(
        item: dict[str, Any], field_id: str, label: str, kind: str, extra: str = ""
    ) -> FieldQuery:
        query_parts = [
            label,
            field_id,
            str(item.get("description") or ""),
            str(item.get("constraint") or ""),
            str(item.get("example_value") or ""),
            extra,
        ]
        return FieldQuery(
            field_id=field_id,
            label=label,
            kind=kind,
            query=" ".join(part for part in query_parts if part),
        )

    async def _expanded_queries(
        self, template_id: str | None, labels: list[str]
    ) -> dict[str, str]:
        """One batched light-model call expanding every field label into
        synonym retrieval terms (检查 ↔ 检验 ↔ 实验室). Cached per template;
        any failure returns {} and retrieval keeps label-only queries."""
        if not template_id or not labels:
            return {}
        cached = self._expansion_cache.get(template_id)
        if cached is not None:
            return cached
        model = self.llm.light_model()
        if not model:
            return {}
        listing = "\n".join(f"{index}. {label}" for index, label in enumerate(labels, start=1))
        prompt = (
            "字段标签列表：\n"
            f"{listing}\n\n"
            "为每个标签生成 2-3 个中文医学同义/近义检索词（空格分隔），"
            "用于在文档中检索对应内容。\n"
            '返回格式：{"expansions": {"标签": "同义词1 同义词2"}}\n'
            "只返回 JSON 对象，键必须与标签原文完全一致。"
        )
        try:
            result_text = await asyncio.wait_for(
                self.llm._chat(
                    prompt,
                    system="你是医学检索词扩展助手。只输出 JSON。",
                    model=model, temperature=0.0, max_tokens=1024, json_mode=True,
                ),
                timeout=30,
            )
            data = json.loads(self.llm._extract_json(result_text))
            items = data.get("expansions") if isinstance(data, dict) else None
            if not isinstance(items, dict):
                return {}
            expansions: dict[str, str] = {}
            for label in labels:
                value = items.get(label)
                if isinstance(value, list):
                    value = " ".join(str(v) for v in value)
                value = str(value or "").strip()
                if value:
                    expansions[label] = value
            self._expansion_cache[template_id] = expansions
            logger.info(
                "query expansion template=%s labels=%d expanded=%d model=%s",
                template_id, len(labels), len(expansions), model,
            )
            return expansions
        except Exception as exc:
            logger.warning("query expansion skipped (keeping label-only queries): %s", exc)
            return {}

    async def _llm_document_meta(
        self,
        text: str,
        template_payload: dict[str, Any],
        doc_schema: dict[str, Any],
        model: str,
    ) -> dict[str, Any]:
        """Extract document-level metadata in one call over the whole text."""
        system, prompt = self.prompt_service.build_document_meta_prompt(template_payload, text)
        validator = SchemaValidator(doc_schema)
        parsed: dict[str, Any] | None = None
        errors: list[dict[str, str]] = []
        for attempt in range(2):
            try:
                result_text = await self.llm._chat(
                    prompt, system=system, model=model, temperature=0.0,
                    max_tokens=self._get_config("llm_extract_max_tokens", 4096), json_mode=True, json_schema=doc_schema,
                )
                parsed = SchemaValidator.parse_llm_json(result_text)
            except LLMTransientError as exc:
                # Network/rate-limit failures: transport retries are
                # exhausted; shrink concurrency and fail fast (no repair).
                self._llm_gate.on_failure()
                raise RuntimeError(f"LLM 文档元信息抽取失败（不降级）: {exc}") from exc
            except LLMProviderError as exc:
                raise RuntimeError(f"LLM 文档元信息抽取失败（不降级）: {exc}") from exc
            except ValueError as exc:
                if attempt == 0:
                    logger.warning("document_meta JSON parse failed; retrying with a self-healing prompt (model=%s)", model)
                    prompt += "\n\n上一次响应不是合法 JSON 对象。请重新执行原任务，只输出完整、合法的 JSON 对象，不要输出解释、Markdown 或思考过程。"
                    continue
                raise RuntimeError(f"LLM 文档元信息抽取失败（不降级）: {exc}") from exc
            except Exception as exc:
                raise RuntimeError(f"LLM 文档元信息抽取失败（不降级）: {exc}") from exc
            parsed = self._filter_document_meta(parsed)
            errors = validator.validate(parsed)
            if not errors:
                self._llm_gate.on_success()
                break
            logger.warning("document_meta validation failed (attempt %s/2): %s", attempt + 1, errors[:5])
            prompt += "\n\n" + validator.repair_prompt(errors)
        if parsed is None:
            raise RuntimeError("LLM 文档元信息抽取返回空结果（不降级）")
        meta = parsed.get("document_meta") or {}
        return meta if isinstance(meta, dict) else {}

    @staticmethod
    def _filter_document_meta(parsed: dict[str, Any]) -> dict[str, Any]:
        """Keep only the document_meta key (providers may ignore strict
        schema constraints and emit extra keys)."""
        if not isinstance(parsed, dict):
            return parsed
        return {k: v for k, v in parsed.items() if k == "document_meta"}

    async def _llm_knowledge_segment(
        self, text: str, template_payload: dict[str, Any],
        prop_fields: dict[str, str], section_fields: dict[str, str],
        prop_ids: list[str], section_ids: list[str], model: str,
        compiled: dict[str, Any] | None = None,
        max_tokens_override: int | None = None,
    ) -> dict[str, Any]:
        system, prompt = self.prompt_service.build_knowledge_prompt(
            template_payload=template_payload,
            prop_fields=prop_fields,
            section_fields=section_fields,
            document_text=text,  # full text, no truncation (A1)
        )
        validator = SchemaValidator(compiled)
        budget = max_tokens_override or self._get_config("llm_extract_max_tokens", 4096)
        parsed: dict[str, Any] | None = None
        errors: list[dict[str, str]] = []
        for attempt in range(2):  # one self-healing retry on parse/schema errors
            try:
                result_text = await self.llm._chat(
                    prompt, system=system, model=model, temperature=0.0,
                    max_tokens=budget,
                    json_mode=True, json_schema=compiled,
                )
                parsed = SchemaValidator.parse_llm_json(result_text)
            except LLMTransientError as exc:
                # Network/rate-limit failures: transport retries are
                # exhausted; shrink concurrency and fail fast (no repair).
                self._llm_gate.on_failure()
                raise RuntimeError(f"LLM 知识抽取失败（不降级）: {exc}") from exc
            except LLMProviderError as exc:
                raise RuntimeError(f"LLM 知识抽取失败（不降级）: {exc}") from exc
            except LLMTruncationError as exc:
                # A bigger output budget cannot be fixed by the repair model
                # (same prompt, same budget) — let the caller split the scope.
                raise
            except ValueError as exc:
                if attempt == 0:
                    logger.warning("knowledge extract JSON parse failed; retrying with a self-healing prompt (model=%s)", model)
                    prompt += "\n\n上一次响应不是合法 JSON 对象。请重新执行原任务，只输出完整、合法的 JSON 对象，不要输出解释、Markdown 或思考过程。"
                    continue
                raise RuntimeError(f"LLM 知识抽取失败（不降级）: {exc}") from exc
            except Exception as exc:
                raise RuntimeError(f"LLM 知识抽取失败（不降级）: {exc}") from exc
            # Providers may ignore strict-schema constraints; keep only the
            # keys the template declares BEFORE validation, so extra model
            # output cannot fail the template.
            parsed = self._filter_to_declared(parsed, prop_ids, section_ids)
            errors = validator.validate(parsed)
            if not errors:
                self._llm_gate.on_success()
                break
            logger.warning(
                "knowledge extract validation failed (attempt %s/2): %s",
                attempt + 1, errors[:5],
            )
            prompt = prompt + "\n\n" + validator.repair_prompt(errors)

        if parsed is None:
            raise RuntimeError("LLM 知识抽取返回空结果（不降级，请检查提示词与模型输出）")
        if errors:
            # Validation still fails after the self-healing retry: fail the
            # task rather than persist data that does not match the template.
            detail = "; ".join(f"{e['path']}: {e['message']}" for e in errors[:5])
            raise RuntimeError(f"LLM 知识抽取结果校验失败（不降级）: {detail}")

        prop_values = parsed.get("properties") or {}
        content_values = parsed.get("content") or {}
        if not isinstance(prop_values, dict):
            prop_values = {}
        if not isinstance(content_values, dict):
            content_values = {}

        # Keep only declared keys; coerce to string; drop empty.
        clean_props = {pid: str(prop_values.get(pid, "")).strip() for pid in prop_ids}
        clean_props = {k: v for k, v in clean_props.items() if v}
        clean_content = {sid: str(content_values.get(sid, "")).strip() for sid in section_ids}
        clean_content = {k: v for k, v in clean_content.items() if v}
        return {"properties": clean_props, "content": clean_content}

    @staticmethod
    def _filter_to_declared(
        parsed: dict[str, Any], prop_ids: list[str], section_ids: list[str]
    ) -> dict[str, Any]:
        """Reduce model output to the keys declared by the template.

        Providers that ignore `additionalProperties: false` emit extra fields;
        stripping them before validation makes strict schemas and plain
        json_mode behave identically.
        """
        if not isinstance(parsed, dict):
            return parsed
        clean: dict[str, Any] = {}
        props = parsed.get("properties")
        content = parsed.get("content")
        if isinstance(props, dict):
            clean["properties"] = {pid: props[pid] for pid in prop_ids if pid in props}
        if isinstance(content, dict):
            clean["content"] = {sid: content[sid] for sid in section_ids if sid in content}
        return clean

    @staticmethod
    def _merge_knowledge(results: list[dict[str, Any]], section_ids: list[str], prop_ids: list[str]) -> dict[str, Any]:
        """Merge per-segment knowledge results (map-reduce combine step)."""
        merged_props: dict[str, str] = {}
        merged_content: dict[str, str] = {}
        for r in results:
            for k, v in r.get("properties", {}).items():
                merged_props.setdefault(k, v)
            for k, v in r.get("content", {}).items():
                if k in merged_content:
                    merged_content[k] += "\n" + v
                else:
                    merged_content[k] = v
        return {"properties": merged_props, "content": merged_content}
    def _knowledge_quality(
        self,
        spec: dict[str, Any],
        title: str,
        doc_title: str,
        props: dict[str, Any],
        content: dict[str, Any],
    ) -> tuple[float, list[str]]:
        """Score one knowledge item: average fill rate of template-declared
        properties and catalog sections, plus suspicion flags."""
        flags: list[str] = []
        properties = spec.get("properties") or []
        catalog = spec.get("catalog") or []
        prop_ids = [str(p.get("id") or "") for p in properties if p.get("id")]
        section_ids = [str(c.get("id") or "") for c in catalog if c.get("id")]
        rates: list[float] = []
        if prop_ids:
            rates.append(sum(1 for pid in prop_ids if str((props or {}).get(pid) or "").strip()) / len(prop_ids))
        if section_ids:
            rates.append(sum(1 for sid in section_ids if str((content or {}).get(sid) or "").strip()) / len(section_ids))
        score = round(sum(rates) / len(rates), 3) if rates else 1.0
        if score < 0.3:
            flags.append("low_fill")
        # A document-level record titled exactly like the source document is
        # usually a template without item_key falling back to whole-doc fill.
        item_key = str(spec.get("item_key") or "").strip()
        if not item_key and doc_title and str(title or "").strip() == str(doc_title).strip():
            flags.append("doc_level_fallback")
        for p in properties:
            if str(p.get("type") or "") != "select":
                continue
            if str(p.get("dictName") or "") == "YES_NOT_DICT":
                val = str((props or {}).get(str(p.get("id") or "")) or "").strip()
                if val and val not in ("是", "否"):
                    flags.append("select_out_of_dict")
                    break
        return score, flags

    def _build_evidence_aligner(self, doc_id: str) -> EvidenceAligner | None:
        """One aligner per document; None when grounding disabled or no chunks."""
        if not self.settings.llm_evidence_spans_enabled:
            return None
        try:
            chunks = self._retrieval_chunks(doc_id, "")
            if not any(str(c.get("content") or "").strip() for c in chunks):
                return None
            return EvidenceAligner(
                chunks, threshold=float(self.settings.llm_evidence_span_threshold)
            )
        except Exception as exc:
            logger.warning("evidence span alignment skipped doc=%s: %s", doc_id, exc)
            return None

    def _build_evidence_spans(
        self,
        doc_id: str,
        props: dict[str, str],
        aligner: EvidenceAligner | None = None,
    ) -> dict[str, Any]:
        """Ground each extracted property value into a source chunk char span.

        Stored as content_json.evidence_spans[pid] = {chunk_index, page_no,
        section_title, start, end, quote, score, status}; values that cannot
        be aligned (paraphrased by the model) are simply omitted — grounding
        is additive metadata and must never fail persistence.
        """
        if not self.settings.llm_evidence_spans_enabled or not props:
            return {}
        if aligner is None:
            aligner = self._build_evidence_aligner(doc_id)
        if aligner is None:
            return {}
        spans: dict[str, Any] = {}
        for pid, value in props.items():
            match = aligner.locate(value)
            if match is None:
                continue
            spans[pid] = {
                "chunk_index": match.chunk_index,
                "page_no": match.page_no,
                "section_title": match.section_title,
                "start": match.start,
                "end": match.end,
                "quote": match.quote,
                "score": match.score,
                "status": match.status,
            }
        grounded = len(spans)
        total = len([p for p in props.values() if str(p or "").strip()])
        if total:
            logger.info(
                "evidence grounding doc=%s %d/%d properties aligned",
                doc_id, grounded, total,
            )
        return spans

    def _partial_source_scope(self, conn, doc_id):
        row = conn.execute("SELECT parse_quality_json FROM documents WHERE id = ?", (doc_id,)).fetchone()
        quality = self.db.json_loads(row[0], {}) if row and row[0] else {}
        scope = quality.get("extraction_scope") or {}
        return scope if scope.get("mode") == "partial" else None

    def _persist_knowledge(
        self, doc_id: str, title: str, knowledge_type: str, template_id: str,
        spec: dict[str, Any], parsed: dict[str, Any],
    ) -> tuple[str, list[dict[str, Any]], list[tuple[str, str, str]]]:
        catalog = spec.get("catalog") or [{"id": "summary", "label": "summary"}]
        properties = spec.get("properties") or []
        section_ids = [str(item.get("id") or f"section_{i}") for i, item in enumerate(catalog)]
        section_labels = [str(item.get("label") or sid) for sid, item in zip(section_ids, catalog)]
        prop_ids = [str(p.get("id") or f"prop_{i}") for i, p in enumerate(properties)]
        prop_labels = [str(p.get("label") or pid) for pid, p in zip(prop_ids, properties)]

        clean_props = parsed.get("properties") or {}
        clean_content = parsed.get("content") or {}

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
        quality_score, quality_flags = self._knowledge_quality(
            spec, title, title, clean_props, clean_content
        )
        min_quality_score = float(self._get_config("llm_min_quality_score", 0.6))
        if min_quality_score > 0 and quality_score < min_quality_score:
            logger.info(
                "knowledge item quality score below threshold doc_id=%s title=%s score=%.2f < %.2f, skipping persistence",
                doc_id, title, quality_score, min_quality_score,
            )
            return None, [], []

        with self.db.connect() as conn:
            scope = self._partial_source_scope(conn, doc_id)
            content_json = {"properties": clean_props, "catalog": catalog, "content": clean_content}
            if scope:
                # A partial rerun can supersede only its own partial snapshot.
                # Keep previously extracted whole-document knowledge and other templates.
                content_json["extraction_scope"] = scope
                previous = conn.execute(
                    "SELECT id FROM knowledge_items WHERE doc_id=? AND template_id=? "
                    "AND json_extract(content_json, '$.extraction_scope.mode')='partial' "
                    "AND json_extract(content_json, '$.item_key') IS NULL", (doc_id, template_id),
                ).fetchall()
                for item in previous:
                    conn.execute("DELETE FROM knowledge_sections WHERE knowledge_id=?", (item["id"],))
                    conn.execute("DELETE FROM knowledge_items WHERE id=?", (item["id"],))
            else:
                conn.execute("DELETE FROM knowledge_items WHERE doc_id = ?", (doc_id,))
            if parsed.get("document_meta"):
                content_json["document_meta"] = parsed["document_meta"]
            evidence_spans = self._build_evidence_spans(doc_id, clean_props)
            if evidence_spans:
                content_json["evidence_spans"] = evidence_spans
            conn.execute(
                "INSERT INTO knowledge_items(id, doc_id, title, knowledge_type, template_id, content_json, "
                "status, quality_score, quality_flags, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (knowledge_id, doc_id, title, knowledge_type, template_id,
                 self.db.json_dumps(content_json),
                 "pending", quality_score, self.db.json_dumps(quality_flags),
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

    def _persist_knowledge_multi(
        self, doc_id: str, title: str, knowledge_type: str, template_id: str,
        spec: dict[str, Any], parsed: dict[str, Any],
    ) -> tuple[list[str], list[dict[str, Any]], list[tuple[str, str, str]]]:
        """Persist one knowledge item per entity, merging incrementally.

        Existing items with the same (doc_id, item_key value) are updated in
        place; new entities are inserted. Re-extraction never deletes items
        that are still present in the document.
        """
        catalog = spec.get("catalog") or [{"id": "summary", "label": "summary"}]
        properties = spec.get("properties") or []
        section_ids = [str(item.get("id") or f"section_{i}") for i, item in enumerate(catalog)]
        section_labels = [str(item.get("label") or sid) for sid, item in zip(section_ids, catalog)]
        prop_ids = [str(p.get("id") or f"prop_{i}") for i, p in enumerate(properties)]
        prop_labels = [str(p.get("label") or pid) for pid, p in zip(prop_ids, properties)]
        item_key = str(spec.get("item_key") or "").strip()
        document_meta = parsed.get("document_meta") or {}
        items = parsed.get("items") or []

        now = utc_now()
        item_ids: list[str] = []
        sections_out: list[dict[str, Any]] = []
        prop_records: list[tuple[str, str, str]] = []

        min_quality_score = float(self._get_config("llm_min_quality_score", 0.6))
        span_aligner = self._build_evidence_aligner(doc_id)
        with self.db.connect() as conn:
            scope = self._partial_source_scope(conn, doc_id)
            for item in items:
                clean_props = item.get("properties") or {}
                clean_content = item.get("content") or {}
                item_key_value = str(item.get("item_key_value") or "").strip()
                item_title = item_key_value or title
                quality_score, quality_flags = self._knowledge_quality(
                    spec, item_title, title, clean_props, clean_content
                )

                if min_quality_score > 0 and quality_score < min_quality_score:
                    logger.info(
                        "entity knowledge item quality score below threshold title=%s score=%.2f < %.2f, skipping persistence",
                        item_title, quality_score, min_quality_score,
                    )
                    continue

                content_json: dict[str, Any] = {
                    "properties": clean_props,
                    "catalog": catalog,
                    "content": clean_content,
                }
                if scope:
                    content_json["extraction_scope"] = scope
                if item_key_value:
                    content_json["item_key"] = item_key_value
                if document_meta:
                    content_json["document_meta"] = document_meta
                item_spans = self._build_evidence_spans(doc_id, clean_props, span_aligner)
                if item_spans:
                    content_json["evidence_spans"] = item_spans

                existing = None
                if item_key_value:
                    existing = conn.execute(
                        "SELECT id FROM knowledge_items WHERE doc_id = ? "
                        "AND template_id = ? AND json_extract(content_json, '$.item_key') = ? "
                        "AND coalesce(json_extract(content_json, '$.extraction_scope.mode'), 'full') = ?",
                        (doc_id, template_id, item_key_value, "partial" if scope else "full"),
                    ).fetchone()
                if existing:
                    knowledge_id = existing["id"]
                    # Re-extracted content must be re-reviewed before it can be
                    # synced to the business DB again.
                    conn.execute(
                        "UPDATE knowledge_items SET title = ?, content_json = ?, status = 'pending', "
                        "quality_score = ?, quality_flags = ?, updated_at = ? "
                        "WHERE id = ?",
                        (item_title, self.db.json_dumps(content_json),
                         quality_score, self.db.json_dumps(quality_flags), now, knowledge_id),
                    )
                    conn.execute(
                        "DELETE FROM knowledge_sections WHERE knowledge_id = ?", (knowledge_id,)
                    )
                else:
                    knowledge_id = f"knowledge_{uuid.uuid4().hex[:12]}"
                    conn.execute(
                        "INSERT INTO knowledge_items(id, doc_id, title, knowledge_type, template_id, content_json, "
                        "status, quality_score, quality_flags, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (knowledge_id, doc_id, item_title, knowledge_type,
                         template_id, self.db.json_dumps(content_json),
                         "pending", quality_score, self.db.json_dumps(quality_flags), now, now),
                    )

                for i, sid in enumerate(section_ids):
                    section_text = clean_content.get(sid, "")
                    if not section_text:
                        continue
                    section_id = f"section_{uuid.uuid4().hex[:12]}"
                    conn.execute(
                        "INSERT INTO knowledge_sections(id, knowledge_id, section_id, label, content, sort_no, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (section_id, knowledge_id, sid, section_labels[i],
                         section_text[: self.settings.chunk_size], i, now),
                    )
                    sections_out.append({
                        "id": section_id, "knowledge_id": knowledge_id, "section_id": sid,
                        "label": section_labels[i], "content": section_text[: self.settings.chunk_size],
                        "sort_no": i,
                    })

                prop_records.extend([
                    (pid, prop_labels[i], clean_props[pid])
                    for i, pid in enumerate(prop_ids)
                    if pid in clean_props
                ])
                item_ids.append(knowledge_id)

        return item_ids, sections_out, prop_records
