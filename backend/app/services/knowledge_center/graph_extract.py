"""GraphExtractionMixin：图谱 LLM 链路（识别→批量抽取→关系候选→验证→合并）。"""

import asyncio
import hashlib
import json
import logging
import re
import unicodedata
from contextvars import ContextVar
from copy import deepcopy
from functools import partial
from dataclasses import asdict
from typing import Any, Callable

from app.clients.llm_client import LLMProviderError, LLMTransientError
from app.services.evidence_retrieval_service_v2 import (
    EvidenceRetriever,
    FieldQuery,
    build_evidence_text,
)
from app.services.knowledge_center.normalization import (
    GRAPH_LABEL_ALIASES,
    expand_focus_disease_context,
    matches_focus_disease,
    normalize_focus_diseases,
    normalize_graph_output,
)
from app.templating import SchemaValidator, compile_graph_schema
from app.templating.v3_graph_schema import (
    DIFFERENTIAL_RELATION_CODE,
    basis_relation_codes,
    differential_relation_codes,
)
from app.services.knowledge_center.graph_plans import PLAN_CLASS, PlanSection, split_heading
from app.templating.graph_relation_properties import (
    relation_fields_for_edge,
    relation_property_schema,
    relation_template_key,
    valid_relation_property,
)

logger = logging.getLogger("zoe-cdss")

# 字典先行：相关性判断调用失败（或模型漏答某条）时的兜底——出现在这么多个切片以上的
# 字典词条默认保留，其余丢弃。
DICT_DEFAULT_KEEP_MENTIONS = 3

# 指南非正文区块（参考文献 / 致谢 / 编写组 / 利益冲突等）：全病种通用过滤，
# 避免文末几百条英文参考文献污染实体图谱并白白消耗 LLM Token。
_NON_BODY_SECTION_RE = re.compile(
    r"^(?:[\d一二三四五六七八九十\.、\s]*)"
    r"(?:参考文献|references|致谢|鸣谢|利益冲突|利益声明|作者贡献|"
    r"编写委员会|编写组|专家组成员|起草专家|通信作者|通讯作者|缩略语表?)"
    r"(?:\s|$|[:：])",
    re.IGNORECASE,
)
_REF_HEADER_IN_BODY_RE = re.compile(
    r"(?:^|\n)\s*(?:(?:参考文献|References)\s*(?:[\[［\(（]?\s*1\s*[\]］\)）]?|\n|$)"
    r"|(?:指南写作组|专家委员会|编写委员会|编写组成员|执笔专家)\s*[（(:：])",
    re.IGNORECASE,
)
_BIB_CITATION_MARKER_RE = re.compile(
    r"(?:\[\s*\d{1,3}\s*\]|［\s*J\s*］|\[J\]|［\s*OL\s*］|et\s+al\.|\bdoi\s*[:：]|"
    r"(?:19|20)\d{2}\s*[,，;；]\s*\d+\s*[（(]\s*\d+\s*[）)])",
    re.IGNORECASE,
)
_BIB_EXPLICIT_MARKER_RE = re.compile(
    r"(?:［\s*J\s*］|\[J\]|［\s*OL\s*］|et\s+al\.|\bdoi\s*[:：])",
    re.IGNORECASE,
)
_DIFFERENTIAL_CHUNK_RE = re.compile(
    r"(?:鉴别诊断|需与.{0,16}鉴别|应与.{0,16}鉴别|注意与.{0,16}鉴别|相鉴别|"
    r"鉴别要点|(?:首先|必须)?排除.{0,12}(?:疾病|可能)|differential\s+diagnosis)",
    re.IGNORECASE,
)
_DIFFERENTIAL_SECTION_TITLE_RE = re.compile(
    r"(?:鉴别诊断|鉴别要点|需鉴别的疾病|需要鉴别的疾病|鉴别疾病|拟表型|differential\s+diagnosis)",
    re.IGNORECASE,
)
_DECIMAL_HEADING_PREFIX_RE = re.compile(r"^(\d+(?:\.\d+)*)(?![\d.])")
_SURGICAL_COMP_QUOTE_RE = re.compile(
    r"(?:前降支撕裂|酒精泄[露漏]|注入部位不当|术后并发症|围术期并发症|操作相关并发症|"
    r"手术并发症|介入(?:治疗)?并发症|消融(?:术)?(?:相关)?并发症|穿刺部位血肿|支架内血栓)"
)
_GUIDELINE_CLASS = "CLINICAL_GUIDELINES"
_GUIDELINE_TITLE_PREFIX_RE = re.compile(r"^\d+[_\-\s]+")
_GUIDELINE_TITLE_JOURNAL_RE = re.compile(r"[_＿]\s*(?:中华[^_＿]+杂志|中国[^_＿]+杂志).*$")


def classify_chunk_roles(chunks: list[dict[str, Any]]) -> dict[str, set[int]]:
    """按章节编号树识别文档中的高风险语义角色切片（全病种通用）。

    - differential：鉴别诊断主节及其全部下级子节（例如「4.4 鉴别诊断」下的
      「4.4.6 药物因素」「4.4.7 淀粉样变」「4.4.8 法布雷病」…直到进入「4.5」或「5」）。
      这些切片只应用于抽取 DISEASE_HAS_DIFFERENTIAL，不得向主病种挂出他病的
      诊断依据、症状、并发症或致病诱因药。
    - surgical_comp：手术/介入/消融并发症小节或明确描述医源性操作并发症的切片，
      不得把手术操作并发症直接挂为疾病本身的并发症。
    """
    differential: set[int] = set()
    surgical_comp: set[int] = set()
    if not chunks:
        return {"differential": differential, "surgical_comp": surgical_comp}

    diff_decimal_prefix = ""  # e.g. "4.4."
    diff_cn_rank: float | None = None
    in_diff = False

    for idx, chunk in enumerate(chunks):
        sec = unicodedata.normalize("NFKC", str(chunk.get("section_title") or "")).strip()
        content = unicodedata.normalize("NFKC", str(chunk.get("content") or ""))

        if sec:
            dec_m = _DECIMAL_HEADING_PREFIX_RE.match(sec)
            dec_num = dec_m.group(1) if dec_m else ""
            rank, _ = split_heading(sec)

            if _DIFFERENTIAL_SECTION_TITLE_RE.search(sec):
                in_diff = True
                diff_decimal_prefix = f"{dec_num}." if dec_num else ""
                diff_cn_rank = rank if not dec_num else None
            elif in_diff:
                if diff_decimal_prefix:
                    if dec_num and not (dec_num + ".").startswith(diff_decimal_prefix):
                        in_diff = False
                        diff_decimal_prefix = ""
                    elif not dec_num and rank is not None and rank <= 2.0:
                        in_diff = False
                        diff_decimal_prefix = ""
                elif diff_cn_rank is not None:
                    if rank is not None and rank <= diff_cn_rank:
                        in_diff = False
                        diff_cn_rank = None
                else:
                    # 无编号单节标题进入鉴别诊断后，遇到新的非鉴别节标题即退出
                    in_diff = False

        if in_diff:
            differential.add(idx)

        if _SURGICAL_COMP_QUOTE_RE.search(content):
            surgical_comp.add(idx)

    return {"differential": differential, "surgical_comp": surgical_comp}


def _clean_guideline_title(title: str) -> str:
    cleaned = unicodedata.normalize("NFKC", str(title or "")).strip()
    cleaned = _GUIDELINE_TITLE_PREFIX_RE.sub("", cleaned)
    cleaned = _GUIDELINE_TITLE_JOURNAL_RE.sub("", cleaned)
    return cleaned.strip(" 《》")


def filter_non_body_chunks(
    chunks: list[dict[str, Any]], fallback_text: str = "",
) -> tuple[list[dict[str, Any]], str]:
    """剔除临床指南中的参考文献、致谢、编写组等非正文切片。

    - 若所有切片都命中过滤（例如极短测试样例），保留原样以防误清空；
    - 检测到正文内出现独立「参考文献」起头时，保留该起头前的正文并截断后续文献列表；
    - 对文档后半段出现高密度英文期刊引文（[J]/et al./年份卷期 + 高 ASCII 占比）的切片一并剔除。
    """
    if not chunks:
        return chunks, fallback_text
    total = len(chunks)
    kept: list[dict[str, Any]] = []
    in_references = False
    dropped = 0
    for idx, chunk in enumerate(chunks):
        section = str(chunk.get("section_title") or "").strip()
        content = str(chunk.get("content") or "")
        if _NON_BODY_SECTION_RE.match(section):
            if re.search(r"参考文献|references", section, re.IGNORECASE):
                in_references = True
            dropped += 1
            continue
        if in_references:
            dropped += 1
            continue
        ref_match = _REF_HEADER_IN_BODY_RE.search(content)
        if ref_match is not None:
            in_references = True
            prefix = content[: ref_match.start()].strip()
            if len(prefix) >= 30:
                kept.append({**chunk, "content": prefix})
            else:
                dropped += 1
            continue
        # 兜底检测（PDF 解析丢掉「参考文献」标题行时）：文档后半段的高密度引文块
        if idx >= total // 2 and len(content) >= 60:
            non_ws = re.sub(r"\s+", "", content)
            ascii_ratio = sum(1 for ch in non_ws if ch.isascii() and ch.isalpha()) / max(1, len(non_ws))
            if (
                ascii_ratio >= 0.40
                and _BIB_EXPLICIT_MARKER_RE.search(content)
                and len(_BIB_CITATION_MARKER_RE.findall(content)) >= 2
            ):
                dropped += 1
                continue
        kept.append(chunk)
    if not kept:
        return chunks, fallback_text
    if dropped:
        logger.info("non-body chunk filter: dropped %d/%d bibliography/meta chunk(s)", dropped, total)
        body_text = "\n\n".join(str(c.get("content") or "") for c in kept)
        return kept, body_text
    return chunks, fallback_text


class GraphExtractionMixin:
    async def _extract_template_bundles(self, chunks, payload, classes, relations, model, focus, progress):
        """Direct schema extraction for non-disease and custom templates."""
        from app.services.knowledge_center.graph_semantic_extract import build_clinical_bundles
        from app.services.evidence_aligner import EvidenceAligner

        labels = {c.get("classCode") or c.get("class_code") or c.get("code") or c.get("label")
                  for c in classes}
        triples = {(r.get("sourceClassCode") or r.get("source_class_code"),
                    r.get("relationCode") or r.get("relation_code") or r.get("code"),
                    r.get("targetClassCode") or r.get("target_class_code")) for r in relations}
        budget = max(1400, int(self._get_config("graph_semantic_bundle_chars", 4200) or 4200))
        limit = max(1, min(int(self._get_config("llm_extract_max_concurrency", 4) or 4), 4))
        bundles = build_clinical_bundles(chunks, max_chars=budget)
        focus_text = "仅提取与下列对象直接相关的内容：" + "、".join(focus) if focus else ""
        completed = 0

        async def extract(bundle):
            nonlocal completed
            async with self._llm_gate:
                result = await self._llm_graph_segment(
                    f"{focus_text}\n仅使用模板声明的类型，实体名称和关系引文必须直接来自正文。\n{bundle.text}",
                    payload, classes, relations, model,
                )
            completed += 1
            if progress:
                progress(f"template extraction ({completed}/{len(bundles)})", 20 + 58 * completed // len(bundles))
            aligner = EvidenceAligner([{"content": part.split("】\n", 1)[-1]}
                                       for part in bundle.text.split("\n\n【章节：")])
            nodes, names = [], {}
            for node in result.get("nodes") or []:
                label, name = node.get("label"), str(node.get("name") or "").strip()
                if label not in labels or not name:
                    continue
                m = aligner.locate(name)
                if m and m.status in {"exact", "exact_ws"}:
                    nodes.append({**node, "name": name})
                    names.setdefault(name, set()).add(label)
            edges = []
            for rel in result.get("relationships") or []:
                left, right = names.get(rel.get("start")), names.get(rel.get("end"))
                if not left or not right or len(left) != 1 or len(right) != 1:
                    continue
                if (next(iter(left)), rel.get("type"), next(iter(right))) not in triples:
                    continue
                match = aligner.locate(str(rel.get("evidence") or ""))
                if match and match.status in {"exact", "exact_ws", "citation"}:
                    edges.append({**rel, "evidence": match.quote})
            return {"nodes": nodes, "relationships": edges}

        parts = await self._gather_bounded([extract(b) for b in bundles], limit)
        for part in parts:
            if isinstance(part, BaseException):
                raise part
        merged = self._merge_graph(parts)
        merged["_standalone_template"] = not relations
        merged["_entity_info_cache"] = {
            n["label"] + "\0" + n["name"]: {"evidence": n["name"]} for n in merged["nodes"]
        }
        return merged

    def _graph_cache_strategy(
        self,
        payload: dict[str, Any],
        focus_diseases: list[str] | None = None,
    ) -> str:
        """Graph-side cache strategy, incl. post-closure template fingerprint.

        指纹取**闭包后** payload：模板本体或闭包引用的类/关系（其他模板的
        出边定义）任一变化都会改变闭包结果，进而击穿缓存。
        g-v6: 关系属性参与抽取与校验。
        """
        base = (
            f"g-v17:tpl={self._payload_fingerprint(payload)}:"
            f"bundle={self._get_config('graph_semantic_bundle_chars', 4200)}:"
            f"merge={1 if self._get_config('graph_auto_merge_enabled', True) else 0}:"
            f"minq={self._get_config('graph_min_node_quality', 0.6)}:"
            f"rej={self._get_config('graph_reject_node_quality', 0.3)}:"
            f"relq={self._get_config('graph_min_relation_quality', 0.5)}:"
            f"cov={self._get_config('graph_min_evidence_coverage', 0.2)}:"
            f"budget={self._get_config('graph_candidate_budget', 0)}:"
            f"seg={self._get_config('graph_section_candidate_limit', 0)}:"
            f"batch={self._get_config('llm_graph_batch_size', 4)}:"
            f"mode={self._get_config('llm_entity_identify_mode', 'auto')}:"
            f"relcand={self._get_config('graph_relation_candidates_enabled', True)}:"
            f"relmax={self._get_config('graph_relation_candidate_max', 200)}:"
            f"bq={self._get_config('graph_basis_candidate_quota', 40)}:"
            f"strategy={self._get_config('graph_identify_strategy', 'dictionary')}:"
            f"semmodel={self._get_config('graph_semantic_model', '')}:"
            f"judge={self._get_config('graph_identify_judge_batch', 40)}:"
            f"dict={self._dictionary_signature()}"
        )
        clean_focus = sorted(normalize_focus_diseases(focus_diseases))
        if clean_focus:
            focus_sig = hashlib.md5(
                json.dumps(clean_focus, ensure_ascii=False).encode("utf-8")
            ).hexdigest()[:12]
            return f"{base}:focus-v3={focus_sig}"
        return base

    async def _extract_graph_with_llm(
        self, doc_id: str, title: str, text: str, payload: dict[str, Any],
        graph_template_id: str, content_hash: str, model: str,
        progress: Callable[..., None] | None = None,
        pack_categories: list[str] | None = None,
        focus_diseases: list[str] | None = None,
        candidate_job_id: str = "",
        defer_conflict_resolve: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """LLM graph extraction with cache + optional long-doc map-reduce."""
        clean_focus = normalize_focus_diseases(focus_diseases)
        # 图类型闭包：单类模板的关系模板引用了大量未声明的类，端点不存在时
        # 关系恒产出 0 个候选，节点也拿不到关系分。抽之前按关系定义补类。
        payload = self._expand_graph_template_closure(payload)
        # Strategy in the cache key: tuning gates, budgets, and the template
        # fingerprint all invalidate cached results (see _graph_cache_strategy).
        strategy = self._graph_cache_strategy(payload, focus_diseases=clean_focus or None)
        cache_key = self._cache_key("g", doc_id, graph_template_id, model, f"{content_hash}:{strategy}")
        parsed = self._cache_get(cache_key)
        if parsed is None:
            parsed = await self._llm_extract_graph(
                doc_id, text, payload, model, progress=progress,
                focus_diseases=clean_focus or None,
                title=title, pack_categories=pack_categories,
            )
            self._cache_put(cache_key, parsed)
        # Attach identification evidence/section/confidence to merged nodes so
        # persistence can record provenance. 缓存命中时从 parsed 内恢复（类级
        # _graph_entity_info 会被后续文档覆盖），未命中走实时识别结果。
        # 回归 2026-11：缓存对象是类级缓存的同一引用，直接 pop 会就地
        # 污染缓存——同进程二次重抽时 _entity_info_cache 已被拿走，识别
        # 证据全部丢失。深拷贝后再处理，缓存原样保留。
        # Persistence canonicalizes nested objects in-place. Never leak a
        # verification decision into an extraction cache or another run.
        parsed = deepcopy(parsed)
        # Apply the same source check on fresh and cached model output.
        from app.services.knowledge_center.graph_semantic_extract import recover_exam_alternative

        await asyncio.to_thread(recover_exam_alternative, parsed, self.db,
                                lambda: self._retrieval_chunks(doc_id, text))
        verifier = str(self._get_config("graph_claim_review_model", "") or "").strip()
        for edge in parsed.get("relationships") or []:
            if not isinstance(edge, dict):
                continue
            for claim in (edge, *(edge.get("other_claims") or [])):
                if isinstance(claim, dict):
                    claim.pop("_verification", None)
        if verifier and parsed.get("relationships"):
            from app.services.clinical_verifier import verify_claims

            if progress:
                progress("verifying clinical claims", 86)
            chunks = await asyncio.to_thread(self._retrieval_chunks, doc_id, text)
            await verify_claims(self, parsed, chunks, verifier)
        cached_info = parsed.get("_entity_info_cache")
        entity_info: dict[tuple[str, str], dict[str, Any]] = {}
        if isinstance(cached_info, dict):
            for key, value in cached_info.items():
                # 键格式 "label\u0000name"（_llm_extract_graph 快照）
                label, sep, name = str(key).partition("\u0000")
                if sep and isinstance(value, dict):
                    entity_info[(label, name)] = value
        else:
            for node in parsed.get("nodes") or []:
                label = str(node.get("label", "")).strip()
                name = str(node.get("name", "")).strip()
                info = self._graph_entity_info.get((label, name)) or self._graph_entity_info.get(
                    (label, re.sub(r"\s+", "", name))
                )
                if info:
                    entity_info[(label, name)] = info
        # 文档全文供 AC 字典匹配（正文出现频次 = 匹配置信证据）。
        try:
            parsed["_document_text"], _doc_title = self._document_text(doc_id)
        except Exception:
            parsed["_document_text"] = ""
        if progress:
            progress("saving graph results", 88)
        # 落库是同步的 CPU+SQLite 工作，大文档（95 切片 / 数百节点）一次要跑几十秒。
        # 直接在事件循环里调用会把心跳协程饿死：updated_at 超过 90s 不刷新，读路径上的
        # 陈旧任务清扫就会把这个还活着的任务判成"进程可能已重启"并置 failed——
        # 实测成人 HCM 2023 在 80% 处被误杀，LLM 调用全部白跑。丢进线程池，
        # 事件循环得以继续调度心跳。_persist_graph 自己建连接、自己管事务，线程安全。
        persist = partial(
            self._persist_graph,
            doc_id,
            parsed,
            payload.get("node_classes", []),
            payload.get("relation_templates", []),
            entity_info=entity_info,
            pack_categories=pack_categories,
        )
        if clean_focus and not parsed.get("nodes"):
            nodes, relations = [], []
        else:
            nodes, relations = await asyncio.get_running_loop().run_in_executor(None, persist)
        if (
            not defer_conflict_resolve
            and bool(self._get_config("graph_auto_resolve_conflicts", True))
            and nodes
        ):
            touched_ids = [
                str(n["id"]) for n in nodes
                if n.get("id") and n.get("status") != "rejected"
            ]
            if touched_ids:
                try:
                    if progress:
                        progress("resolving multi-doc property conflicts", 93)
                    await self.resolve_graph_conflicts(node_ids=touched_ids)
                except Exception as exc:
                    logger.warning("graph conflict auto-resolve skipped for doc=%s: %s", doc_id, exc)
        try:
            from app.services.dict_candidates import collect_document

            candidate_nodes = (parsed.get("_dictionary_entities") or []) + (parsed.get("_detached_entities") or [])
            await asyncio.to_thread(collect_document, self.db, doc_id, nodes=candidate_nodes,
                                    job_id=candidate_job_id, categories=set(pack_categories or []))
        except Exception:
            logger.exception("Dictionary candidate collection failed for document %s", doc_id)
        return nodes, relations

    async def _llm_extract_graph(
        self, doc_id: str, text: str, payload: dict[str, Any], model: str,
        progress: Callable[..., None] | None = None,
        focus_diseases: list[str] | None = None,
        title: str = "",
        pack_categories: list[str] | None = None,
    ) -> dict[str, Any]:
        """Retrieval-first graph extraction with batching and relation pruning.

        Identifies candidate entities across node classes in parallel segments,
        filters candidates against evidence presence, and extracts entities in
        small batches (3-5 entities per LLM call) with pruned relation templates.
        """
        clean_focus = normalize_focus_diseases(focus_diseases)
        focus_ctx = (
            expand_focus_disease_context(getattr(self, "db", None), clean_focus, strict=True)
            if clean_focus
            else None
        )
        node_classes = payload.get("node_classes") or payload.get("nodeClasses") or []
        relation_templates = payload.get("relation_templates") or payload.get("relationTemplates") or []
        chunks = self._retrieval_chunks(doc_id, text)
        chunks, text = filter_non_body_chunks(chunks, text)
        strategy = str(self._get_config("graph_identify_strategy", "dictionary")).strip().lower()
        if strategy == "semantic":
            from app.services.knowledge_center.graph_semantic_extract import extract_graph_semantic_facts

            # The clinical IR has a Disease root and a fixed relationship
            # vocabulary. Other schemas must use their own fields and prompts.
            if node_classes and (not relation_templates or payload.get("prompt_config") or not any(
                (r.get("sourceClassCode") == "Disease" and
                 (str(r.get("relationCode") or "").startswith(("DISEASE_HAS_", "RECOMMEND_"))
                  or r.get("relationCode") in {"HAS_SYMPTOM", "ALIAS_IS"})) for r in relation_templates
            )):
                return await self._extract_template_bundles(
                    chunks, payload, node_classes, relation_templates, model, clean_focus, progress,
                )
            return await extract_graph_semantic_facts(
                self,
                doc_id=doc_id,
                title=title,
                chunks=chunks,
                payload=payload,
                model=model,
                focus_diseases=clean_focus or None,
                pack_categories=pack_categories,
                progress=progress,
            )
        layout_info = self._detect_document_layout(chunks, text)
        doc_layout = layout_info.get("layout", "single_entity_focus")
        retriever = EvidenceRetriever(chunks)

        plan_context: dict[str, Any] = {}
        if str(self._get_config("graph_identify_strategy", "dictionary")).strip().lower() == "dictionary":
            if progress:
                progress("scanning dictionary terms", 12)
            entities = await self._identify_entities_from_dictionary(
                doc_id, title, text, node_classes, model, chunks,
                pack_categories=pack_categories, focus_diseases=clean_focus or None,
                progress=progress, plan_context=plan_context,
            )
        else:
            entities = await self._identify_graph_entities(
                text, node_classes, model, doc_layout=doc_layout, focus_diseases=clean_focus or None
            )
        dictionary_entities = [
            item for item in entities if item.get("candidate_category")
        ]
        entities = [item for item in entities if not item.get("candidate_category")]
        # Resume support: entities already persisted for this doc (pending or
        # reviewed) are skipped, so a retry only re-runs failed segments.
        # 聚焦病种模式不跳过既有实体：同一综合指南按病种 B 再抽时，共享症状/检验
        # 节点虽已在病种 A 落库，仍需参与病种 B 的批次与关系候选构建。
        if not clean_focus:
            existing = self._existing_graph_entities(doc_id)
            todo = [e for e in entities if (e["label"], e["name"]) not in existing]
            skipped_existing = len(entities) - len(todo)
            if skipped_existing:
                logger.info(
                    "graph resume doc=%s skipped %d already-persisted entities",
                    doc_id, skipped_existing,
                )
            entities = todo

        # Evidence-scored candidate selection: dedup + mention scoring replace
        # the old order-based head truncation, then the pre-gates drop
        # candidates with no evidence presence / insufficient coverage.
        entities = self._score_graph_candidates(entities, chunks)
        # 同义 surface form 归并（STEMI↔急性ST段抬高型心肌梗死 这类缩写/全称
        # 混用）：合并在批量抽取**之前**，重复节点与重复边从根上不会产生。
        if focus_ctx is not None:
            entities = await self._merge_synonym_entities(doc_id, entities, model, focus_ctx=focus_ctx)
        else:
            entities = await self._merge_synonym_entities(doc_id, entities, model)
        # Evidence-coverage pre-gate: the entity's own evidence must back the
        # class's expected properties (mirrors the knowledge-side rule, which
        # counts fields whose evidence mentions the entity).
        #
        # 曾经的实现拿**属性中文名**去正文里找字面匹配（hits = 属性名出现在证据里的个数），
        # 那是词面巧合而不是证据强度：疾病类的属性名是「诊断依据 / ICD10诊断编码 /
        # 年龄低限制」，正文永远不会这么写 → 疾病候选覆盖率恒为 0 被误杀；而药品/并发症
        # 的属性名含泛化词「名称」，正文凡出现"名称"二字就算命中 → 无关节点反而放行。
        prop_names_map = self._class_expected_prop_names(node_classes)
        for entity in entities:
            label = str(entity.get("label", ""))
            expected_names = prop_names_map.get(label) or []
            if not expected_names:
                continue
            info = self._graph_entity_info.get(
                (label, re.sub(r"\s+", "", str(entity.get("name", ""))))
            )
            if not info or "coverage" in info:
                continue
            info["coverage"] = self._entity_evidence_coverage(
                retriever, label, str(entity.get("name", "")), expected_names
            )
        kept_entities = []
        for entity in entities:
            name = entity["name"]
            info = self._graph_entity_info.get(
                (str(entity.get("label", "")), re.sub(r"\s+", "", name)), entity
            )
            if int(info.get("mentions", 0)) <= 0 and not info.get("evidence"):
                logger.debug("graph candidate skipped (no evidence presence): %s", name)
                continue
            coverage = info.get("coverage")
            if coverage is not None and coverage < float(self._get_config("graph_min_evidence_coverage", 0.2)):
                logger.info(
                    "graph candidate skipped (evidence coverage %.2f below gate): %s",
                    coverage, name,
                )
                continue
            kept_entities.append(entity)
        if kept_entities:
            entities = kept_entities

        logger.info(
            "graph entity identification doc=%s classes=%s entities=%d",
            doc_id, len(node_classes), len(entities),
        )
        if progress:
            progress(f"graph entity identification completed ({len(entities)} items)", 20)

        total = len(entities)
        if clean_focus and not total:
            return {"nodes": [], "relationships": [], "_entity_info_cache": {},
                    "_dictionary_entities": dictionary_entities}
        done = 0
        failed_entities = 0
        batch_size = max(1, int(self._get_config("llm_graph_batch_size", 4)))
        # Token-budget packing (LightRAG-style): fixed-N batches put 4
        # long-evidence entities into one prompt and blow the output budget
        # (finish=length → whole batch lost, measured 267/356 failures).
        # Pack by estimated evidence length instead: each entity's evidence
        # contributes ~retrieval chars; cap keeps prompts under budget while
        # still merging short entities up to batch_size.
        batch_char_budget = max(
            2000,
            int(self.settings.llm_retrieval_max_context_chars)  # per-call input budget
            // 2,  # evidence ≈ half the prompt; the rest is template+focus
        )
        batches: list[list[dict[str, str]]] = []
        current: list[dict[str, str]] = []
        current_chars = 0

        def entity_weight(e: dict[str, str]) -> int:
            # Rough proxy: name + label + query; real evidence is retrieved
            # per-entity inside the call, top_k=6 × ~700 chars ≈ name×N.
            # Using the query length keeps packing deterministic without
            # pre-retrieval cost.
            return 1600 + 60 * max(1, len(str(e.get("name", ""))))

        for entity in entities:
            w = entity_weight(entity)
            if current and (
                len(current) >= batch_size or current_chars + w > batch_char_budget
            ):
                batches.append(current)
                current, current_chars = [], 0
            current.append(entity)
            current_chars += w
        if current:
            batches.append(current)

        async def extract_batch(
            batch: list[dict[str, str]], depth: int = 0
        ) -> dict[str, Any] | None:
            """One batch; on failure halve and retry each half (LightRAG-style).

            A 4-entity batch failing wholesale wastes 4 entities' worth of
            latency; halving localises the failure to the offending entity
            (truncation-prone long evidence) and rescues the rest. Single
            entities that still fail are genuinely bad and stay skipped.
            """
            nonlocal done, failed_entities
            try:
                result = await self._extract_graph_entities_batch(
                    retriever, payload, node_classes, relation_templates, batch, model,
                    focus_diseases=clean_focus or None,
                )
            except Exception as exc:
                if len(batch) > 1 and depth < 2:
                    mid = len(batch) // 2
                    logger.warning(
                        "graph batch failed (%d entities), halving and retrying: %s",
                        len(batch), str(exc)[:120],
                    )
                    left = await extract_batch(batch[:mid], depth + 1)
                    right = await extract_batch(batch[mid:], depth + 1)
                    done += len(batch)
                    if progress:
                        percent = 20 + int(50 * done / max(1, total))
                        progress(f"graph entities {min(done, total)}/{total}", percent)
                    if left is None and right is None:
                        return None
                    merged: dict[str, Any] = {"nodes": [], "relationships": []}
                    for part in (left, right):
                        if part:
                            merged["nodes"].extend(part.get("nodes") or [])
                            merged["relationships"].extend(
                                part.get("relationships") or []
                            )
                    return merged
                names = ", ".join(e.get("name", "") for e in batch)
                logger.warning(
                    "graph entity batch extraction failed names=[%s]: %s",
                    names, exc,
                )
                result = None
                failed_entities += len(batch)
            done += len(batch)
            if progress:
                percent = 20 + int(50 * done / max(1, total))
                first_name = batch[0].get("name", "") if batch else ""
                progress(f"graph entities {min(done, total)}/{total}: {first_name}等", percent)
            return result

        results = await self._gather_bounded(
            [extract_batch(batch) for batch in batches],
            self._get_config("llm_extract_max_concurrency", 8),
        )
        results = [result for result in results if result is not None]
        # 之前用 len(entities) - len(results) 统计，把"批次数"当成"实体数"，
        # 2 实体/批时会误报成一半失败。这里按真正失败的实体数计。
        if failed_entities:
            logger.warning(
                "graph entity extraction skipped %d/%d entities (%d/%d batches failed)",
                failed_entities, total, len(batches) - len(results), len(batches),
            )
        if not results:
            raise RuntimeError("图谱实体抽取全部失败（不降级）")
        merged = self._merge_graph(results)
        if plan_context.get("plans") is not None:
            # 字典先行下治疗方案只来自章节标题：丢弃 LLM 自己造的方案节点，
            # 挂上按章节确定的"方案→成员""疾病→方案"关系。
            _plan_focus_roots = (
                self._focus_disease_names(merged.get("nodes") or [], focus_ctx)
                if focus_ctx is not None else None
            )
            self._apply_plan_structure(
                merged, chunks, plan_context["plans"], plan_context["hits"], relation_templates,
                focus_roots=_plan_focus_roots,
            )
        if progress:
            progress("verifying graph relations", 75)
        # Phase 2 relation candidate pipeline: locally propose type-closured,
        # co-occurring pairs, then let the LLM only confirm/deny them. This
        # recovers relations the entity-batch pass misses and keeps endpoint
        # types valid by construction (no free-form endpoints).
        if bool(self._get_config("graph_relation_candidates_enabled", True)) and relation_templates:
            norm_chunk_texts = [
                re.sub(r"\s+", "", f"{c.get('section_title') or ''}{c.get('content') or ''}")
                for c in chunks
            ]

            def occurrence_backed(node: dict[str, Any]) -> bool:
                """名称在至少一个检索 chunk 里出现（零属性但证据支撑）。"""
                key = re.sub(r"\s+", "", str(node.get("name") or ""))
                return bool(key) and any(key in t for t in norm_chunk_texts)

            try:
                # Candidates only from nodes that will plausibly survive the
                # quality gate — relations anchored to junk nodes would dangle.
                # 属性为空但已识别成节点（label 合法、有证据出现）的端点保留：
                # 治疗方案类模板只有 name/examPlanCode/examPlanDesc 三个属性，
                # LLM 常只回名字不填属性——把这类节点挡在候选外会死锁
                # （属性空 -> 无关系候选 -> 拿不到关系分 -> 永远 pending），
                # 关系验证阶段（LLM confirm/deny）本身就是防垃圾的兜底。
                gate_nodes = [
                    n for n in merged["nodes"]
                    if any(
                        str(v or "").strip()
                        for v in (n.get("properties") or {}).values()
                    ) or occurrence_backed(n)
                ]
                candidates = self._generate_relation_candidates(
                    gate_nodes or merged["nodes"], relation_templates, chunks,
                    focus_ctx=focus_ctx,
                )
                existing_rels = {
                    (str(r.get("start", "")), str(r.get("type", "")), str(r.get("end", ""))): r
                    for r in merged["relationships"]
                }
                property_schemas = {relation_template_key(rt): relation_property_schema(rt) for rt in relation_templates}
                to_verify = []
                missing_properties = {}
                for candidate in candidates:
                    key = (candidate["start"], candidate["type"], candidate["end"])
                    existing = existing_rels.get(key)
                    fields = relation_fields_for_edge(
                        property_schemas, candidate["type"], candidate["src_label"], candidate["tgt_label"],
                    ) or {}
                    values = (existing or {}).get("properties")
                    values = values if isinstance(values, dict) else {}
                    missing = {code for code, schema in fields.items()
                               if not valid_relation_property(values.get(code), schema)}
                    if existing is None or missing:
                        to_verify.append(candidate)
                        missing_properties[key] = missing
                candidates = to_verify
                if candidates:
                    verified = await self._verify_relation_candidates(
                        candidates, relation_templates, model
                    )
                    for rel in verified:
                        key = (str(rel["start"]), str(rel["type"]), str(rel["end"]))
                        existing = existing_rels.get(key)
                        if existing is None:
                            existing_rels[key] = rel
                            merged["relationships"].append(rel)
                        elif rel.get("properties") and missing_properties.get(key):
                            values = existing.get("properties")
                            existing["properties"] = {
                                **(values if isinstance(values, dict) else {}),
                                **{code: value for code, value in rel["properties"].items()
                                   if code in missing_properties[key]},
                            }
                    logger.info(
                        "graph relation candidates doc=%s generated=%d verified=%d",
                        doc_id, len(candidates), len(verified),
                    )
            except Exception as exc:
                logger.warning("graph relation candidate step failed (non-fatal): %s", exc)
        # 依据归属兜底（2026-11）：依据节点多出现在"检查/检验"章节，与病名不同片，
        # 而同片共现才产候选 —— 于是依据节点抽得出来、边却产不出来（实测边召回
        # 只有节点召回的 1/2）。这里改用**依据节点自己的原文引句**判归属：
        # 引句里只出现一个疾病名，就把该依据挂到那个疾病上。
        try:
            attributed = self._attribute_basis_nodes(merged, chunks)
            if attributed:
                logger.info("basis attribution doc=%s added %d relation(s)", doc_id, attributed)
        except Exception as exc:
            logger.warning("basis attribution skipped (non-fatal): %s", exc)
        # 孤立疾病定向补抽：批量抽取按 4 实体/批打包，疾病常和它的关系不在同一批，
        # 抽完一条边都没有。这类疾病在落库阶段会被"根未挂接"直接拒绝 —— 但拒绝
        # 之前先补抽一次。补不到的才拒（数据不将就），补到的就是白捡的。
        try:
            rescued = await self._rescue_orphan_diseases(
                merged, retriever, payload, node_classes, relation_templates, model,
                focus_ctx=focus_ctx, focus_diseases=clean_focus or None,
            )
            if rescued:
                logger.info("orphan disease rescue doc=%s recovered %d disease(s)", doc_id, rescued)
        except Exception as exc:
            logger.warning("orphan disease rescue skipped (non-fatal): %s", exc)
        if plan_context.get("plans") is not None:
            # 孤立疾病补抽也会带进 LLM 造的节点：补抽之后再按章节规则清一遍、补一遍关系。
            _plan_focus_roots = (
                self._focus_disease_names(merged.get("nodes") or [], focus_ctx)
                if focus_ctx is not None else None
            )
            self._apply_plan_structure(
                merged, chunks, plan_context["plans"], plan_context["hits"], relation_templates,
                focus_roots=_plan_focus_roots,
            )
        # CLINICAL_GUIDELINES 门禁：只保留本篇入库指南本身，过滤 batch 抽取中 LLM 顺手造出的参考文献指南节点
        cleaned_doc_guide = _clean_guideline_title(title)
        if cleaned_doc_guide:
            doc_guide_norm = re.sub(r"\s+", "", unicodedata.normalize("NFKC", cleaned_doc_guide)).casefold()
            dropped_ref_guides: set[str] = set()
            kept_non_ref_nodes = []
            for n in merged.get("nodes") or []:
                if str(n.get("label") or "").strip() == _GUIDELINE_CLASS:
                    nm = str(n.get("name") or "").strip()
                    nm_norm = re.sub(r"\s+", "", unicodedata.normalize("NFKC", nm)).casefold()
                    if nm_norm != doc_guide_norm and doc_guide_norm not in nm_norm and nm_norm not in doc_guide_norm:
                        dropped_ref_guides.add(nm)
                        continue
                kept_non_ref_nodes.append(n)
            if dropped_ref_guides:
                merged["nodes"] = kept_non_ref_nodes
                merged["relationships"] = [
                    r for r in (merged.get("relationships") or [])
                    if str(r.get("start") or "").strip() not in dropped_ref_guides
                    and str(r.get("end") or "").strip() not in dropped_ref_guides
                ]
                logger.info("guideline filter dropped %d cited reference guideline node(s) doc=%s", len(dropped_ref_guides), doc_id)
        try:
            diff_added = await self._extract_differential_relations(
                merged, chunks, relation_templates, model, focus_ctx=focus_ctx,
            )
            if diff_added:
                logger.info("differential extraction doc=%s added %d relation(s)", doc_id, diff_added)
        except Exception as exc:
            logger.warning("differential extraction skipped (non-fatal): %s", exc)
        if focus_ctx is not None:
            # 本篇入库指南节点（CLINICAL_GUIDELINES）确定性挂接到主聚焦病种，避免只因标题含年份
            # 与正文首句字面差几个字就被 _scope_focused_graph 裁掉。
            has_gl_rel_tpl = any(
                str(rt.get("relationCode") or rt.get("code") or "").strip() == "DISEASE_HAS_CLINICAL_GUIDELINES"
                for rt in (relation_templates or ())
            )
            if has_gl_rel_tpl:
                gl_nodes = [
                    str(n.get("name") or "").strip()
                    for n in (merged.get("nodes") or [])
                    if str(n.get("label") or "").strip() == _GUIDELINE_CLASS and str(n.get("name") or "").strip()
                ]
                roots_for_gl = sorted(self._focus_disease_names(merged.get("nodes") or [], focus_ctx))
                if gl_nodes and roots_for_gl and chunks:
                    head_ev = str(chunks[0].get("content") or "").strip()[:180]
                    if head_ev:
                        existing_gl_triples = {
                            (str(r.get("start") or ""), str(r.get("type") or ""), str(r.get("end") or ""))
                            for r in (merged.get("relationships") or [])
                        }
                        for root_d in roots_for_gl:
                            for gl_name in gl_nodes:
                                key = (root_d, "DISEASE_HAS_CLINICAL_GUIDELINES", gl_name)
                                if key not in existing_gl_triples:
                                    merged.setdefault("relationships", []).append({
                                        "start": root_d,
                                        "type": "DISEASE_HAS_CLINICAL_GUIDELINES",
                                        "end": gl_name,
                                        "evidence": head_ev,
                                        "confidence": 0.9,
                                    })
                                    existing_gl_triples.add(key)
            merged = self._scope_focused_graph(merged, chunks, focus_ctx)
        # 识别证据快照进 parsed：外层抽取缓存命中后 _graph_entity_info 已被
        # 后续文档覆盖，mention 只能从这里恢复（键拼成字符串以进 JSON）。
        merged["_dictionary_entities"] = dictionary_entities
        merged["_entity_info_cache"] = {
            f"{label}\u0000{name}": info
            for (label, name), info in self._graph_entity_info.items()
        }
        return merged

    @staticmethod
    def _doc_defined_abbreviations(
        names: Any, chunks: list[dict[str, Any]],
    ) -> dict[str, set[str]]:
        """提取文档内显式定义的疾病缩写（如「肥厚型心肌病（hypertrophic cardiomyopathy，HCM）」→ hcm）。

        中文医学指南多在首节写一次全称，正文 80%+ 切片改用缩写。聚焦过滤与共现候选若不认
        文档自带的括号缩写定义，会把绝大多数有效诊疗切片整片漏掉。
        """
        result: dict[str, set[str]] = {}
        cn_names = sorted(
            {str(n).strip() for n in (names or ()) if str(n).strip() and re.search(r"[\u3400-\u9fff]", str(n))},
            key=len,
            reverse=True,
        )
        if not cn_names or not chunks:
            return result
        flat = re.sub(
            r"\s+", "",
            "".join(
                f"{c.get('section_title') or ''}{c.get('content') or ''}"
                for c in chunks
            ),
        )
        for name in cn_names:
            compact_name = re.sub(r"\s+", "", name)
            if len(compact_name) < 2:
                continue
            pat = re.compile(rf"{re.escape(compact_name)}[（(]([^）)]{{2,90}})[）)]")
            for match in pat.finditer(flat):
                inside = match.group(1)
                for raw_part in re.split(r"[,，;；、]", inside):
                    tok = re.sub(r"^(?:英文)?(?:简称|缩写为?|以下称|以下简称)[:：]?", "", raw_part.strip())
                    if re.fullmatch(r"[A-Z][A-Z0-9\-]{1,9}", tok):
                        result.setdefault(name, set()).add(tok.lower())
        return result

    def _scope_focused_graph(
        self,
        graph: dict[str, Any],
        chunks: list[dict[str, Any]],
        focus_ctx: dict[str, set[str]],
    ) -> dict[str, Any]:
        """Keep source-backed edges anchored to a selected disease in this document."""
        nodes = graph["nodes"]
        roots = self._focus_disease_names(nodes, focus_ctx)
        if not roots:
            return {"nodes": [], "relationships": []}

        def normalized(text: str) -> str:
            # 先 NFKC 归一再去空白：按章节生成的引句取自归一化后的原文（全角标点已折成半角），
            # 不归一就在原文里定位不到，整条边会被当成"无出处"丢掉。
            return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()

        source_texts = [str(chunk.get("content") or "") for chunk in chunks]
        passages = [normalized(source) for source in source_texts]
        doc_abbrevs = self._doc_defined_abbreviations(roots, chunks)
        extra_abbrevs = {acr for vals in doc_abbrevs.values() for acr in vals}
        target_terms = (
            focus_ctx.get("names", set())
            | {normalized(name) for name in roots}
            | extra_abbrevs
        ) - focus_ctx.get("codes", set())
        ascii_terms = sorted(term for term in target_terms if re.fullmatch(r"[a-z0-9]+", term))
        chinese_terms = sorted(term for term in target_terms if re.search(r"[\u3400-\u9fff]", term))
        ascii_mentions = (
            re.compile(rf"(?<![a-z0-9非])(?:{'|'.join(map(re.escape, ascii_terms))})(?![a-z0-9])", re.I)
            if ascii_terms else None
        )
        chinese_mentions = (
            re.compile(rf"(?<!非)(?:{'|'.join(map(re.escape, chinese_terms))})") if chinese_terms else None
        )

        def mentions_target(value: str) -> bool:
            return bool(
                (ascii_mentions and ascii_mentions.search(value))
                or (chinese_mentions and chinese_mentions.search(normalized(value)))
            )

        scope_locations = set()
        focus_sections = set()
        for index, (source, chunk) in enumerate(zip(source_texts, chunks)):
            section = str(chunk.get("section_title") or "")
            context = f"{section}\n{source}"
            if mentions_target(context):
                scope_locations.add(index)
                if section:
                    focus_sections.add(section)
        scope_locations.update(index for index, chunk in enumerate(chunks) if chunk.get("section_title") in focus_sections)
        chunk_roles = classify_chunk_roles(chunks)
        diff_chunks = chunk_roles["differential"]
        diff_rel_codes = differential_relation_codes()
        labels = {str(node["name"]).strip(): node["label"] for node in nodes}
        other_diseases = {normalized(name) for name, label in labels.items() if label == "Disease" and name not in roots}
        kept = set(roots) if scope_locations else set()
        edges = []
        continuations: dict[str, set[int]] = {}
        supporting_edges = []
        for edge in graph["relationships"]:
            start = str(edge.get("start") or "").strip()
            end = str(edge.get("end") or "").strip()
            rel_type = str(edge.get("type") or "").strip()
            if start not in labels or end not in labels:
                continue
            props = edge.get("properties") or {}
            raw_quotes = [str(value) for value in (edge.get("evidence"), props.get("evidence_text")) if value]
            quotes = {normalized(value) for value in raw_quotes}
            locations = {index for index, passage in enumerate(passages) if any(quote and quote in passage for quote in quotes)}
            if not locations:
                continue
            # 鉴别诊断章节门禁：纯落在鉴别诊断子树切片中的非鉴别边（如 4.4.6 致病药、
            # 4.4.7 淀粉样变尿蛋白、4.4.8 法布雷病 ST 压低）不得挂成主病种自身知识。
            if diff_chunks and rel_type not in diff_rel_codes and locations <= diff_chunks:
                continue
            # 鉴别诊断边统一方向为 聚焦病种 -> 鉴别病种，避免产出重复反向边。
            if rel_type in diff_rel_codes and start not in roots:
                continue
            # 手术/介入操作并发症引句不得直接挂为疾病并发症（如 PTSMA 导致的前降支撕裂/酒精泄露心肌梗死）。
            if rel_type == "DISEASE_HAS_COMPLICATION" and any(
                _SURGICAL_COMP_QUOTE_RE.search(q) for q in raw_quotes
            ):
                continue
            if start in roots or end in roots:
                if not (rel_type in diff_rel_codes and start in roots and locations <= diff_chunks):
                    locations &= scope_locations
                    if not locations:
                        continue
                other = end if start in roots else start
                if labels[other] not in {"Disease", "Complication"} and not any(mentions_target(q) for q in raw_quotes):
                    if any(name in quote for name in other_diseases for quote in quotes):
                        continue
                edges.append(edge)
                kept.update((start, end))
                if start in roots and rel_type not in diff_rel_codes:
                    continuations.setdefault(end, set()).update(locations)
            else:
                supporting_edges.append((edge, start, end, locations))

        # Follow treatment detail in the same source passage. A referenced disease
        # or complication is an endpoint, so its independent care never expands the scope.
        detail_classes = {"Treatment", "TREATMENT_PALN", "Drug", "DosageRegimen", "Operation"}
        while supporting_edges:
            remaining = []
            for edge, start, end, locations in supporting_edges:
                evidence = locations & continuations.get(start, set())
                # 按章节确定的"方案→成员"关系已有章节归属作依据，不要求与前一条边的引句同在一个切片。
                chapter_based = edge.get("structural") == "plan_chapter" and start in kept
                if labels[start] in detail_classes and labels[end] != "Disease" and (evidence or chapter_based):
                    edges.append(edge)
                    kept.add(end)
                    continuations.setdefault(end, set()).update(evidence)
                else:
                    remaining.append((edge, start, end, locations))
            if len(remaining) == len(supporting_edges):
                break
            supporting_edges = remaining

        scoped_nodes = [
            {**node, "properties": {}} if node["label"] == "Disease" and node["name"].strip() not in roots else node
            for node in nodes if node["name"].strip() in kept
        ]
        return {"nodes": scoped_nodes, "relationships": edges}

    def _focus_disease_names(
        self, nodes: list[dict[str, Any]], focus_ctx: dict[str, set[str]],
    ) -> set[str]:
        """定位当前文档中的目标聚焦病种根节点。

        优先按节点名 + 权威字典码（dict_term_code / code）严格匹配，防止 LLM 在上位泛称
        （如「心肌病」「心肌肥厚」「心室肥厚」「心肌梗死」）的 properties.icd10 里顺手填入
        目标病种编码后，把上位泛称也拉成平行根起点并分流出大量重复边。
        """
        strict_matches: set[str] = set()
        fallback_matches: set[str] = set()
        focus_names = focus_ctx.get("names") or set()
        for node in nodes:
            if node.get("label") != "Disease":
                continue
            name = str(node.get("name") or "").strip()
            if not name:
                continue
            auth_code = str(node.get("dict_term_code") or node.get("code") or "").strip()
            if matches_focus_disease(name, focus_ctx, code=auth_code, strict=True):
                strict_matches.add(name)
                continue
            props = node.get("properties") or {}
            prop_code = str(props.get("icd10") or props.get("code") or "").strip()
            if prop_code and matches_focus_disease(name, focus_ctx, code=prop_code, strict=True):
                # 排除明显是目标病种真子串的上位泛称（如「心肌病」⊂「肥厚型心肌病」）
                norm_n = re.sub(r"\s+", "", unicodedata.normalize("NFKC", name)).casefold()
                is_broad_parent = any(
                    norm_n and norm_n != fn and norm_n in fn and len(norm_n) < len(fn)
                    for fn in focus_names
                )
                if not is_broad_parent:
                    fallback_matches.add(name)
        return strict_matches or fallback_matches

    def _dictionary_signature(self) -> str:
        """字典内容指纹：字典先行的识别结果取决于字典与类绑定，必须进抽取缓存键。"""
        import sqlite3

        from app.services.dict_matcher import get_dict_matcher

        try:
            signature = get_dict_matcher(self.db).signature()
        except sqlite3.Error:
            # 字典镜像异常不在算缓存键这一步中断抽取：识别阶段会回退 LLM。
            return "unavailable"
        return hashlib.md5(
            json.dumps(signature, ensure_ascii=False, default=str).encode("utf-8")
        ).hexdigest()[:12]

    async def _identify_entities_from_dictionary(
        self,
        doc_id: str,
        title: str,
        text: str,
        node_classes: list[dict[str, Any]],
        model: str,
        chunks: list[dict[str, Any]],
        *,
        pack_categories: list[str] | None = None,
        focus_diseases: list[str] | None = None,
        progress: Callable[..., None] | None = None,
        plan_context: dict[str, Any] | None = None,
    ) -> list[dict[str, str]]:
        """Dictionary-first identification.

        1. 字典匹配器扫全文（零 LLM）得到自带标准编码的词条清单；
        2. LLM 逐条判断词条是否为本文档的知识点，并从其字典类别绑定的节点类里选类型
           —— 模型只做判断，不再自己起名，所以字典词天然带码；
        3. 治疗方案按"治疗类章节标题"确定性生成（见 graph_plans.py）；其余没有字典的类
           （剂量方案、评估表单…）仍由 LLM 自由识别。
        字典里一个词条都没有（未导入字典）时整体回退到 LLM 自由识别。
        """
        from app.services import dict_bindings, dict_sources
        from app.services.dict_matcher import get_dict_matcher

        def class_code(nc: dict[str, Any]) -> str:
            return str(nc.get("classCode") or nc.get("code") or nc.get("label") or "").strip()

        bindings = dict_bindings.load_bindings(self.db)
        labels_by_category: dict[str, list[str]] = {}
        for nc in node_classes:
            binding = bindings.get(class_code(nc))
            if binding is not None and binding.enabled:
                labels_by_category.setdefault(binding.category, []).append(class_code(nc))

        matcher = get_dict_matcher(self.db)
        try:
            hits = matcher.scan_chunks(
                chunks, category_whitelist=set(pack_categories) if pack_categories else None,
            )
            available = matcher.categories()
        except Exception as exc:
            # 字典镜像不可用（表未建、驱动缺失…）：与未导入字典同样处理，回退 LLM 识别。
            logger.warning("graph dictionary scan failed doc=%s: %s", doc_id, exc)
            hits, available = [], set()
        # 只把自动机里真有词条、且在包字典域内的字典类别算作"有字典"；其余类别交给 LLM 识别
        # （与旧行为一致：白名单外的类照常由 LLM 列出，只是不挂码）。
        pack_set = set(pack_categories) if pack_categories else None
        labels_by_category = {
            category: labels for category, labels in labels_by_category.items()
            if category in available and (pack_set is None or category in pack_set)
        }
        doc_layout = self._detect_document_layout(chunks, text).get("layout", "single_entity_focus")
        if not labels_by_category:
            logger.warning(
                "graph identify doc=%s: no dictionary terms available, falling back to LLM identification",
                doc_id,
            )
            return await self._identify_graph_entities(
                text, node_classes, model, doc_layout=doc_layout, focus_diseases=focus_diseases,
            )

        from app.services.dict_matcher import _context_around, _norm

        category_labels = dict_sources.category_labels()
        # 治疗方案 = 治疗类章节标题，不再由 LLM 列名：LLM 会把 PCI、搭桥这类手术操作当成方案，
        # 而真正的方案名（溶栓治疗、抗栓治疗）又因为在治疗字典里被归成了治疗项目。
        plans = (
            self._plan_sections(doc_id, chunks)
            if any(class_code(nc) == PLAN_CLASS for nc in node_classes) else []
        )
        plan_by_key = {plan.key: plan for plan in plans}

        def plan_of(hit) -> PlanSection | None:
            """既是治疗字典词、又是章节标题的词 → 归治疗方案，而不是治疗项目。"""
            if hit.category != "treatment" or not plan_by_key:
                return None
            # 只认节点名和标准名：共用同一个别名的其它词条（可能本来就是治疗项目）不受影响。
            keys = [hit.key, _norm(hit.standard_term)]
            return next((plan_by_key[key] for key in keys if key in plan_by_key), None)

        chunk_roles = classify_chunk_roles(chunks)
        diff_chunks = chunk_roles["differential"]
        candidates: list[dict[str, Any]] = []
        plan_entities: list[dict[str, str]] = []
        diff_skipped = 0
        for hit in hits:
            plan = plan_of(hit)
            if plan is not None:
                plan_entities.append({
                    "label": PLAN_CLASS, "name": plan.name,
                    "evidence": hit.context[:200], "section": hit.section[:100],
                    "scan_mentions": hit.mentions,
                })
                continue
            # 章节语义门禁：仅出现在鉴别诊断子树章节中的非疾病词条（如 4.4.6 致病诱因药、
            # 4.4.7 淀粉样变尿蛋白、4.4.8 法布雷病 ST 压低）不进入主病种实体候选池。
            if (
                diff_chunks
                and hit.category != "disease"
                and hit.chunk_indexes
                and set(hit.chunk_indexes) <= diff_chunks
            ):
                diff_skipped += 1
                continue
            labels = labels_by_category.get(hit.category) or []
            if labels:      # 模板没有这个字典类别的节点类（如中医模板里的西药）→ 不入图
                candidates.append({
                    "hit": hit, "labels": labels,
                    "category_label": category_labels.get(hit.category, hit.category),
                })
        if diff_skipped:
            logger.info("differential section gate skipped %d non-disease dict term(s) doc=%s", diff_skipped, doc_id)
        covered = {entity["name"] for entity in plan_entities}
        for plan in plans:
            if plan.name in covered:       # 已由同名的治疗字典词建出
                continue
            content = str(chunks[plan.first_chunk].get("content") or "") if plan.first_chunk < len(chunks) else ""
            plan_entities.append({
                "label": PLAN_CLASS, "name": plan.name,
                "evidence": _context_around(unicodedata.normalize("NFKC", content), "")[:200],
                "section": plan.title[:100], "scan_mentions": len(plan.chunks),
            })
        bound_classes = {code for labels in labels_by_category.values() for code in labels}
        has_guideline_class = any(class_code(nc) == _GUIDELINE_CLASS for nc in node_classes)
        # CLINICAL_GUIDELINES 只代表本篇入库指南本身（1 篇文档最多 1 个），
        # 不交由 LLM 全文扫描以免把正文引用的十余篇参考文献指南全抽成噪音节点。
        unbound_classes = [
            nc for nc in node_classes
            if class_code(nc) not in bound_classes
            and class_code(nc) not in {PLAN_CLASS, _GUIDELINE_CLASS}
        ]
        guideline_entities: list[dict[str, Any]] = []
        if has_guideline_class:
            cleaned_guide = _clean_guideline_title(title)
            if cleaned_guide and chunks:
                head_ev = str(chunks[0].get("content") or "")[:200]
                guideline_entities.append({
                    "label": _GUIDELINE_CLASS,
                    "name": cleaned_guide,
                    "evidence": head_ev or cleaned_guide,
                    "section": str(chunks[0].get("section_title") or "")[:100],
                    "scan_mentions": 1,
                })
        # 文档里没有任何无字典类的实体是正常情况，不能让整次抽取失败；
        # 即使 unbound_classes 为空仍需调用一次以收集检验标本/临床术语字典候选（dictionary_mentions）。
        identified = await self._identify_graph_entities(
            text, unbound_classes, model, doc_layout=doc_layout,
            focus_diseases=focus_diseases, allow_empty=True,
        )
        entities: list[dict[str, str]] = [*plan_entities, *guideline_entities, *identified]
        if not unbound_classes:
            # 模板的类全部有字典：这一遍只为收集检验标本 / 临床术语类字典候选（dictionary_mentions），
            # 模型顺手列出的其它实体不入图——这些类只认字典词。
            entities = [*plan_entities, *guideline_entities] + [item for item in identified if item.get("candidate_category")]

        kept_count = 0
        dropped = 0
        if candidates:
            batch_size = max(1, int(self._get_config("graph_identify_judge_batch", 40)))
            batches = [candidates[i:i + batch_size] for i in range(0, len(candidates), batch_size)]
            if progress:
                progress(f"dictionary scan found {len(candidates)} terms, judging relevance", 15)
            identify_model = self.llm.light_model() or model
            max_tokens = max(1024, 48 * batch_size)

            async def judge_batch(batch: list[dict[str, Any]]) -> dict[int, dict[str, Any]] | None:
                try:
                    system, prompt = self.prompt_service.build_graph_dictionary_judge_prompt(
                        title,
                        [{**asdict(cand["hit"]), "labels": cand["labels"],
                          "category_label": cand["category_label"]} for cand in batch],
                        focus_diseases,
                    )
                    async with self._llm_gate:
                        try:
                            result_text = await self.llm._chat(
                                prompt, system=system, model=identify_model, temperature=0.0,
                                max_tokens=max_tokens, json_mode=True, allow_partial=True,
                            )
                        except LLMTransientError:
                            self._llm_gate.on_failure()
                            raise
                    self._llm_gate.on_success()
                    try:
                        data = SchemaValidator.parse_llm_json(result_text)
                    except ValueError:
                        data = self._salvage_truncated_identify_json(result_text)
                        if data is None:
                            raise
                except Exception as exc:
                    logger.warning(
                        "graph dictionary judge batch failed (%d terms): %s", len(batch), exc,
                    )
                    return None
                verdicts: dict[int, dict[str, Any]] = {}
                items = data.get("items") if isinstance(data, dict) else None
                for item in items or []:
                    if not isinstance(item, dict):
                        continue
                    try:
                        index = int(item.get("index")) - 1
                    except (TypeError, ValueError):
                        continue
                    if 0 <= index < len(batch):
                        verdicts[index] = item      # 幻觉序号一律丢弃
                return verdicts

            judged = await self._gather_bounded(
                [judge_batch(batch) for batch in batches],
                self._get_config("llm_extract_max_concurrency", 8),
            )
            for batch, verdicts in zip(batches, judged):
                for index, cand in enumerate(batch):
                    verdict = verdicts.get(index) if isinstance(verdicts, dict) else None
                    if verdict is None:
                        # 调用失败或模型漏答：出现次数多的词条默认保留。
                        keep = cand["hit"].mentions >= DICT_DEFAULT_KEEP_MENTIONS
                    else:
                        keep = bool(verdict.get("keep"))
                    if not keep:
                        dropped += 1
                        continue
                    label = str(verdict.get("label") or "").strip() if verdict else ""
                    if label not in cand["labels"]:
                        label = cand["labels"][0]
                    hit = cand["hit"]
                    entities.append({
                        "label": label, "name": hit.name,
                        "evidence": hit.context[:200], "section": hit.section[:100],
                        "scan_mentions": hit.mentions,
                    })
                    kept_count += 1

        if plan_context is not None:
            plan_context["plans"], plan_context["hits"] = plans, hits
        logger.info(
            "graph dictionary identify doc=%s scan=%d candidates=%d kept=%d dropped=%d plans=%d "
            "unbound_classes=%d unbound_entities=%d",
            doc_id, len(hits), len(candidates), kept_count, dropped, len(plan_entities),
            len(unbound_classes), len(entities) - kept_count - len(plan_entities),
        )
        if not entities:
            raise RuntimeError("图谱实体识别结果为空（不降级，请检查字典导入与文档内容）")
        return entities

    async def _identify_graph_entities(
        self,
        text: str,
        node_classes: list[dict[str, Any]],
        model: str,
        doc_layout: str = "single_entity_focus",
        focus_diseases: list[str] | None = None,
        allow_empty: bool = False,
    ) -> list[dict[str, str]]:
        """List distinct entity names per node class across segments in parallel.

        Extracts all node classes in a single batched prompt per segment
        using the light model when available, reducing LLM calls by
        len(node_classes)x.
        """
        segments = [
            segment
            for segment in self._split_by_sections(
                text, limit=self.settings.llm_graph_identify_segment_chars
            )
            if segment and segment.strip()
        ]
        if not segments:
            segments = [text] if text and text.strip() else []

        identify_model = self.llm.light_model() or model
        mode = str(self._get_config("llm_entity_identify_mode", "auto")).strip().lower()
        effective_mode = doc_layout if mode == "auto" else mode
        # Per-section candidate cap: a cost fuse applied before scoring, so one
        # runaway segment cannot blow up the batched extraction calls. The old
        # global head-truncation on llm_graph_max_entities is gone — candidate
        # selection is now evidence-scored in _score_graph_candidates.
        section_limit = int(self._get_config("graph_section_candidate_limit", 40))

        declared_codes = set()
        for nc in node_classes:
            code = str(nc.get("classCode") or nc.get("code") or nc.get("label") or "").strip()
            if code:
                declared_codes.add(code)
                cn = str(nc.get("className") or nc.get("name") or "").strip()
                if cn:
                    declared_codes.add(cn)

        # Many-class merged templates (46 classes) blow the identification
        # output budget if every segment asks for all classes at once. Above
        # the threshold we run a tiny class-presence call first and scope the
        # structured identification to the classes actually present.
        scope_threshold = int(self._get_config("graph_identify_scope_threshold", 8))
        many_classes = len(node_classes) > scope_threshold

        async def scope_segment_classes(segment: str) -> list[dict[str, Any]]:
            system, prompt = self.prompt_service.build_graph_class_presence_prompt(
                node_classes, segment,
            )
            try:
                async with self._llm_gate:
                    try:
                        presence_text = await self.llm._chat(
                            prompt, system=system, model=identify_model, temperature=0.0,
                            max_tokens=512, json_mode=True,
                        )
                    except LLMTransientError:
                        self._llm_gate.on_failure()
                        raise
                # 回归背景：轻调用成功后也计量 on_success，否则门只被
                # on_failure 收缩、恢复迟钝；在 async with 之外调用，
                # 锁已释放，不持锁计量。
                self._llm_gate.on_success()
                # 解析必须留在 try 内：被挪出后 presence 未定义 NameError
                # 会经 gather 吞成「识别结果为空」，掩盖真实故障（e2e 实跑发现）。
                presence = SchemaValidator.parse_llm_json(presence_text)
            except Exception as exc:
                logger.warning(
                    "graph class presence slice failed len=%s: %s (falling back to all classes)",
                    len(segment), exc,
                )
                return node_classes
            items: list[Any] = []
            if isinstance(presence, dict):
                items = presence.get("items") or presence.get("classes") or presence.get("labels") or []
            elif isinstance(presence, list):
                items = presence
            codes: set[str] = set()
            for item in items:
                raw = str(item.get("name") or item.get("label") or item.get("value") or item) if isinstance(item, dict) else str(item)
                raw = raw.strip()
                if raw:
                    codes.add(raw)
                    codes.add(GRAPH_LABEL_ALIASES.get(raw, raw))
            if not codes:
                return []
            scoped = [
                nc for nc in node_classes
                if str(nc.get("classCode") or nc.get("code") or "").strip() in codes
                or str(nc.get("className") or nc.get("name") or "").strip() in codes
            ]
            return scoped

        async def identify_segment(segment: str) -> list[dict[str, str]] | None:
            scoped_classes = node_classes
            if many_classes:
                scoped_classes = await scope_segment_classes(segment)
                if not scoped_classes:
                    logger.debug("graph identify segment has no matching classes, skipped")
                    return []
            system, prompt = self.prompt_service.build_graph_multi_class_identify_prompt(
                node_classes=scoped_classes,
                segment=segment,
                mode=effective_mode,
                focus_diseases=focus_diseases,
            )
            prompt += (
                '\nAlso return optional "dictionary_mentions" (at most five) for explicit laboratory specimens '
                'or named clinical terms not represented by the listed graph classes. Each object contains '
                '"name" copied verbatim, "category" (lab_sample or clinical_term), and "evidence" (verbatim '
                'sentence containing the name). These are dictionary candidates only. Respect the target-disease scope.'
            )
            max_tokens = int(self._get_config("llm_graph_identify_max_tokens", 6144))
            try:
                async with self._llm_gate:
                    try:
                        result_text = await self.llm._chat(
                            prompt, system=system, model=identify_model, temperature=0.0,
                            max_tokens=max_tokens,
                            json_mode=True,
                            allow_partial=True,
                        )
                    except LLMTransientError:
                        self._llm_gate.on_failure()
                        raise
                # 回归背景：识别轻调用成功后也计量 on_success（与 on_failure
                # 对称），避免门收缩后恢复迟钝；锁外调用保障安全。
                self._llm_gate.on_success()
                try:
                    data = SchemaValidator.parse_llm_json(result_text)
                except ValueError:
                    # Truncated output: salvage the complete item objects we got.
                    data = self._salvage_truncated_identify_json(result_text)
                    if data is None:
                        raise
                    logger.info("graph identify slice salvaged from truncated output")
            except Exception as exc:
                logger.warning(
                    "graph entity identification slice failed len=%s: %s",
                    len(segment), exc,
                )
                return None

            def make_candidate(name: str, label: str, evidence: str = "", section: str = "") -> dict[str, str] | None:
                """Validate one candidate: the label must resolve to a class
                declared by the template (or a known alias). Unlabelled names
                only survive when the template has exactly one class — the old
                'dump everything into the first class' fallback is gone."""
                name = name.strip()
                if not name:
                    return None
                label = label.strip()
                if not label:
                    if len(node_classes) == 1:
                        label = str(node_classes[0].get("classCode") or node_classes[0].get("code") or "NODE")
                    else:
                        logger.debug("graph candidate dropped (no label): %s", name)
                        return None
                canonical = GRAPH_LABEL_ALIASES.get(label, label)
                if declared_codes and canonical not in declared_codes and label not in declared_codes:
                    logger.warning("graph candidate dropped (label %r not in template): %s", label, name)
                    return None
                return {
                    "label": canonical if canonical in declared_codes else label,
                    "name": name,
                    "evidence": str(evidence or "").strip()[:200],
                    "section": str(section or "").strip()[:100],
                }

            candidates: list[dict[str, str]] = []
            if isinstance(data, dict):
                items = data.get("items") or data.get("entities") or data.get("names")
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict):
                            cand = make_candidate(
                                str(item.get("name") or item.get("value") or ""),
                                str(item.get("label") or item.get("type") or ""),
                                str(item.get("evidence") or item.get("quote") or ""),
                                str(item.get("section") or item.get("chapter") or ""),
                            )
                        else:
                            cand = make_candidate(str(item), "")
                        if cand:
                            candidates.append(cand)
                else:
                    # Legacy shape: {classCode: [names]} — kept for back-compat.
                    for class_code, candidate_list in data.items():
                        if not isinstance(candidate_list, list):
                            continue
                        for item in candidate_list:
                            n = str(item.get("name") or item.get("value") or "") if isinstance(item, dict) else str(item)
                            cand = make_candidate(n, str(class_code))
                            if cand:
                                candidates.append(cand)
            if section_limit > 0 and len(candidates) > section_limit:
                logger.info(
                    "graph identify section cap: %d -> %d candidates", len(candidates), section_limit,
                )
                candidates = candidates[:section_limit]
            if isinstance(data, dict) and isinstance(data.get("dictionary_mentions"), list):
                _sample_keyword_re = re.compile(
                    r"(?:血|尿|便|粪|液|痰|拭子|髓|组织|标本|样本|分泌物|涂片|穿刺物|活检)"
                )
                _analyte_not_sample_re = re.compile(
                    r"(?:^|\b)(?:NT-?proBNP|BNP|eGFR|GFR|cTn[IT]?|CK-?MB|LDL|HDL|HbA1c|INR|CRP|PCT|ALT|AST)(?:\b|$)"
                    r"|(?:内皮素|尿酸|肌酐|胆红素|转氨酶|肌钙蛋白|钠尿肽|白蛋白|球蛋白|血红蛋白|"
                    r"血糖|血钾|血钠|血钙|血镁|血磷|血氯|血脂|胆固醇|甘油三酯|二聚体|"
                    r"因子|抗体|抗原|细胞计数|比值|比率|指数|浓度|水平|活性)$",
                    re.IGNORECASE,
                )
                for item in data["dictionary_mentions"][:5]:
                    if not isinstance(item, dict):
                        continue
                    category = item.get("category")
                    label = {"lab_sample": "LabSample", "clinical_term": "ClinicalTerm"}.get(str(category))
                    name = str(item.get("name") or "").strip()
                    evidence = str(item.get("evidence") or "").strip()
                    if str(category) == "lab_sample":
                        # 检验标本候选只收真正的标本类型（血清/静脉血/尿液/组织…），
                        # 拦截 NT-proBNP、eGFR、血尿酸、血浆内皮素等检验指标误入标本候选池。
                        if _analyte_not_sample_re.search(name) or not _sample_keyword_re.search(name):
                            continue
                    if label and name and evidence and name in evidence and evidence in segment:
                        candidates.append({"label": label, "name": name, "evidence": evidence,
                                           "candidate_category": str(category)})
            return candidates

        # 识别遍数 > 1 时重复跑并取并集：实测同一文档两次独立抽取，实体召回
        # 差异明显（心指数/SaO2/PaO2 时有时无）。识别只占整条链路约 1/10 的调用，
        # 加倍换召回稳定性是划算的。
        passes = max(1, int(self._get_config("graph_identify_passes", 1)))
        results: list[Any] = []
        for pass_index in range(passes):
            part = await self._gather_bounded(
                [identify_segment(segment) for segment in segments],
                self._get_config("llm_extract_max_concurrency", 8),
            )
            results.extend(part)
            if pass_index + 1 < passes:
                logger.info(
                    "graph identify pass %d/%d done, rerunning for recall union",
                    pass_index + 1, passes,
                )

        # Global dedup by (label, name); first evidence/section wins.
        merged: dict[tuple[str, str], dict[str, str]] = {}
        for res in results:
            if not isinstance(res, list):
                continue
            for cand in res:
                key = (str(cand.get("label", "")), str(cand.get("name", "")))
                if key not in merged:
                    merged[key] = cand

        entities: list[dict[str, str]] = list(merged.values())

        all_segments_failed = bool(results) and all(result is None for result in results)
        if (
            (not allow_empty or all_segments_failed)   # 整批切片都失败时，即使允许为空也不能把残缺结果当成功
            and not any(not item.get("candidate_category") for item in entities)
            and (not focus_diseases or not results or any(result is None for result in results))
        ):
            raise RuntimeError("LLM 图谱实体识别结果为空（不降级，请检查文档与提示词）")
        return entities

    _entity_info_context: ContextVar[dict[tuple[str, str], dict[str, Any]] | None] = ContextVar(
        "graph_entity_info", default=None,
    )

    @property
    def _graph_entity_info(self) -> dict[tuple[str, str], dict[str, Any]]:
        return self._entity_info_context.get() or {}

    @_graph_entity_info.setter
    def _graph_entity_info(self, value: dict[tuple[str, str], dict[str, Any]]) -> None:
        self._entity_info_context.set(value)

    @staticmethod
    def _salvage_truncated_identify_json(text: str) -> dict[str, Any] | None:
        """Recover the complete item objects from a truncated identify response.

        Entity-dense segments can still hit the output budget even with
        two-pass scoping; the prefix up to the last complete object is usually
        valid data worth keeping instead of losing the whole slice.
        """
        stripped = (text or "").strip()
        for i in range(len(stripped) - 1, -1, -1):
            if stripped[i] != "}":
                continue
            prefix = stripped[: i + 1]
            for suffix in ("", "]}", "]}}", "}"):
                try:
                    data = json.loads(prefix + suffix)
                except ValueError:
                    continue
                if isinstance(data, dict) and (
                    data.get("items") or data.get("entities") or data.get("names") or data
                ):
                    return data
        return None

    @staticmethod
    def _class_expected_prop_names(
        node_classes: list[dict[str, Any]],
    ) -> dict[str, list[str]]:
        """label -> extractable property display names declared by the template
        (used for the local evidence-coverage pre-gate)."""
        expected: dict[str, list[str]] = {}
        for nc in node_classes or []:
            label = str(nc.get("classCode") or nc.get("code") or nc.get("label") or "")
            if not label:
                continue
            names: list[str] = []
            for p in nc.get("properties") or []:
                pn = str(p.get("name") or p.get("label") or "").strip()
                if pn and len(pn) >= 2 and pn not in names:
                    names.append(pn)
            expected[label] = names
        return expected

    async def _merge_synonym_entities(
        self, doc_id: str, entities: list[dict[str, str]], model: str,
        *, focus_ctx: dict[str, set[str]] | None = None,
    ) -> list[dict[str, str]]:
        """同义 surface form 归并（识别后、批量抽取前，每文档一次 LLM 调用）。

        指南里同一实体缩写/全称混用（STEMI 134 次 vs 急性ST段抬高型心肌梗死
        4 次），识别按原文抽会各自成节点、知识重复挂。这里按类型分组让
        模型判定"严格同义"组合并到主名称（词频最高者）；上下位/包含关系
        （心肌梗死⊃急性心肌梗死⊃STEMI）不合并——亚型知识挂到泛称上在
        CDSS 层面是医疗错误。被合并的别名记录进 entity['merged_aliases']，
        落库时写入 evidence_json.aliases 供审核页展示与追溯。
        """
        if not bool(self._get_config("graph_auto_merge_enabled", True)):
            return entities
        groups: dict[str, dict[str, dict[str, str]]] = {}
        for e in entities:
            label = str(e.get("label", "")).strip()
            name = str(e.get("name", "")).strip()
            if label and name:
                groups.setdefault(label, {}).setdefault(name, e)
        prompt_groups = [
            (label, list(named.values()))
            for label, named in groups.items()
            if len(named) >= 2
        ]
        if not prompt_groups:
            return entities

        allowed: dict[tuple[str, str], dict[str, str]] = {
            (label, str(it.get("name", ""))): it
            for label, items in prompt_groups
            for it in items
        }
        system, prompt = self.prompt_service.build_entity_merge_prompt(prompt_groups)
        try:
            result_text = await self.llm._chat(
                prompt, system=system,
                model=self.llm.light_model() or model,
                temperature=0.0, max_tokens=2048, json_mode=True,
            )
            data = SchemaValidator.parse_llm_json(result_text)
        except Exception as exc:
            logger.warning("graph synonym merge skipped (non-fatal): %s", exc)
            return entities

        removed: set[int] = set()
        merged_groups = 0
        for g in (data.get("groups") or []) if isinstance(data, dict) else []:
            if not isinstance(g, dict):
                continue
            label = str(g.get("label", "")).strip()
            canonical_name = str(g.get("canonical", "")).strip()
            aliases = [str(a).strip() for a in (g.get("aliases") or []) if str(a).strip()]
            canonical = allowed.get((label, canonical_name))
            alias_ents = [allowed[(label, a)] for a in aliases if (label, a) in allowed]
            if not canonical or not aliases or len(alias_ents) != len(aliases):
                continue  # 主名称或别名不在本组候选里：模型幻觉，丢弃
            if any(ae is canonical for ae in alias_ents):
                continue
            if label == "Disease" and focus_ctx is not None:
                canonical_matches = matches_focus_disease(canonical_name, focus_ctx, strict=True)
                if any(matches_focus_disease(alias["name"], focus_ctx, strict=True) != canonical_matches for alias in alias_ents):
                    continue
            # 模型把缩写选成主名时纠正：组里有中文全称就让中文名当主名。
            # 字典归名只覆盖"字典里有标准词"的实体（STEMI→急性ST段抬高型
            # 心肌梗死），没有字典条目的概念（AD↔主动脉夹层）只能靠这条
            # 保住可读的中文名，否则图里永远显示缩写。
            if self._ASCII_ONLY_RE.match(canonical_name):
                cjk_aliases = [
                    ae for ae in alias_ents
                    if not self._ASCII_ONLY_RE.match(str(ae.get("name") or ""))
                ]
                if cjk_aliases:
                    promoted = max(cjk_aliases, key=lambda e: len(str(e.get("name") or "")))
                    alias_ents = [canonical, *[ae for ae in alias_ents if ae is not promoted]]
                    canonical = promoted
                    canonical_name = str(promoted.get("name") or "")
            merged_aliases = [str(x) for x in (canonical.get("merged_aliases") or [])]
            for ae in alias_ents:
                merged_aliases.append(ae["name"])
                merged_aliases.extend(str(x) for x in (ae.get("merged_aliases") or []))
                removed.add(id(ae))
                # 主名称无证据时借用别名证据，覆盖率预门要检查原文出现
                if not str(canonical.get("evidence") or "").strip() and ae.get("evidence"):
                    canonical["evidence"] = ae["evidence"]
                    canonical["section"] = ae.get("section", "")
            canonical["merged_aliases"] = merged_aliases
            info = self._graph_entity_info.get(
                (label, re.sub(r"\s+", "", canonical_name))
            )
            if info is not None:
                info["merged_aliases"] = merged_aliases
            merged_groups += 1
        if merged_groups:
            logger.info(
                "graph synonym merge doc=%s merged=%d groups, removed %d aliases",
                doc_id, merged_groups, len(removed),
            )
        return [e for e in entities if id(e) not in removed]

    def _score_graph_candidates(
        self,
        entities: list[dict[str, str]],
        chunks: list[dict[str, Any]],
    ) -> list[dict[str, str]]:
        """Dedup and evidence-score identified candidates.

        Replaces the old `entities[:max_entities]` head-truncation: selection
        is now driven by how strongly the corpus supports each candidate
        (mention count, section spread, identification evidence). The global
        graph_candidate_budget (0 = unlimited) is applied after sorting.
        """
        texts = [
            re.sub(r"\s+", "", f"{c.get('section_title') or ''}{c.get('content') or ''}")
            for c in chunks
        ]
        sections = [str(c.get("section_title") or "") for c in chunks]

        merged: dict[tuple[str, str], dict[str, Any]] = {}
        for cand in entities:
            label = str(cand.get("label", "")).strip()
            name = str(cand.get("name", "")).strip()
            if not name:
                continue
            key = (label, re.sub(r"\s+", "", name))
            if key not in merged:
                merged[key] = {"label": label, "name": name,
                               "evidence": str(cand.get("evidence") or ""),
                               "section": str(cand.get("section") or ""),
                               "scan_mentions": int(cand.get("scan_mentions") or 0)}

        for key, cand in merged.items():
            name_key = key[1]
            hit_sections = {
                sections[i] for i, t in enumerate(texts) if name_key and name_key in t
            }
            # 字典先行的词条按标准名/别名在全切片里计过出现数，取两者较大值。
            cand["mentions"] = max(
                sum(1 for t in texts if name_key and name_key in t), int(cand.get("scan_mentions") or 0)
            )
            cand["section_count"] = len({s for s in hit_sections if s})
            coverage = cand.pop("_coverage", None)
            if coverage is not None:
                cand["coverage"] = coverage
            mentions = int(cand["mentions"])
            secs = int(cand["section_count"])
            cand["candidate_score"] = round(min(1.0,
                0.30 * (min(mentions, 5) / 5)
                + 0.20 * (min(secs, 3) / 3)
                + (0.50 if cand["evidence"] else 0.0)), 3)

        scored = sorted(
            merged.values(),
            key=lambda c: (c["candidate_score"], c["mentions"], len(c["name"])),
            reverse=True,
        )
        budget = int(self._get_config("graph_candidate_budget", 0))
        if budget > 0 and len(scored) > budget:
            logger.info("graph candidate budget applied: %d -> %d", len(scored), budget)
            scored = scored[:budget]
        self._graph_entity_info = {
            (c["label"], re.sub(r"\s+", "", c["name"])): c for c in scored
        }
        # 识别证据随 parsed 一起外层缓存：抽取缓存命中时 _llm_extract_graph
        # 被跳过、类级 _graph_entity_info 已被后续文档覆盖，mention 会静默
        # 丢失（线上现象：重抽节点 evidence_json 只剩 dict 条目）。
        return scored

    def _entity_evidence_coverage(
        self,
        retriever: EvidenceRetriever,
        label: str,
        name: str,
        expected_prop_names: list[str],
        max_props: int = 8,
    ) -> float:
        """实例级证据覆盖率:该实体在"按属性检索到的证据"里被提到的属性占比。

        与知识链路 `_extract_entity` 的前置门禁同一判定口径 —— 比的是**实体名是否出现在
        该属性的证据里**,而不是"属性名是否出现在正文里"(那是词面巧合,会把疾病类全滤掉)。
        命中数一旦够不到阈值就提前退出,避免为注定被丢弃的候选跑完全部检索。
        """
        if not expected_prop_names:
            return 1.0
        props = expected_prop_names[:max_props]
        name_key = re.sub(r"\s+", "", name)
        if not name_key:
            return 0.0
        threshold = float(self._get_config("graph_min_evidence_coverage", 0.2)) * len(props)
        kept = 0
        for index, prop_name in enumerate(props):
            query = FieldQuery(
                f"{label}:{name}:{prop_name}", prop_name, "property", f"{name} {prop_name}"
            )
            for chunk in retriever.retrieve(query, top_k=2):
                text = re.sub(r"\s+", "", f"{chunk.section_title or ''}{chunk.content or ''}")
                if name_key in text:
                    kept += 1
                    break
            if kept + (len(props) - index - 1) < threshold:
                break  # 剩余属性全命中也不达标
        return round(kept / len(props), 3)

    def _generate_relation_candidates(
        self,
        nodes: list[dict[str, Any]],
        relation_templates: list[dict[str, Any]],
        chunks: list[dict[str, Any]],
        focus_ctx: dict[str, set[str]] | None = None,
    ) -> list[dict[str, Any]]:
        """Local relation candidate generation (zero LLM cost).

        A pair becomes a candidate only when: both endpoints exist as
        extracted nodes, their labels match a template relation's
        source/target class (type closure), and they co-occur in at least
        one chunk. Candidates with the relation's trigger word (relationName)
        in the shared chunk rank first.
        """
        if not nodes or not relation_templates or not chunks:
            return []
        norm_texts = [
            re.sub(r"\s+", "", f"{c.get('section_title') or ''}{c.get('content') or ''}")
            for c in chunks
        ]
        raw_texts = [f"{c.get('section_title') or ''} {c.get('content') or ''}" for c in chunks]
        occurrence: dict[str, list[int]] = {}
        by_label: dict[str, list[dict[str, Any]]] = {}
        disease_names = [
            str(n.get("name", "")).strip()
            for n in nodes
            if str(n.get("label", "")).strip() == "Disease" and str(n.get("name", "")).strip()
        ]
        doc_abbrevs = self._doc_defined_abbreviations(disease_names, chunks)
        for node in nodes:
            name = str(node.get("name", "")).strip()
            label = str(node.get("label", "")).strip()
            if not name or not label:
                continue
            if name not in occurrence:
                key = re.sub(r"\s+", "", name)
                abbrevs = doc_abbrevs.get(name, set()) if label == "Disease" else set()
                acr_re = (
                    re.compile(rf"(?<![a-z0-9非])(?:{'|'.join(map(re.escape, sorted(abbrevs)))})(?![a-z0-9])", re.I)
                    if abbrevs else None
                )
                occurrence[name] = [
                    i for i, (t, raw_t) in enumerate(zip(norm_texts, raw_texts))
                    if (key and key in t) or (acr_re is not None and acr_re.search(raw_t))
                ]
            by_label.setdefault(label, []).append(node)

        matched_focus_diseases = self._focus_disease_names(nodes, focus_ctx) if focus_ctx is not None else set()
        if focus_ctx is not None and not matched_focus_diseases:
            return []

        chunk_roles = classify_chunk_roles(chunks)
        diff_chunks = chunk_roles["differential"]
        diff_rel_codes = differential_relation_codes()
        candidates: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str]] = set()
        for rt in relation_templates:
            code = str(rt.get("relationCode") or rt.get("code") or "").strip()
            src = str(rt.get("sourceClassCode") or rt.get("source_class_code") or "").strip()
            tgt = str(rt.get("targetClassCode") or rt.get("target_class_code") or "").strip()
            rel_name = str(rt.get("relationName") or rt.get("relation_name") or "").strip()
            if not (code and src and tgt):
                continue
            for s in by_label.get(src, []):
                if matched_focus_diseases and src == "Disease" and tgt != "Disease":
                    if s["name"] not in matched_focus_diseases:
                        continue
                s_idx = occurrence.get(s["name"], [])
                if not s_idx:
                    continue
                for t in by_label.get(tgt, []):
                    if s["name"] == t["name"]:
                        continue
                    if matched_focus_diseases:
                        if src != "Disease" and tgt == "Disease" and t["name"] not in matched_focus_diseases:
                            continue
                        if (
                            src == "Disease"
                            and tgt == "Disease"
                            and s["name"] not in matched_focus_diseases
                            and t["name"] not in matched_focus_diseases
                        ):
                            continue
                        if code in diff_rel_codes and s["name"] not in matched_focus_diseases:
                            continue
                    t_idx = occurrence.get(t["name"], [])
                    if not t_idx:
                        continue
                    shared = [i for i in s_idx if i in t_idx]
                    if code not in diff_rel_codes and diff_chunks:
                        shared = [i for i in shared if i not in diff_chunks]
                    if not shared:
                        continue
                    triple = (s["name"], code, t["name"])
                    if triple in seen:
                        continue
                    seen.add(triple)
                    chunk_text = raw_texts[shared[0]]
                    # 证据窗口围绕两端实体：chunk 头 150 字常被章节标题占满，
                    # 真正支撑关系的句子（"尤其适合院前溶栓时使用"）不在其中，
                    # 验证模型只见共现不见语义只能否认。以先出现实体为中心截窗。
                    norm_chunk = re.sub(r"\s+", "", chunk_text)
                    center = norm_chunk.find(re.sub(r"\s+", "", s["name"]))
                    if center > 60:
                        start_pos = center - 60
                        chunk_text = "…" + norm_chunk[start_pos:start_pos + 210]
                    candidates.append({
                        "start": s["name"], "end": t["name"], "type": code,
                        "src_label": src, "tgt_label": tgt,
                        "evidence": chunk_text[:220],
                        "trigger": bool(rel_name) and rel_name in chunk_text,
                        "shared": len(shared),
                    })
        candidates.sort(key=lambda c: (c["trigger"], c["shared"]), reverse=True)
        cap = int(self._get_config("graph_relation_candidate_max", 200))
        basis_quota = int(self._get_config("graph_basis_candidate_quota", 40))
        if cap <= 0 and basis_quota <= 0:
            return candidates
        by_type: dict[str, list[dict[str, Any]]] = {}
        for cand in candidates:
            by_type.setdefault(cand["type"], []).append(cand)
        # 依据边是规则中心的数据源：每种依据关系单独配额，不与高频的疾病→症状/用药
        # 关系抢名额（原来 57 种关系类型均分 80 条，依据边每种只保底 1 条）。
        basis_types = basis_relation_codes()
        diff_types = differential_relation_codes()
        reserved_types = basis_types | diff_types
        other_types = [rel_type for rel_type in by_type if rel_type not in reserved_types]
        per_type_quota = max(1, cap // max(1, len(other_types))) if cap > 0 else 0
        diff_quota = min(20, basis_quota) if basis_quota > 0 else 0
        kept: list[dict[str, Any]] = []
        rest: list[dict[str, Any]] = []
        for rel_type, group in by_type.items():
            if rel_type in basis_types:
                kept.extend(group[:basis_quota] if basis_quota > 0 else group)
            elif rel_type in diff_types:
                kept.extend(group[:diff_quota] if diff_quota > 0 else group)
            elif cap <= 0:
                kept.extend(group)
            else:
                # 每个关系类型先保底配额，再按原排序补满总配额：全局 top-N 会让
                # 低频关系（疾病→治疗方案、方案→药品）整类出局。
                kept.extend(group[:per_type_quota])
                rest.extend(group[per_type_quota:])
        rest.sort(key=lambda c: (c["trigger"], c["shared"]), reverse=True)
        other_kept = sum(1 for cand in kept if cand["type"] not in reserved_types)
        kept.extend(rest[: max(0, cap - other_kept)])
        kept.sort(key=lambda c: (c["trigger"], c["shared"]), reverse=True)
        logger.info(
            "relation candidates capped: %d -> %d (basis=%d, diff=%d, other=%d, per-type floor=%d)",
            len(candidates), len(kept),
            sum(1 for cand in kept if cand["type"] in basis_types),
            sum(1 for cand in kept if cand["type"] in diff_types),
            other_kept, per_type_quota,
        )
        candidates = kept
        return candidates

    async def _verify_relation_candidates(
        self,
        candidates: list[dict[str, Any]],
        relation_templates: list[dict[str, Any]],
        model: str,
    ) -> list[dict[str, Any]]:
        """LLM confirmation of local candidates. The model may only confirm/deny
        and retype within the pair's allowed relation codes — it can never
        invent endpoints, so direction/type mismatches are ruled out."""
        if not candidates:
            return []
        relation_desc = self.prompt_service._build_relation_descriptions(relation_templates)
        pair_allowed: dict[tuple[str, str], set[str]] = {}
        property_schemas = {}
        for rt in relation_templates:
            code, source, target = relation_template_key(rt)
            if code:
                pair_allowed.setdefault((source, target), set()).add(code)
                property_schemas[(code, source, target)] = relation_property_schema(rt)
        batch_size = max(1, int(self._get_config("graph_relation_verify_batch", 12)))
        batches = [candidates[i : i + batch_size] for i in range(0, len(candidates), batch_size)]

        async def verify_batch(cands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            system, prompt = self.prompt_service.build_graph_relation_verify_prompt(
                cands, relation_desc,
            )
            try:
                async with self._llm_gate:
                    try:
                        result_text = await self.llm._chat(
                            prompt, system=system, model=model, temperature=0.0,
                            max_tokens=2560, json_mode=True, allow_partial=True,
                        )
                    except LLMTransientError:
                        self._llm_gate.on_failure()
                        raise
                # 回归背景：验证轻调用成功后也计量 on_success（与 on_failure
                # 对称），避免门收缩后恢复迟钝；锁外调用保障安全。
                self._llm_gate.on_success()
                try:
                    data = SchemaValidator.parse_llm_json(result_text)
                except ValueError:
                    data = self._salvage_truncated_identify_json(result_text)
                    if data is None:
                        raise
            except Exception as exc:
                logger.warning("relation verify batch failed (%d candidates): %s", len(cands), exc)
                return []
            items = data.get("items") if isinstance(data, dict) else None
            if not isinstance(items, list):
                return []
            confirmed: list[dict[str, Any]] = []
            for item in items:
                if not isinstance(item, dict) or not item.get("confirmed"):
                    continue
                try:
                    idx = int(item.get("index")) - 1
                except (TypeError, ValueError):
                    continue
                if not (0 <= idx < len(cands)):
                    continue
                cand = cands[idx]
                allowed = pair_allowed.get((cand["src_label"], cand["tgt_label"]), set())
                rel_type = str(item.get("type") or cand["type"]).strip()
                if allowed and rel_type not in allowed:
                    rel_type = cand["type"]
                
                properties = item.get("properties") or {}
                if not isinstance(properties, dict):
                    properties = {}
                fields = relation_fields_for_edge(
                    property_schemas, rel_type, cand["src_label"], cand["tgt_label"],
                ) or {}
                clean_props = {
                    code: properties[code] for code, schema in fields.items()
                    if code in properties and valid_relation_property(properties[code], schema)
                }
                if rel_type in {"DISEASE_HAS_LAB_BASIS", "DISEASE_HAS_EXAM_BASIS"}:
                    # 回归 2026-11：clean_props 只认 schema 声明字段，验证
                    # 提示词明确要求模型给出 reference_range（LAB 依据的
                    # 参考区间），却被白名单外丢弃导致 100% 丢失——与
                    # direction/polarity 同类特批透传。
                    if "reference_range" in properties:
                        clean_props["reference_range"] = str(properties["reference_range"]).strip()
                    # 回归 2026-11：方向/极性只 upper() 不验取值域，中文
                    # 方向值（如"升高"）入库同步业务库后 recommendBasis
                    # 匹配不到方向而失效。upper() 后不在枚举内即丢弃。
                    if "direction" in properties:  # LAB
                        _dir = str(properties["direction"]).upper()
                        if _dir in {"HIGH", "LOW"}:
                            clean_props["direction"] = _dir
                    if "polarity" in properties:  # EXAM
                        _pol = str(properties["polarity"]).upper()
                        if _pol in {"POS", "NEG"}:
                            clean_props["polarity"] = _pol
                    if "role" in properties:
                        clean_props["role"] = str(properties["role"]).upper()
                    if "strength" in properties:
                        try:
                            clean_props["strength"] = float(properties["strength"])
                        except (TypeError, ValueError):
                            clean_props["strength"] = 0.5  # 默认中等强度
                    if "evidence_text" in properties:
                        clean_props["evidence_text"] = str(properties["evidence_text"])
                elif rel_type in differential_relation_codes():
                    prio = str(properties.get("priority") or "").strip().upper()
                    clean_props["priority"] = prio if prio in {"MUST_RULE_OUT", "COMMON"} else "COMMON"
                    for field_key in ("overlap_points", "diff_points", "key_tests", "evidence_text", "source_name"):
                        val = str(properties.get(field_key) or "").strip()
                        if val:
                            clean_props[field_key] = val
                confirmed.append({
                    "start": cand["start"], "type": rel_type, "end": cand["end"],
                    # 模型逐字摘录的原文优先；没给就退回候选生成的共现片段。
                    # 两者都不算"编造"，但只有原文原句能当依据展示。
                    "evidence": str(item.get("evidence") or cand.get("evidence") or ""),
                    "confidence": 0.9,
                    "verified_candidate": True,
                    "properties": clean_props or None,
                })
            return confirmed

        results = await self._gather_bounded(
            [verify_batch(b) for b in batches],
            self._get_config("llm_extract_max_concurrency", 8),
        )
        verified: list[dict[str, Any]] = []
        for r in results:
            if isinstance(r, list):
                verified.extend(r)
        return verified

    async def _extract_differential_relations(
        self,
        merged: dict[str, Any],
        chunks: list[dict[str, Any]],
        relation_templates: list[dict[str, Any]],
        model: str,
        focus_ctx: dict[str, set[str]] | None = None,
    ) -> int:
        """Dedicated pollution-free extraction of Disease -> Disease differential relations.

        Only runs on chunks explicitly mentioning differential diagnosis; adds
        target diseases as lightweight `_differential_ref` nodes (empty props) so
        main-disease extraction remains unpolluted.
        """
        if not chunks or not relation_templates:
            return 0
        has_diff_tpl = any(
            relation_template_key(rt)[0] == DIFFERENTIAL_RELATION_CODE
            for rt in relation_templates
        )
        if not has_diff_tpl:
            return 0

        nodes = merged.get("nodes") or []
        if focus_ctx is not None:
            source_diseases = sorted(self._focus_disease_names(nodes, focus_ctx))
        else:
            source_diseases = []
            seen_src: set[str] = set()
            for node in nodes:
                if str(node.get("label") or "").strip() != "Disease" or node.get("_differential_ref"):
                    continue
                name = str(node.get("name") or "").strip()
                norm = re.sub(r"\s+", "", name).casefold()
                if name and norm not in seen_src:
                    seen_src.add(norm)
                    source_diseases.append(name)
        if not source_diseases:
            return 0

        chunk_roles = classify_chunk_roles(chunks)
        diff_tree_chunks = chunk_roles["differential"]
        scored_chunks: list[tuple[int, int, dict[str, Any]]] = []
        for idx, chunk in enumerate(chunks):
            sec = str(chunk.get("section_title") or "")
            body = str(chunk.get("content") or "")
            in_diff_tree = 2 if idx in diff_tree_chunks else 0
            sec_hit = 1 if _DIFFERENTIAL_CHUNK_RE.search(sec) else 0
            body_hit = 1 if _DIFFERENTIAL_CHUNK_RE.search(body) else 0
            score = max(in_diff_tree, sec_hit)
            if score or body_hit:
                scored_chunks.append((score, -idx, chunk))
        if not scored_chunks:
            return 0
        scored_chunks.sort(key=lambda item: (item[0], item[1]), reverse=True)
        diff_chunks = [item[2] for item in scored_chunks[:10]]

        system, prompt = self.prompt_service.build_graph_differential_extract_prompt(
            source_diseases, diff_chunks,
        )
        try:
            async with self._llm_gate:
                try:
                    result_text = await self.llm._chat(
                        prompt, system=system, model=model, temperature=0.0,
                        max_tokens=2560, json_mode=True, allow_partial=True,
                    )
                except LLMTransientError:
                    self._llm_gate.on_failure()
                    raise
            self._llm_gate.on_success()
            try:
                data = SchemaValidator.parse_llm_json(result_text)
            except ValueError:
                data = self._salvage_truncated_identify_json(result_text)
                if data is None:
                    raise
        except Exception as exc:
            logger.warning("differential relation extraction failed: %s", exc)
            return 0

        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list) or not items:
            return 0

        src_by_norm = {re.sub(r"\s+", "", s).casefold(): s for s in source_diseases}
        existing_diseases_by_norm = {
            re.sub(r"\s+", "", str(n.get("name") or "")).casefold(): str(n.get("name") or "").strip()
            for n in nodes
            if str(n.get("label") or "").strip() == "Disease" and str(n.get("name") or "").strip()
        }
        existing_rels = {
            (
                str(r.get("start") or "").strip(),
                str(r.get("type") or "").strip(),
                str(r.get("end") or "").strip(),
            )
            for r in (merged.get("relationships") or [])
        }
        added = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_src = str(item.get("source_disease") or "").strip()
            raw_tgt = str(item.get("target_disease") or "").strip()
            src_canon = src_by_norm.get(re.sub(r"\s+", "", raw_src).casefold())
            if not src_canon and len(source_diseases) == 1 and not raw_src:
                src_canon = source_diseases[0]
            if not src_canon or not raw_tgt:
                continue
            tgt_norm = re.sub(r"\s+", "", raw_tgt).casefold()
            if not tgt_norm or tgt_norm == re.sub(r"\s+", "", src_canon).casefold():
                continue
            evidence_text = str(item.get("evidence_text") or "").strip()
            if not evidence_text:
                continue
            tgt_canon = existing_diseases_by_norm.get(tgt_norm, raw_tgt)
            if tgt_norm not in existing_diseases_by_norm:
                existing_diseases_by_norm[tgt_norm] = tgt_canon
                nodes.append({
                    "label": "Disease",
                    "name": tgt_canon,
                    "properties": {},
                    "_differential_ref": True,
                })
                info_key = ("Disease", re.sub(r"\s+", "", tgt_canon))
                self._graph_entity_info.setdefault(info_key, {
                    "label": "Disease",
                    "name": tgt_canon,
                    "evidence": evidence_text[:200],
                    "section": str(item.get("source_name") or "")[:100],
                    "mentions": 1,
                    "candidate_score": 0.7,
                })
            triple = (src_canon, DIFFERENTIAL_RELATION_CODE, tgt_canon)
            if triple in existing_rels:
                continue
            existing_rels.add(triple)
            prio = str(item.get("priority") or "").strip().upper()
            props: dict[str, Any] = {
                "priority": prio if prio in {"MUST_RULE_OUT", "COMMON"} else "COMMON",
                "evidence_text": evidence_text,
            }
            for field_key in ("overlap_points", "diff_points", "key_tests", "source_name"):
                val = str(item.get(field_key) or "").strip()
                if val:
                    props[field_key] = val
            merged.setdefault("relationships", []).append({
                "start": src_canon,
                "type": DIFFERENTIAL_RELATION_CODE,
                "end": tgt_canon,
                "evidence": evidence_text,
                "confidence": 0.9,
                "properties": props,
            })
            added += 1
        return added

    async def _extract_graph_entities_batch(
        self,
        retriever: EvidenceRetriever,
        payload: dict[str, Any],
        node_classes: list[dict[str, Any]],
        relation_templates: list[dict[str, Any]],
        entities: list[dict[str, str]],
        model: str,
        focus_diseases: list[str] | None = None,
    ) -> dict[str, Any]:
        """Extract a batch of entities and their direct relationships in one focused LLM call."""
        if len(entities) == 1:
            return await self._extract_graph_entity(
                retriever, payload, node_classes, relation_templates, entities[0], model,
                focus_diseases=focus_diseases,
            )

        fields = []
        evidence_dict = {}
        focus_lines = []
        batch_labels = {e["label"] for e in entities}
        for entity in entities:
            name = entity["name"]
            label = entity["label"]
            field = FieldQuery(
                f"{label}:{name}", name, "property",
                f"{name} {label} 治疗 诊断 用药 检查 症状 并发症 关系 定义",
            )
            fields.append(field)
            evidence_dict[field.field_id] = retriever.retrieve(field, top_k=6)
            focus_lines.append(f"- 实体「{name}」（类型 {label}）")

        source = build_evidence_text(
            fields, evidence_dict,
            self.settings.llm_retrieval_max_context_chars,
        )
        focus = "本次抽取聚焦以下实体及其直接关联的节点和关系：\n" + "\n".join(focus_lines)
        if focus_diseases:
            focus += (
                f"\n\n【病种聚焦约束】目标病种：{'、'.join(focus_diseases)}（含其亚型与同义缩写）。"
                "仅抽取原文明确归属于目标病种的属性、诊断依据、症状、治疗、用药和并发症。"
                "其他疾病只可作为与目标病种直接相关的关系端点，省略其属性和独立诊疗。"
                "每条关系附原文逐字引句；未找到目标病种时返回空节点和空关系。"
            )

        # Prune relation templates: keep templates where source or target matches any batch label
        pruned_relations = [
            rt for rt in relation_templates
            if (rt.get("sourceClassCode") or rt.get("source_class_code")) in batch_labels
            or (rt.get("targetClassCode") or rt.get("target_class_code")) in batch_labels
        ] or relation_templates

        return await self._llm_graph_segment(
            f"{focus}\n\n{source}", payload, node_classes, pruned_relations, model
        )

    async def _extract_graph_entity(
        self,
        retriever: EvidenceRetriever,
        payload: dict[str, Any],
        node_classes: list[dict[str, Any]],
        relation_templates: list[dict[str, Any]],
        entity: dict[str, str],
        model: str,
        focus_diseases: list[str] | None = None,
    ) -> dict[str, Any]:
        """Extract one entity and its direct relationships from focused evidence."""
        name = entity["name"]
        label = entity["label"]
        field = FieldQuery(
            f"{label}:{name}", name, "property",
            f"{name} {label} 治疗 诊断 用药 检查 症状 并发症 关系 定义",
        )
        evidence = retriever.retrieve(field, top_k=10)
        source = build_evidence_text(
            [field], {field.field_id: evidence},
            self.settings.llm_retrieval_max_context_chars,
        )
        focus = f"本次抽取聚焦实体「{name}」（类型 {label}）：只提取与该实体直接相关的节点和关系。"
        if focus_diseases:
            focus += (
                f"\n【病种聚焦约束】目标病种：{'、'.join(focus_diseases)}（含其亚型与同义缩写）。"
                "不要为仅在鉴别诊断中提及的旁系疾病发散抽取其自身诊疗/依据边。"
            )

        # Prune relation templates for single entity
        pruned_relations = [
            rt for rt in relation_templates
            if (rt.get("sourceClassCode") or rt.get("source_class_code")) == label
            or (rt.get("targetClassCode") or rt.get("target_class_code")) == label
        ] or relation_templates

        return await self._llm_graph_segment(
            f"{focus}\n\n{source}", payload, node_classes, pruned_relations, model
        )

    async def _llm_graph_segment(
        self, text: str, payload: dict[str, Any], node_classes: list[dict[str, Any]], relation_templates: list[dict[str, Any]], model: str,
    ) -> dict[str, Any]:
        system, prompt = self.prompt_service.build_graph_prompt(
            template_payload=payload,
            node_classes=node_classes,
            relation_templates=relation_templates,
            document_text=text,
        )
        compiled = compile_graph_schema(node_classes, relation_templates) if self._get_config("llm_json_schema", False) else None
        validator = SchemaValidator(compiled)
        data: dict[str, Any] | None = None
        errors: list[dict[str, str]] = []
        for attempt in range(2):  # one self-healing retry on parse/schema errors
            try:
                result_text = await self.llm._chat(
                    prompt, system=system, model=model, temperature=0.0,
                    max_tokens=self._get_config("llm_extract_max_tokens", 4096),
                    json_mode=True, json_schema=compiled,
                )
                data = SchemaValidator.parse_llm_json(result_text)
                # The model mixes className ("疾病") with classCode ("Disease")
                # and Chinese relation names with codes; canonicalize before
                # validation/merge so one type never splits into labels.
                data = normalize_graph_output(node_classes, relation_templates, data)
            except LLMTransientError as exc:
                # Network/rate-limit failures: transport retries are
                # exhausted; shrink concurrency and fail fast (no repair).
                self._llm_gate.on_failure()
                raise RuntimeError(f"LLM 图谱抽取失败（不降级）: {exc}") from exc
            except LLMProviderError as exc:
                raise RuntimeError(f"LLM 图谱抽取失败（不降级）: {exc}") from exc
            except ValueError as exc:
                if attempt == 0:
                    logger.warning("graph extract JSON parse failed; retrying with a self-healing prompt (model=%s)", model)
                    prompt += "\n\n上一次响应不是合法 JSON 对象。请重新执行原任务，只输出完整、合法的 JSON 对象，不要输出解释、Markdown 或思考过程。"
                    continue
                raise RuntimeError(f"LLM 图谱抽取失败（不降级）: {exc}") from exc
            except Exception as exc:
                raise RuntimeError(f"LLM 图谱抽取失败（不降级）: {exc}") from exc
            errors = validator.validate(data)
            if not errors:
                self._llm_gate.on_success()
                break
            logger.warning(
                "graph extract validation failed (attempt %s/2): %s",
                attempt + 1, errors[:5],
            )
            prompt = prompt + "\n\n" + validator.repair_prompt(errors)

        if data is None:
            raise RuntimeError("LLM 图谱抽取返回空结果（不降级，请检查提示词与模型输出）")
        if errors:
            detail = "; ".join(f"{e['path']}: {e['message']}" for e in errors[:5])
            raise RuntimeError(f"LLM 图谱抽取结果校验失败（不降级）: {detail}")
        return {"nodes": data.get("nodes") or [], "relationships": data.get("relationships") or []}

    @staticmethod
    def _merge_graph(results: list[dict[str, Any]]) -> dict[str, Any]:
        """Merge per-entity graph results.

        Nodes dedup by (label, name); properties from later results are merged
        in without overwriting existing values. Relationships dedup by
        (start, type, end).
        """
        from app.services.clinical_support import preserve_claims

        node_map: dict[tuple[str, str], dict[str, Any]] = {}
        rels: list[dict[str, Any]] = []
        rel_index: dict[tuple[str, str, str], int] = {}
        seen: set[tuple[str, str, str]] = set()
        for r in results:
            for n in r.get("nodes", []):
                label = str(n.get("label", ""))
                name = str(n.get("name", ""))
                if not name:
                    continue
                key = (label, name)
                if key in node_map:
                    props = node_map[key].setdefault("properties", {})
                    for k, v in (n.get("properties") or {}).items():
                        if v and k not in props:
                            props[k] = v
                else:
                    node_map[key] = {
                        "label": label, "name": name,
                        "properties": dict(n.get("properties") or {}),
                    }
            for rel in r.get("relationships", []):
                key = (
                    str(rel.get("start", "")),
                    str(rel.get("type", "")),
                    str(rel.get("end", "")),
                )
                if key not in seen:
                    seen.add(key)
                    rel_index[key] = len(rels)
                    rels.append(rel)
                    continue
                # 同一条关系重复出现：保留带原文引句的那条（证据优先于顺序）
                existing = rels[rel_index[key]]
                if preserve_claims(existing, rel):
                    continue
                preferred, other = existing, rel
                if not str(existing.get("evidence") or "").strip() and str(
                    rel.get("evidence") or ""
                ).strip():
                    preferred, other = rel, existing
                properties = {}
                for edge in (other, preferred):
                    values = edge.get("properties")
                    if isinstance(values, dict):
                        properties.update({code: value for code, value in values.items()
                                           if value is not None and value != ""})
                rels[rel_index[key]] = {**preferred, "properties": properties} if properties else preferred
        return {"nodes": list(node_map.values()), "relationships": rels}

    def _graph_relation_quality(
        self,
        rel: dict[str, Any],
        start_id: str,
        end_id: str,
        name_label: dict[str, str],
        rel_codes: set[str],
        rel_pairs: dict[str, set[tuple[str, str]]],
    ) -> tuple[float, list[str]]:
        """Score one relationship: 结构合规 0.6（端点 0.25 / 类型 0.2 / 方向 0.15）
        + 原文引句 0.4（由 pass 2 决定，这里只算结构分）。

        改口径的原因：早前结构项给满 0.35/0.25/0.4、pass 2 又加 0.4 补偿，
        结果所有合规关系一律 1.0，分数完全没有区分度。现在结构分封顶 0.6，
        是否 1.0 只取决于这条关系有没有 LLM 给出的原文引句——关系的价值本来
        就是"合规 + 有依据"两件事，不造假的连续分。
        """
        flags: list[str] = []
        score = 0.0
        s_name = str(rel.get("start", "")).strip()
        e_name = str(rel.get("end", "")).strip()
        rel_type = str(rel.get("type", "")).strip()
        if start_id and end_id:
            score += 0.25
        else:
            flags.append("endpoint_missing")
        if rel_codes and rel_type:
            if rel_type in rel_codes:
                score += 0.20
                s_label = name_label.get(s_name, "")
                e_label = name_label.get(e_name, "")
                pairs = rel_pairs.get(rel_type, set())
                if s_label and e_label and (s_label, e_label) in pairs:
                    score += 0.15
                elif s_label and e_label:
                    flags.append("direction_mismatch")
                else:
                    score += 0.08
            else:
                flags.append("unknown_relation_type")
        elif rel_type:
            # No template type system available: accept the relation type as-is.
            score += 0.30
        return round(score, 3), flags
