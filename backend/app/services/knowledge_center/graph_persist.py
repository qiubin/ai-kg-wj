"""GraphPersistMixin：图谱落库（归一→同码归并→字典挂码→溯源→状态结算）。"""

import logging
import re
import uuid
from functools import lru_cache
from typing import Any

from app.db.database import utc_now
from app.services.clinical_support import (
    assessment, canonical_claims, check_source_scope, disjoint_conditions, intervention_mentioned, scope_details, source_heading, therapeutic,
)
from app.services.clinical_verifier import verifier_flag
from app.services.recommendation_evidence import (
    plan_population_unverified,
    RELATION_REVIEW_FLAGS, source_context_flags, other_disease_section, relation_support_flags, table_quote_body,
)
from app.services.knowledge_center.graph_consolidation import (
    ensure_source_tables_exist,
    find_canonical_node,
    find_canonical_rel,
    load_doc_meta_map,
    reduce_node,
    reduce_rel,
    upsert_node_source,
    upsert_rel_source,
)
from app.services.knowledge_center.normalization import (
    normalize_graph_output,
    resolve_relation_cn_name,
)
from app.templating.graph_relation_properties import (
    relation_fields_for_edge,
    relation_property_schema,
    relation_template_key,
    valid_relation_property,
)

logger = logging.getLogger("zoe-cdss")


class GraphPersistMixin:
    _DRUG_EDGE_TYPES = frozenset({
        "HAS_DRUG",
        "DISEASE_HAS_INDICATED_DRUG",
        "DISEASE_HAS_CONTRAINDICATED_DRUG",
        "TREATMENT_PALN_HAS_DRUG",
        "EXAM_PLAN_HAS_DRUG",
    })
    _POSITIVE_DRUG_EDGE_TYPES = frozenset({
        "HAS_DRUG",
        "DISEASE_HAS_INDICATED_DRUG",
        "TREATMENT_PALN_HAS_DRUG",
        "EXAM_PLAN_HAS_DRUG",
    })
    _CONTRA_POPULATION_EDGE_TYPE = "DRUG_CONTRAINDICATED_FOR_POPULATION_STRATUM"
    _RECOMMEND_TONE_RE = re.compile(
        r"应(?:尽早|给予|使用|服用|口服)|推荐(?:使用|应用|给予|采用)|建议(?:使用|应用|给予|口服)|首选|应考虑(?:使用|应用|给予)"
    )
    _HEADING_LIKE_MAX_LEN = 14
    _SENTENCE_PUNCT_RE = re.compile(r"[。；;！？]")
    _CHECKBOX_RE = re.compile(r"[□☐☑]")
    _BARE_HEADING_RE = re.compile(
        r"^\s*(?:[（(]?[一二三四五六七八九十\d]+[）)．.、，,：:\s]|第[一二三四五六七八九十\d]+[章节部分条])"
    )
    _LIST_ITEM_LABELS = frozenset({
        "Disease", "ICD10", "Symptom", "Complication", "Drug",
        "Check", "LabCheck", "ExamBasis", "LabBasis",
        "Operation", "Treatment", "AdverseReaction",
    })
    _ENUM_SEPARATOR_RE = re.compile(r"[、，,]")
    _SLASH_LIST_LABELS = frozenset({
        "Disease", "Symptom", "Complication", "Drug", "ExamBasis", "LabBasis",
    })
    _EXPLICIT_CONTRAST_RE = re.compile(r"而不是|而非")

    @staticmethod
    def _name_after_contrast(quote: str, name: str) -> bool:
        from app.services.dict_matcher import _norm

        def _keys(surface: str) -> set[str]:
            norm = _norm(surface)
            if not norm:
                return set()
            from app.services.dict_matcher import _DRUG_DOSAGE_SUFFIX_RE

            no_form = _norm(_DRUG_DOSAGE_SUFFIX_RE.sub("", surface))
            no_salt = re.sub(r"(?:钠|钾|钙|镁|锌|酯)$", "", no_form)
            return {k for k in (norm, no_form, no_salt) if len(k) >= 3}

        name_keys = _keys(name)
        if not name_keys:
            return False
        for contrast in GraphPersistMixin._EXPLICIT_CONTRAST_RE.finditer(quote):
            tail = _norm(quote[contrast.end():contrast.end() + 24])
            head = tail[:16]
            for key in name_keys:
                if key in head or head.startswith(key):
                    return True
        return False

    @classmethod
    def _is_heading_like_quote(cls, quote: str) -> bool:
        stripped = str(quote or "").strip()
        if not stripped:
            return False
        if cls._CHECKBOX_RE.search(stripped):
            return True
        if "\t" in stripped:
            return False
        return (
            len(stripped) <= cls._HEADING_LIKE_MAX_LEN
            and cls._BARE_HEADING_RE.match(stripped) is not None
            and not cls._SENTENCE_PUNCT_RE.search(stripped)
        )

    def _relation_counter_evidence_flags(
        self,
        rel_type: str,
        quote: str,
        end_label: str,
        end_name: str,
    ) -> list[str]:
        flags: list[str] = []
        rel_type = str(rel_type or "").strip()
        quote = str(quote or "")
        if not quote.strip():
            return flags
        if self._is_heading_like_quote(quote):
            flags.append("quote_not_sentence")
        end_name = str(end_name or "").strip()
        if rel_type in self._DRUG_EDGE_TYPES and end_name:
            try:
                from app.services.dict_matcher import _SCAN_CATEGORY_STOPWORDS, _norm

                drug_stops = _SCAN_CATEGORY_STOPWORDS.get("drug") or frozenset()
                key = _norm(end_name)
                if key and (key in drug_stops or any(stop in key for stop in drug_stops if len(stop) >= 3)):
                    flags.append("drug_edge_non_drug_target")
            except Exception:
                pass
        if rel_type in self._POSITIVE_DRUG_EDGE_TYPES and end_name:
            if self._EXPLICIT_CONTRAST_RE.search(quote) and self._name_after_contrast(quote, end_name):
                flags.append("drug_edge_negated_in_quote")
        if rel_type == self._CONTRA_POPULATION_EDGE_TYPE and self._RECOMMEND_TONE_RE.search(quote):
            flags.append("polarity_reversed_in_quote")
        return flags

    def _node_counter_evidence_label(self, node: dict[str, Any]) -> str | None:
        label = str(node.get("label") or "").strip()
        name = str(node.get("name") or "").strip()
        if label != "Complication" or not name:
            return None
        code = str(node.get("dict_term_code") or node.get("code") or "").strip()
        if not code:
            return None
        try:
            from app.services.dict_matcher import is_icd10_r_symptom_code

            return "Symptom" if is_icd10_r_symptom_code(code) else None
        except Exception:
            return None

    def _multi_item_node_flag(self, node: dict[str, Any]) -> bool:
        label = str(node.get("label") or "").strip()
        name = str(node.get("name") or "").strip()
        if not name or label not in self._LIST_ITEM_LABELS:
            return False
        if self._ENUM_SEPARATOR_RE.search(name):
            return True
        return label in self._SLASH_LIST_LABELS and "/" in name

    def _persist_graph(
        self,
        doc_id: str,
        parsed: dict[str, Any],
        node_classes: list[dict[str, Any]] | None = None,
        relation_templates: list[dict[str, Any]] | None = None,
        entity_info: dict[tuple[str, str], dict[str, Any]] | None = None,
        pack_categories: list[str] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        # Final safety net: canonicalize labels/types for any path that did
        # not go through _llm_graph_segment (prioritizing current template definitions).
        # ⚠️ normalize_graph_output 只返回 {nodes, relationships}，会把 _document_text 丢掉；
        # 而下面字典锚定（dict_text）和缩写别名合并都依赖它 —— 不在这里保回来，
        # 字典锚定等于拿空正文跑，has_code 恒 false、同码节点也不会合并。
        _doc_text = str((parsed or {}).get("_document_text") or "")
        standalone = bool((parsed or {}).get("_standalone_template") and node_classes and not relation_templates)
        template_labels = {c.get("classCode") or c.get("code") or c.get("label") for c in node_classes or []}
        parsed = normalize_graph_output(node_classes or [], relation_templates or [], parsed)
        if _doc_text:
            parsed["_document_text"] = _doc_text

        # 依据类先归位，再进下面的同名折叠：同一个名字被模型标成 LabCheck+LabBasis
        # （cTn、肌酸激酶同工酶）或 LabBasis+ExamBasis（ST段抬高）时，折叠会把
        # 依据标签吃掉，依据边随即 endpoint_missing 被拒。
        try:
            merged_alias = self._merge_abbreviation_aliases(parsed, str(parsed.get("_document_text") or ""))
            if merged_alias:
                logger.info("abbreviation alias merge: %d node(s) folded", merged_alias)
            canonicalized = self._canonicalize_basis_names(parsed)
            if canonicalized:
                logger.info("basis name canonicalized: %d node(s)", canonicalized)
            exam_canonicalized = self._canonicalize_exam_basis_names(parsed, doc_id)
            if exam_canonicalized:
                logger.info("exam basis names -> canonical: %d node(s)", exam_canonicalized)
            relabeled = self._normalize_basis_labels(parsed, allowed_labels=template_labels)
            if relabeled:
                logger.info("basis label guard: relabeled %d node(s)", relabeled)
            repointed = self._repoint_basis_start(parsed)
            if repointed:
                logger.info("basis start repoint: %d relation(s) -> 主疾病", repointed)
        except Exception as exc:
            logger.warning("basis normalization skipped (non-fatal): %s", exc)
        nodes = []
        relationships = []
        now = utc_now()
        node_map: dict[str, str] = {}
        expected_map = self._class_expected_props(node_classes or [])
        # 根类按本次模板的关系推导：选哪个模板，就按哪个模板的树来挂。
        root_classes = self._graph_root_classes(relation_templates or [])
        entity_info = entity_info or {}
        # 依据边（2026-11 图谱单源）在业务侧读的是**边属性**：direction/polarity
        # 等由模型写在依据节点属性上，落边时提升到边，避免同步出去的依据边只有
        # 端点没有方向（CDSS recommendBasis 的 WHERE 会因此永远匹配不上）。
        basis_edge_prop = {
            "DISEASE_HAS_LAB_BASIS": "direction",
            "DISEASE_HAS_EXAM_BASIS": "polarity",
        }

        # 字典实体链接：抽取节点 → 本地字典镜像（AC 自动机，零 LLM）。
        # 命中结果写入 dict_code/dict_term_code 列和 properties，同步期
        # 直接消费标准编码，不再回查业务库。
        dict_matches: dict[str, Any] = {}
        dict_text = ""
        matcher: Any = None
        try:
            from app.services import dict_local_synonyms
            from app.services.dict_matcher import get_dict_matcher

            sections = parsed.get("_document_text") or ""
            dict_text = str(sections)[:400_000]
            if bool(self._get_config("dict_auto_register_synonyms", True)):
                try:
                    dict_local_synonyms.auto_register_document_synonyms(
                        self.db,
                        parsed.get("nodes") or [],
                        doc_text=dict_text,
                        categories=set(pack_categories) if pack_categories else None,
                    )
                except Exception as exc:
                    logger.debug("auto document synonym registration skipped: %s", exc)
            matcher = get_dict_matcher(self.db)
            link_targets = [
                {
                    "id": f"{str(n.get('label',''))}|{str(n.get('name',''))}",
                    "label": str(n.get("label", "")),
                    "name": str(n.get("name", "")),
                }
                for n in (parsed.get("nodes") or [])
                if str(n.get("name", "")).strip()
            ]
            dict_matches = matcher.match_nodes(
                link_targets, dict_text,
                category_whitelist=set(pack_categories) if pack_categories else None,
            )
        except Exception as exc:  # 字典链接是增强，绝不让它失败抽取
            logger.warning("dict matching skipped: %s", exc)
        lab_samples = []
        if any(n.get("label") in {"LabBasis", "LabCheck"} for n in parsed.get("nodes") or []):
            from app.services.dict_candidates import load_sample_terms, resolve_lab_matches, sample_for_quote

            try:
                lab_samples = load_sample_terms(self.db)
                resolve_lab_matches(self.db, dict_matches, entity_info, lab_samples, _doc_text)
            except Exception:
                logger.exception("Cannot load specimen dictionary for document %s", doc_id)
        if dict_matches:
            from app.services.dict_candidates import reuse_reviewed_matches

            try:
                reuse_reviewed_matches(self.db, doc_id, dict_matches, entity_info, lab_samples, pack_categories)
            except Exception:
                logger.exception("Cannot reuse reviewed dictionary matches for document %s", doc_id)
        # ── graph quality gates (graph-only config; knowledge uses llm_*) ──
        min_node_q = float(self._get_config("graph_min_node_quality", 0.6))
        reject_node_q = float(self._get_config("graph_reject_node_quality", 0.3))
        # graph_min_relation_quality 不再作为入图门槛：关系状态只看结构合法性
        # （类型在模板内 + 方向正确 + 端点存在），分数只反映有没有原文引句。

        rel_codes: set[str] = set()
        rel_pairs: dict[str, set[tuple[str, str]]] = {}
        property_schemas = {}
        for rt in relation_templates or []:
            code, source, target = relation_template_key(rt)
            if code:
                rel_codes.add(code)
                rel_pairs.setdefault(code, set()).add((source, target))
                property_schemas[(code, source, target)] = relation_property_schema(rt)
        declared_edge_keys = {code for fields in property_schemas.values() for code in fields}

        parsed_nodes = parsed.get("nodes") or []
        # 影像所见名称轻度空白归一化（如 "左室壁厚度 ≥ 15 mm" → "左室壁厚度≥15mm"），
        # 在跨类同名折叠之前跑，避免同阈值因空格差异拆成重复节点。
        self._normalize_imageology_names(parsed_nodes, parsed.get("relationships") or [])

        # 跨类同名归一：同一实体被分片判成多类别（"蛋白尿"=Disease+Symptom+
        # Complication 三节点）时按类别优先级折叠为一个——医学本体强的类别
        # 优先，其余节点的非空属性并入幸存者，关系端点名不变自然指向它。
        parsed_nodes = self._fold_same_name_nodes(parsed_nodes)
        name_label: dict[str, str] = {
            str(n.get("name", "")): str(n.get("label", "")) for n in parsed_nodes if n.get("name")
        }

        # ── 同码归并（必须在关系评分前：端点名字要先归一）─────────────
        # 同一个字典码 = 业务字典认定了是同一个实体（AMI 与 急性心肌梗死 都
        # 命中 I21.900）。识别按字面会各建一个节点，这里按码并成一个：保留
        # 证据/属性更全、名称更规范的那个，其余名字记为别名，关系端点重定向。
        # 明确不做：不同码的上下位（心肌梗死 I21.900x011 ≠ 急性心肌梗死
        # I21.900）——码不同就不合并，亚型知识不会挂到泛称上。
        code_members: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for node in parsed_nodes:
            node_name = str(node.get("name", "")).strip()
            if not node_name:
                continue
            match = dict_matches.get(f"{str(node.get('label', ''))}|{node_name}")
            if match is None or not match.term_code:
                continue
            # 同码合并必须限定**同标签**：否则 Disease 与 ExamBasis 命中同一字典码时
            # 会被合并成一个节点（实测 `ST段抬高` 被并进 `急性ST段抬高型心肌梗死`，
            # 依据节点的 polarity/evidence_text 被搬进疾病节点，依据边全部消失）。
            code_members.setdefault(
                (match.dict_code, match.term_code, str(node.get("label", "")).strip()), []
            ).append(node)

        _MERGE_LABEL_RANK = {
            "Disease": 0, "StandardDiagnosis": 0, "Complication": 1, "Symptom": 2,
            "Drug": 3, "Treatment": 4, "TREATMENT_PALN": 4, "Check": 5,
            "LabCheck": 6, "Operation": 7, "VITAL_SIGNS": 8, "Alias": 9,
        }

        def _survivor_key(node: dict[str, Any]) -> tuple[int, int, int, int]:
            name = str(node.get("name", ""))
            props = node.get("properties") or {}
            info = entity_info.get((str(node.get("label", "")), name)) or {}
            return (
                _MERGE_LABEL_RANK.get(str(node.get("label", "")), 9),
                -sum(1 for v in props.values() if str(v or "").strip()),
                -len(str(info.get("evidence") or "")),
                -len(name),
            )

        name_redirect: dict[str, str] = {}
        merge_aliases: dict[tuple[str, str], list[str]] = {}
        for members in code_members.values():
            if len(members) < 2:
                continue
            survivor = sorted(members, key=_survivor_key)[0]
            survivor_name = str(survivor.get("name", "")).strip()
            survivor_label = str(survivor.get("label", ""))
            survivor_props = survivor.get("properties")
            if not isinstance(survivor_props, dict):
                survivor_props = {}
                survivor["properties"] = survivor_props
            for member in members:
                member_name = str(member.get("name", "")).strip()
                if not member_name or member_name == survivor_name:
                    continue
                name_redirect[member_name] = survivor_name
                # 被并节点独有的属性并入存活节点（不覆盖已有值），避免"合并丢属性"
                for key, value in (member.get("properties") or {}).items():
                    if str(value or "").strip() and not str(survivor_props.get(key) or "").strip():
                        survivor_props[key] = value
                # 被并的名字记为别名，evidence_json.aliases 会落到资产库，
                # 审核页显示"已合并：AMI"可追溯
                merge_aliases.setdefault((survivor_label, survivor_name), []).extend(
                    [member_name, *[str(x) for x in (member.get("merged_aliases") or [])]]
                )
        for info_key, aliases in merge_aliases.items():
            info = entity_info.setdefault(info_key, {})
            existing = [str(x) for x in (info.get("merged_aliases") or [])]
            info["merged_aliases"] = list(dict.fromkeys(existing + aliases))
        if name_redirect:
            logger.info(
                "graph same-code merge: %d node(s) folded -> %s",
                len(name_redirect), name_redirect,
            )
            for rel in parsed.get("relationships") or []:
                start = str(rel.get("start", "")).strip()
                end = str(rel.get("end", "")).strip()
                rel["start"] = self._resolve_name_redirect(start, name_redirect)
                rel["end"] = self._resolve_name_redirect(end, name_redirect)

        # ── 字典归名：节点名收敛到标准词典名（挂码之后、关系评分之前）──
        # 同码归并只保证"同一个码一个节点"，存活节点用的仍是字面名
        # （STEMI / 溶栓治疗 / 替格瑞洛）。这里统一改成字典标准名，让图谱
        # 展示、按名查询、业务同步都落到标准词上；原名进 merged_aliases。
        try:
            canonical_renames = self._canonicalize_dict_names(
                parsed_nodes, dict_matches, entity_info, name_redirect, name_label,
            )
            if canonical_renames:
                logger.info(
                    "dict canonical names: %d node(s) -> %s",
                    len(canonical_renames), dict(canonical_renames),
                )
                for rel in parsed.get("relationships") or []:
                    start = str(rel.get("start", "")).strip()
                    end = str(rel.get("end", "")).strip()
                    rel["start"] = self._resolve_name_redirect(start, name_redirect)
                    rel["end"] = self._resolve_name_redirect(end, name_redirect)
        except Exception as exc:  # 归名是增强，失败不应该丢掉整份抽取
            logger.warning("dict canonical naming skipped (non-fatal): %s", exc)

        # 归名会造成新的跨标签同名（AMI(Disease) → 急性心肌梗死，撞上
        # Complication 里同名的节点）：再折一次，保证同名唯一，并刷新
        # name_label —— 关系方向判定按名字取类别，不刷新会拿旧类别。
        parsed_nodes = self._fold_same_name_nodes(parsed_nodes)
        for node in parsed_nodes:
            node_name = str(node.get("name", "")).strip()
            if node_name:
                name_label[node_name] = str(node.get("label", ""))

        # Pass 1: score relations first so node topology counts only include
        # relations that actually survive the relation gate. Endpoint ids are
        # resolved in pass 2 after node rows exist; every other component
        # (type legality, direction) is evaluated here.
        rel_counts: dict[str, int] = {}
        rel_evaluated: list[dict[str, Any]] = []
        for r in canonical_claims(parsed.get("relationships") or []):
            start_name = str(r.get("start", "")).strip()
            end_name = str(r.get("end", "")).strip()
            rel_type = str(r.get("type", "")).strip()
            rel_q, rel_flags = self._graph_relation_quality(
                r, "", "", name_label, rel_codes, rel_pairs,
            )
            # 方向错配（端点类型与模板对不上）的关系不得 active：
            # 它们是“降压药被误归 Disease”这类结构错误的直接产物
            direction_ok = "direction_mismatch" not in rel_flags
            type_ok = (not rel_codes) or rel_type in rel_codes
            # 状态只由结构是否合法决定（类型在模板内 + 方向对）；分数
            # 里那 0.4 的原文引句只用于排序/打标。之前用分数当门槛，
            # 会把"合规但没写引句"的关系误杀，而引句缺失并不改变关系成不成立。
            provisional_active = bool(rel_type) and direction_ok and type_ok
            if provisional_active:
                if start_name:
                    rel_counts[start_name] = rel_counts.get(start_name, 0) + 1
                if end_name:
                    rel_counts[end_name] = rel_counts.get(end_name, 0) + 1
            rel_evaluated.append({
                "rel": r, "start_name": start_name, "end_name": end_name,
                "rel_type": rel_type, "rel_q": rel_q, "rel_flags": rel_flags,
                "provisional_active": provisional_active,
            })

        # ── 溯源对齐：节点属性值 + 关系证据引句定位回原文 chunks ──
        # 结构化 evidence_json（mention + properties / quote spans），本地审核
        # 反查用；同步期由 BusinessSyncService 脱水为自包含 source/evidence。
        span_aligner = self._build_evidence_aligner(doc_id)
        _span_cache: dict[str, dict[str, Any] | None] = {}

        def _evidence_entry(value: Any) -> dict[str, Any] | None:
            """One aligned property/evidence record, or None (no source basis)."""
            if span_aligner is None:
                return None
            cleaned = str(value or "").strip()
            if not cleaned:
                return None
            if cleaned in _span_cache:
                cached = _span_cache[cleaned]
                return dict(cached) if cached is not None else None
            try:
                match = span_aligner.locate(cleaned)
            except Exception:  # 溯源是增强，绝不让它失败抽取
                _span_cache[cleaned] = None
                return None
            if match is None:
                _span_cache[cleaned] = None
                return None
            entry = {
                "chunk_index": match.chunk_index,
                "page_no": match.page_no,
                "section_title": match.section_title,
                "start": match.start,
                "end": match.end,
                "quote": match.quote,
                "score": match.score,
                "status": match.status,
            }
            _span_cache[cleaned] = entry
            return dict(entry)

        @lru_cache(maxsize=512)
        def _graded_evidence(text: str) -> dict[str, Any] | None:
            entry = _evidence_entry(text)
            if entry is None or span_aligner is None:
                return None
            return span_aligner.complete_recommendation(entry)

        @lru_cache(maxsize=256)
        def _continuation(text: str) -> dict[str, Any] | None:
            return span_aligner.locate_continuation(text) if span_aligner is not None else None

        def _expand_to_sentence(entry: dict[str, Any] | None) -> dict[str, Any] | None:
            """Extend a short span to its surrounding sentence(s) in the chunk.

            识别期 evidence 常是表格碎片或残句（"单纯夜间高血压 夜间血压"），
            展示没有可读上下文。按中文句读符（。；：！？\n）向两侧扩到完整
            句，保持 start/end 与 quote 一致，Modal 高亮与脱水同步受益。
            """
            if entry is None or span_aligner is None:
                return entry
            try:
                chunk = span_aligner.chunk_at(entry["chunk_index"])
            except Exception:
                return entry
            if not chunk:
                return entry
            text = str(chunk.get("content") or "")
            start, end = int(entry["start"]), int(entry["end"])
            if start >= len(text) or end > len(text) or start >= end:
                return entry
            breaks = "。；;！!？?\n"
            s = start
            while s > 0 and text[s - 1] not in breaks:
                s -= 1
            e = end
            while e < len(text) and text[e] not in breaks:
                e += 1
            if e < len(text) and text[e] in "。；;！!？?":
                e += 1  # 句读符并入引文
            if e - s <= (end - start):
                return entry
            expanded = text[s:e].strip()
            if not expanded or len(expanded) > 300:
                return entry
            s += len(text[s:e]) - len(text[s:e].lstrip())
            return {**entry, "start": s, "end": s+len(expanded), "quote": expanded}

        # 关系级证据反哺索引：许多节点在关系抽取阶段才出现（或归名后 entity_info 未带原文），
        # 导致有效节点被误标 no_evidence/source_section=''。提前收集结构合法关系的原文引句，
        # 当节点自身缺 mention 时，按「原文可对齐 > 命中节点名/别名 > 节点作为客体」优先回填。
        rel_quotes_by_node: dict[str, list[tuple[int, str]]] = {}
        for item in rel_evaluated:
            if not item.get("provisional_active"):
                continue
            rel_obj = item["rel"]
            rel_props_raw = rel_obj.get("properties") if isinstance(rel_obj.get("properties"), dict) else {}
            quote = str(rel_obj.get("evidence") or rel_props_raw.get("evidence_text") or "").strip()
            if not quote:
                continue
            s_name = item["start_name"]
            e_name = item["end_name"]
            if e_name:
                rel_quotes_by_node.setdefault(e_name, []).append((0, quote))
            if s_name and s_name != e_name:
                rel_quotes_by_node.setdefault(s_name, []).append((1, quote))

        def _cached_evidence_entry(text: str) -> dict[str, Any] | None:
            return _evidence_entry(text)

        def _backfill_mention_from_rels(
            node_name: str,
            node_props: dict[str, Any],
            aliases: list[str],
        ) -> tuple[str, str]:
            prop_ev = str((node_props or {}).get("evidence_text") or "").strip()
            prop_sec = str((node_props or {}).get("source_name") or "").strip()
            candidates: list[tuple[int, str, str]] = []
            seen_q: set[str] = set()
            if prop_ev:
                candidates.append((-1, prop_ev, prop_sec))
                seen_q.add(prop_ev)
            for role_prio, q in rel_quotes_by_node.get(node_name, ()):
                if q not in seen_q:
                    seen_q.add(q)
                    candidates.append((role_prio, q, ""))
            if not candidates:
                return "", ""
            terms = [
                re.sub(r"\s+", "", str(t)).lower()
                for t in [node_name, *aliases]
                if str(t or "").strip()
            ]
            best_key: tuple[int, int, int, int] | None = None
            best_res: tuple[str, str] = ("", "")
            for role_prio, q, fallback_sec in candidates:
                span = _cached_evidence_entry(q) if span_aligner is not None else None
                aligned_rank = 0 if (span_aligner is None or span is not None) else 1
                q_compact = re.sub(r"\s+", "", q).lower()
                mentions_self = 0 if any(t and t in q_compact for t in terms) else 1
                rank = (aligned_rank, mentions_self, role_prio, -len(q))
                if best_key is None or rank < best_key:
                    best_key = rank
                    sec = str((span or {}).get("section_title") or fallback_sec or "").strip()[:100]
                    best_res = (q[:200], sec)
            return best_res

        # 改名/归并先同步到已落库的行，避免重抽时"新名字插一行、旧名字留一行"
        try:
            moved, dropped = self._reconcile_renamed_graph(doc_id, name_redirect)
            if moved or dropped:
                logger.info(
                    "graph rename reconcile: renamed=%d duplicate_dropped=%d", moved, dropped)
        except Exception as exc:  # 历史数据异常不应该阻断本次抽取
            logger.warning("graph rename reconcile skipped (non-fatal): %s", exc)

        # 在开启 SQLite 写事务之前，把耗时数十秒的 CPU 原文对齐和只读查表全部预热完，
        # 避免持有写锁跑几百次模糊匹配把并发抽取和轮询请求堵成 database is locked。
        if span_aligner is not None:
            for item in rel_evaluated:
                rel_obj = item["rel"]
                rel_ev = str(rel_obj.get("evidence") or "").strip()
                if rel_ev:
                    _evidence_entry(rel_ev)
                    if len(rel_ev) > 200:
                        _evidence_entry(rel_ev[:200])
                raw_rp = rel_obj.get("properties")
                if isinstance(raw_rp, dict):
                    rp_ev = str(raw_rp.get("evidence_text") or "").strip()
                    if rp_ev:
                        _evidence_entry(rp_ev)
                        if len(rp_ev) > 200:
                            _evidence_entry(rp_ev[:200])
            for n in parsed_nodes:
                n_label = str(n.get("label", ""))
                n_name = str(n.get("name", ""))
                if not n_name or n_name in name_redirect:
                    continue
                n_info = entity_info.get((n_label, n_name)) or entity_info.get(
                    (n_label, re.sub(r"\s+", "", n_name))
                ) or {}
                _evidence_entry(n_name)
                m_quote = str(n_info.get("evidence") or "").strip()[:200]
                if m_quote:
                    _evidence_entry(m_quote)
                n_props = n.get("properties")
                if isinstance(n_props, dict):
                    for pv in n_props.values():
                        pv_s = str(pv or "").strip()
                        if pv_s:
                            _evidence_entry(pv_s)
                            if len(pv_s) > 200:
                                _evidence_entry(pv_s[:200])

        # 预查 ExamBasis 绑定与本地所见词典（不在写事务内再开嵌套连接）
        prefetched_exam_binding: Any = None
        prefetched_exam_in_pack = False
        prefetched_exam_canonical: dict[str, Any] = {}
        prefetched_exam_gate_ready = False
        exam_basis_names = [
            str(n.get("name", ""))
            for n in parsed_nodes
            if str(n.get("label", "")).strip() == "ExamBasis"
            and str(n.get("name", ""))
            and str(n.get("name", "")) not in name_redirect
        ]
        if exam_basis_names:
            try:
                from app.services import dict_bindings
                from app.services.exam_basis_dict import ExamBasisDict

                prefetched_exam_binding = dict_bindings.binding_for(self.db, "ExamBasis")
                prefetched_exam_in_pack = (
                    not pack_categories
                    or (prefetched_exam_binding is not None and prefetched_exam_binding.category in pack_categories)
                )
                if prefetched_exam_binding is not None and prefetched_exam_in_pack:
                    for eb_name in dict.fromkeys(exam_basis_names):
                        prefetched_exam_canonical[eb_name] = ExamBasisDict.lookup(self.db, eb_name)
                prefetched_exam_gate_ready = bool(ExamBasisDict.all_codes(self.db))
            except Exception as exc:
                logger.warning("exam basis dict prefetch failed (pass-through): %s", exc)

        exam_basis_dict_dirty = False
        with self.db.connect() as conn:
            has_source_tables = ensure_source_tables_exist(conn)
            doc_meta = load_doc_meta_map(conn) if has_source_tables else {}
            title_row = conn.execute("SELECT title,filename FROM documents WHERE id=?", (doc_id,)).fetchone()
            doc_title = (title_row[0] or title_row[1] or "") if title_row else ""
            doc_year = int((doc_meta.get(doc_id) or {}).get("year") or 0)
            node_status_map: dict[str, str] = {}
            # 依据边属性提升用：依据节点上已经抽到 direction/polarity/依据原文/出处，
            # 落边时复制到边属性，供同步侧输出 CDSS recommendBasis 读取的平铺键。
            node_props_by_name: dict[str, dict[str, Any]] = {}
            node_section_by_name: dict[str, str] = {}
            # name -> dict_term_code（依据边码域闸用：终点无码 → 边 pending）
            node_code_map: dict[str, str] = {}
            relabeled_symptom_names: set[str] = set()
            for n in parsed_nodes:
                label = str(n.get("label", ""))
                name = str(n.get("name", ""))
                if not name:
                    continue
                if name in name_redirect:
                    # 已被同码归并到另一个节点：不建行，关系端点已重定向
                    continue
                raw_props = n.get("properties", {}) or {}
                if not isinstance(raw_props, dict):
                    raw_props = {}
                is_diff_ref = bool(n.get("_differential_ref")) and not any(
                    str(v or "").strip() for v in raw_props.values()
                )
                props = {} if is_diff_ref else raw_props
                info = entity_info.get((label, name)) or entity_info.get(
                    (label, re.sub(r"\s+", "", name)) or {}
                ) or {}
                node_rel_count = rel_counts.get(name, 0)

                # 字典链接结果只落专用列（dict_code/dict_term_code）——
                # properties_json 严格保持模板属性，系统元数据同步时由
                # BusinessSyncService._node_properties 从列生成。
                dm = dict_matches.get(f"{label}|{name}")
                dict_filled_props: set[str] = set()
                if dm is not None and getattr(dm, "matched", False):
                    dict_code = dm.dict_code
                    dict_term_code = dm.term_code
                    if not is_diff_ref:
                        props = dict(props)
                        # ICD10 命中回填模板的 icd10 属性（为空时）：标准编码
                        # 归位到模板属性，不再让 icd10 空置。
                        if (
                            dm.dict_code == "ICD10_DICT"
                            and "icd10" in (expected_map.get(label) or [])
                            and not str(props.get("icd10") or "").strip()
                            and dm.term_code
                        ):
                            props["icd10"] = dm.term_code
                            dict_filled_props.add("icd10")
                else:
                    dict_code = ""
                    dict_term_code = ""

                # 检查依据（2026-11 受控抽取）：canonical 码域来自本地所见
                # 字典（exam_basis_dict，CSV 种子 + 人工新增）。锚得上 →
                # dict_term_code=canonical_code；锚不上 → 不再兜底"归一
                # 所见名"（那种 code 只有本节点自己认识，NLP 词表和患者
                # 报告永远写不出，等于死数据），改由下方闸门降 pending。
                if str(label).strip() == "ExamBasis":
                    if prefetched_exam_binding is not None and prefetched_exam_in_pack:
                        canonical = prefetched_exam_canonical.get(name)
                        if canonical and not dict_term_code:
                            dict_term_code = canonical[0]
                relabeled_to = self._node_counter_evidence_label(
                    {"label": label, "name": name, "dict_term_code": dict_term_code}
                )
                if relabeled_to and relabeled_to in (expected_map or {"Symptom": []}):
                    label = relabeled_to
                    n["label"] = relabeled_to
                    relabeled_symptom_names.add(name)

                merged_aliases = [str(a) for a in (info.get("merged_aliases") or []) if str(a).strip()]
                prop_aliases = props.get("aliases") if isinstance(props.get("aliases"), list) else []
                mention_quote = str(info.get("evidence") or "").strip()[:200]
                mention_derived_from = ""
                backfilled_section = ""
                if not mention_quote:
                    mention_quote, backfilled_section = _backfill_mention_from_rels(
                        name, props, [*merged_aliases, *(str(a) for a in prop_aliases if str(a).strip())],
                    )
                    if mention_quote:
                        mention_derived_from = "relationship"

                # 质量分只回答“抽得可不可信”：身份/内容/证据。边数不参与
                # 打分——它是入库后、过完关系门槛才产生的结果，用它倒推
                # 节点分会让“有没有挂上”污染“抽得准不准”。
                quality_score, quality_flags, score_detail = self._graph_node_quality(
                    label, props,
                    {k: ([] if (is_diff_ref and k == label) else v) for k, v in expected_map.items()}
                    if is_diff_ref else expected_map,
                    has_code=bool(dict_term_code or str(props.get("code") or "").strip()),
                    has_evidence=bool(mention_quote),
                    codable=self._dict_codable_label(label),
                    min_score=min_node_q,
                    reject_score=reject_node_q,
                )
                if is_diff_ref:
                    quality_flags = [
                        f for f in quality_flags
                        if f not in {"name_only_class", "props_empty", "low_fill"}
                    ]
                    if "differential_ref_node" not in quality_flags:
                        quality_flags.append("differential_ref_node")
                if dm is not None and getattr(dm, "conflict", False):
                    # 同一写法命中多个标准码：没有自动挂码，显式标记待人工确认
                    quality_flags.append("dict_conflict")
                if dm is not None and getattr(dm, "suggestions", None) and not dict_term_code:
                    # 名称是字典里某个更长词条的一部分：匹配器只提示不挂码（「心电图」≠「动态心电图」），
                    # 相近词条留给字典补充审核
                    quality_flags.append("dict_suggested")

                # 入图状态：未知类/空壳/孤立别名直接拒；其余先 pending，
                # 关系落库后按“主干有出边、叶子挂主干”统一激活。
                props_filled = any(str(v or "").strip() for v in props.values())
                is_empty_shell = (
                    not dict_term_code
                    and not mention_quote
                    and not props_filled
                    and node_rel_count == 0
                )
                is_multi_item = self._multi_item_node_flag({"label": label, "name": name})
                if (label != "Imageology" and self._looks_like_measurement(name)) or self._looks_like_invalid_label_entity(
                    label, name, dict_term_code=dict_term_code, dict_matcher=matcher, props=props,
                ):
                    # 名字里带阈值+单位（"血肌酐水平>265 μmol/L"）或形态与类别冲突
                    # （如 DosageRegimen/EXAM_PLAN 抽进手术、Imageology 抽进纯症状/疾病、多词英文孤点），直接拒掉。
                    status = "rejected"
                    if "invalid_entity_name" not in quality_flags:
                        quality_flags.append("invalid_entity_name")
                elif is_multi_item:
                    status = "rejected"
                    if "multi_item_node" not in quality_flags:
                        quality_flags.append("multi_item_node")
                elif bool(expected_map) and label not in expected_map:
                    status = "rejected"
                    if "unknown_type" not in quality_flags:
                        quality_flags.append("unknown_type")
                elif is_empty_shell:
                    status = "rejected"
                    if "empty_shell" not in quality_flags:
                        quality_flags.append("empty_shell")
                elif (
                    label.strip().lower() in ("alias", "别名")
                    and node_rel_count == 0
                ):
                    # 别名的语义完全依赖挂靠（某疾病的别称）：零关系的 Alias
                    # 一定是识别误标（实测：中医句式把症状当别名、括号缩写、
                    # 检查项目都被标过 Alias），没有独立存在的价值。
                    status = "rejected"
                    if "orphan_alias" not in quality_flags:
                        quality_flags.append("orphan_alias")
                elif label in ("LabBasis", "ExamBasis") and not dict_term_code:
                    # 缺证据的依据噪声直接拒掉，不留 pending 积压无人审核
                    if not mention_quote or "no_evidence" in quality_flags:
                        status = "rejected"
                        if "weak_quality" not in quality_flags:
                            quality_flags.append("weak_quality")
                    elif label == "ExamBasis":
                        # 经形态闸与证据校验的正经检查所见：自动补进本地所见字典并激活，
                        # 避免无专员场景下滞留 pending。
                        auto_registered = False
                        try:
                            from app.services.exam_basis_dict import upsert_exam_basis_term

                            if prefetched_exam_binding is not None and prefetched_exam_in_pack:
                                created_term = upsert_exam_basis_term(
                                    self.db,
                                    mode="new",
                                    canonical_name=name,
                                    conn=conn,
                                )
                                dict_term_code = str(created_term.get("code") or "").strip()
                                if dict_term_code:
                                    auto_registered = True
                                    exam_basis_dict_dirty = True
                                    quality_flags = [
                                        f for f in quality_flags
                                        if f not in ("no_code", "basis_no_dict_code", "weak_quality")
                                    ]
                        except Exception as exc:
                            logger.warning("exam basis auto-register skipped for %s: %s", name, exc)
                        status = "pending"
                        if not auto_registered:
                            if prefetched_exam_gate_ready and "basis_no_dict_code" not in quality_flags:
                                quality_flags.append("basis_no_dict_code")
                    else:
                        status = "pending"
                        if "basis_no_dict_code" not in quality_flags:
                            quality_flags.append("basis_no_dict_code")
                else:
                    status = "pending"

                # ── 溯源对齐结果 ──
                # 字典回填的属性（icd10 等标准编码）不参与原文对齐也不进
                # 分母：编码来自标准字典而非原文，对不齐是必然且正确，
                # 算进"证据 x/y"会把对的数据标红（噪音）。标记来源即可。
                evidence_payload: dict[str, Any] = {}
                if dm is not None and getattr(dm, "business_id", "") and dict_term_code:
                    evidence_payload["dictionary"] = {"business_id": dm.business_id, "code": dict_term_code,
                                                      "dict_code": dict_code}
                if merged_aliases:
                    # 同义归并的别名记录（抽取期自动归并 / 人工合并都会写这里），
                    # 审核页展示"已合并：xxx"用，同步侧不消费。
                    evidence_payload["aliases"] = merged_aliases
                if dm is not None and getattr(dm, "suggestions", None):
                    evidence_payload["dictionary_suggestions"] = dm.suggestions
                mention_section = str(info.get("section") or backfilled_section or "").strip()[:100]
                raw_mention = _evidence_entry(mention_quote)
                # A fresh name lookup can locate an entity after reflow.
                # Never use it as evidence for an attribute or a relation.
                if span_aligner is not None and (not raw_mention or raw_mention["status"] == "fuzzy"):
                    literal = _evidence_entry(name)
                    if literal and literal["status"] in {"exact", "exact_ws"}:
                        raw_mention = dict(literal, status="name_only")
                if mention_quote or raw_mention:
                    evidence_payload["mention"] = {
                        "quote": mention_quote,
                        "section": mention_section,
                    }
                    if mention_derived_from:
                        evidence_payload["mention"]["derived_from"] = mention_derived_from
                    mention_span = _expand_to_sentence(raw_mention)
                    if mention_span is not None:
                        evidence_payload["mention"].update(mention_span)
                        if mention_span["status"] == "name_only" and mention_quote:
                            evidence_payload["mention"]["submitted_quote"] = mention_quote
                        evidence_payload["mention"]["chunk_index"] = mention_span["chunk_index"]
                        # 扩句后的完整句覆盖残句（展示与高亮同步受益）
                        evidence_payload["mention"]["quote"] = mention_span["quote"]
                        if mention_span["section_title"]:
                            evidence_payload["mention"]["section_title"] = mention_span["section_title"]
                            if not mention_section:
                                mention_section = str(mention_span["section_title"]).strip()[:100]
                                evidence_payload["mention"]["section"] = mention_section
                if lab_samples and label in {"LabBasis", "LabCheck"} and mention_quote:
                    aligned = _evidence_entry(mention_quote)
                    if aligned and aligned.get("status") in {"exact", "exact_ws"}:
                        sample = sample_for_quote(lab_samples, mention_quote)
                        if sample:
                            evidence_payload["lab_sample"] = sample
                            evidence_payload["mention"]["lab_sample"] = sample
                prop_spans: dict[str, Any] = {}
                for pid in dict_filled_props:
                    # 字典来源的属性：注明出处是字典，不跑对齐
                    prop_spans[pid] = {
                        "chunk_index": -1, "page_no": 0, "section_title": "",
                        "start": 0, "end": 0, "quote": "", "score": 1.0,
                        "status": "dict",
                        "source": f"标准字典 {dict_code}",
                    }
                for pid, value in (props or {}).items():
                    if pid in dict_filled_props or not str(value or "").strip():
                        continue
                    entry = _evidence_entry(value)
                    if entry is not None:
                        prop_spans[pid] = entry
                if prop_spans:
                    evidence_payload["properties"] = prop_spans
                evidence_json = self.db.json_dumps(evidence_payload) if evidence_payload else ""
                confidence = float(info.get("candidate_score") or 0)
                source_section = mention_section

                if has_source_tables:
                    existing = find_canonical_node(
                        conn, label, name, dict_term_code=dict_term_code, doc_id=doc_id
                    )
                else:
                    existing_row = conn.execute(
                        "SELECT id, status, dict_code, dict_term_code, properties_json FROM kg_nodes "
                        "WHERE doc_id = ? AND label = ? AND name = ?",
                        (doc_id, label, name),
                    ).fetchone()
                    existing = dict(existing_row) if existing_row else None

                if existing:
                    nid = existing["id"]
                    from app.services.publish_service import PublishService

                    if PublishService.published_entity_ids(conn, "kg_node", [nid]):
                        # 已发布保护：该节点已进入未撤回的正式发布批次，重抽不直接
                        # 覆盖其属性、标准码和已审状态，避免把线上专病打穿。
                        if has_source_tables and status != "rejected":
                            upsert_node_source(
                                conn,
                                node_id=nid, doc_id=doc_id, name=name, label=label,
                                code="", dict_code=dict_code, dict_name="",
                                dict_term_code=dict_term_code, properties=props,
                                evidence=evidence_json, status=status,
                                quality_score=quality_score, quality_flags=quality_flags,
                                score_detail=score_detail, confidence=confidence,
                                source_section=source_section, doc_year=doc_year, now=now,
                            )
                            reduce_node(conn, nid, doc_meta=doc_meta, now=now)
                        status = str(existing["status"] or "active")
                        dict_code = str(existing["dict_code"] or dict_code)
                        dict_term_code = str(existing["dict_term_code"] or dict_term_code)
                        props = self.db.json_loads(existing["properties_json"], props) or props
                        logger.info("graph persist skipped overwrite for published node %s (%s)", nid, name)
                    elif is_diff_ref:
                        # 鉴别诊断目标疾病仅作为轻量引用端点：若规范库中已存在主病节点，
                        # 保留其已有属性、冲突状态与 AI 审核记录，不被鉴别引用的空属性冲刷。
                        existing_status = str(existing.get("status") or "pending")
                        dict_code = str(existing.get("dict_code") or dict_code)
                        dict_term_code = str(existing.get("dict_term_code") or dict_term_code)
                        props = self.db.json_loads(existing.get("properties_json"), {}) or {}
                        existing_q = float(existing.get("quality_score") or quality_score or 0.0)
                        existing_flags = self.db.json_loads(existing.get("quality_flags"), quality_flags)
                        if not isinstance(existing_flags, list):
                            existing_flags = list(quality_flags)
                        if has_source_tables and status != "rejected":
                            upsert_node_source(
                                conn,
                                node_id=nid, doc_id=doc_id, name=name, label=label,
                                code="", dict_code=dict_code, dict_name="",
                                dict_term_code=dict_term_code, properties={},
                                evidence=evidence_json,
                                status=(existing_status if existing_status in ("active", "pending") else status),
                                quality_score=existing_q,
                                quality_flags=existing_flags,
                                score_detail=score_detail, confidence=confidence,
                                source_section=source_section, doc_year=doc_year, now=now,
                            )
                            reduce_node(conn, nid, doc_meta=doc_meta, now=now, clear_ai_review=False)
                        status = existing_status
                    elif has_source_tables:
                        if status == "rejected":
                            # 若有其它文档仍支撑该全局节点，仅移除本篇文档的快照并重算，绝不破坏其它文档。
                            conn.execute(
                                "DELETE FROM kg_node_sources WHERE node_id = ? AND doc_id = ?",
                                (nid, doc_id),
                            )
                            reduce_node(conn, nid, doc_meta=doc_meta, now=now, allow_delete=False)
                        else:
                            upsert_node_source(
                                conn,
                                node_id=nid, doc_id=doc_id, name=name, label=label,
                                code="", dict_code=dict_code, dict_name="",
                                dict_term_code=dict_term_code, properties=props,
                                evidence=evidence_json, status=status,
                                quality_score=quality_score, quality_flags=quality_flags,
                                score_detail=score_detail, confidence=confidence,
                                source_section=source_section, doc_year=doc_year, now=now,
                            )
                            reduce_node(conn, nid, doc_meta=doc_meta, now=now, clear_ai_review=True)
                    else:
                        conn.execute(
                            "UPDATE kg_nodes SET properties_json = ?, status = ?, quality_score = ?, quality_flags = ?, "
                            "score_detail_json = ?, evidence_json = ?, confidence = ?, source_section = ?, "
                            "dict_code = ?, dict_term_code = ?, "
                            "ai_verdict = NULL, ai_reason = NULL, ai_confidence = NULL, "
                            "ai_reviewed_at = NULL, reviewed_by = NULL, updated_at = ? WHERE id = ?",
                            (self.db.json_dumps(props), status, quality_score, self.db.json_dumps(quality_flags),
                             self.db.json_dumps(score_detail),
                             evidence_json, confidence, source_section, dict_code, dict_term_code, now, nid),
                        )
                else:
                    nid = f"kg_node_{uuid.uuid4().hex[:12]}"
                    if has_source_tables:
                        conn.execute(
                            "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, "
                            "quality_score, quality_flags, score_detail_json, evidence_json, confidence, source_section, "
                            "dict_code, dict_term_code, source_doc_ids_json, source_count, conflicts_json, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (nid, doc_id, label, name, "", self.db.json_dumps(props), status,
                             quality_score, self.db.json_dumps(quality_flags), self.db.json_dumps(score_detail),
                             evidence_json, confidence, source_section, dict_code, dict_term_code,
                             self.db.json_dumps([doc_id]), 1, "{}", now, now),
                        )
                        if status != "rejected":
                            upsert_node_source(
                                conn,
                                node_id=nid, doc_id=doc_id, name=name, label=label,
                                code="", dict_code=dict_code, dict_name="",
                                dict_term_code=dict_term_code, properties=props,
                                evidence=evidence_json, status=status,
                                quality_score=quality_score, quality_flags=quality_flags,
                                score_detail=score_detail, confidence=confidence,
                                source_section=source_section, doc_year=doc_year, now=now,
                            )
                    else:
                        conn.execute(
                            "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, "
                            "quality_score, quality_flags, score_detail_json, evidence_json, confidence, source_section, "
                            "dict_code, dict_term_code, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (nid, doc_id, label, name, "", self.db.json_dumps(props), status,
                             quality_score, self.db.json_dumps(quality_flags), self.db.json_dumps(score_detail),
                             evidence_json, confidence, source_section, dict_code, dict_term_code, now, now),
                        )
                node_map[name] = nid
                node_status_map[name] = status
                node_props_by_name[name] = dict(props)
                node_section_by_name[name] = source_section
                node_code_map[name] = str(dict_term_code or "").strip()
                nodes.append({"id": nid, "doc_id": doc_id, "label": label, "name": name, "code": dict_term_code,
                              "properties": props, "status": status,
                              "quality_score": quality_score, "quality_flags": quality_flags,
                              "score_detail": score_detail,
                              "evidence": mention_quote, "section": source_section})

            if relabeled_symptom_names:
                relabeled_names = relabeled_symptom_names
                for item in rel_evaluated:
                    if item["rel_type"] != "DISEASE_HAS_COMPLICATION":
                        continue
                    if item["end_name"] not in relabeled_names:
                        continue
                    item["rel"]["type"] = "HAS_SYMPTOM"
                    item["rel_type"] = "HAS_SYMPTOM"
                    name_label[item["end_name"]] = "Symptom"
                    rel_q, rel_flags = self._graph_relation_quality(
                        item["rel"], "", "", name_label, rel_codes, rel_pairs,
                    )
                    item["rel_q"], item["rel_flags"] = rel_q, rel_flags
                    item["provisional_active"] = (
                        "direction_mismatch" not in rel_flags
                        and (not rel_codes or "HAS_SYMPTOM" in rel_codes)
                    )
                logger.info(
                    "counter-evidence gate: %d symptom node(s) relabeled from Complication",
                    len(relabeled_names),
                )

            def check_statement(rel_type, start_name, end_name, rel_props, rel_span, rel_evidence_payload):
                citation = rel_evidence_payload.get("quote") or ""
                heading = ""
                if span_aligner and rel_span and "chunk_index" in rel_span:
                    heading = source_heading(span_aligner.chunk_at(rel_span["chunk_index"]), rel_span)
                    if heading:
                        rel_evidence_payload["scope_heading"] = heading
                checks = relation_support_flags(
                    rel_type, str(rel_evidence_payload.get("quote") or citation), start_name, end_name, rel_props,
                    grade_marker=rel_evidence_payload.get("grade_marker"), heading=heading,
                    aliases=(node_props_by_name.get(end_name) or {}).get("aliases"),
                )
                chunk = (span_aligner.chunk_at(rel_span["chunk_index"]) or {}
                         if span_aligner and rel_span and "chunk_index" in rel_span else {})
                start_aliases = (node_props_by_name.get(start_name) or {}).get("aliases") or []
                checks.extend(source_context_flags(
                    rel_type, start_name, end_name, rel_props, rel_evidence_payload, chunk.get("content") or "",
                    aliases=start_aliases if isinstance(start_aliases, list) else (),
                    section_title=str(chunk.get("section_title") or ""),
                ))
                if therapeutic(rel_type):
                    checks.extend(check_source_scope(span_aligner, rel_span, rel_props, rel_evidence_payload))
                flag = verifier_flag(rel_evidence_payload.get("verification"))
                if flag:
                    checks.append(flag)
                if (rel_span and therapeutic(rel_type)
                        and name_label.get(end_name) in {"Drug", "Operation", "Treatment"}):
                    aliases = (node_props_by_name.get(end_name) or {}).get("aliases") or []
                    if not intervention_mentioned(end_name, aliases, rel_span["quote"]):
                        checks.append("intervention_unverified")
                    elif ("CONTRAINDICATED" not in rel_type and not re.search(
                        r"推荐|建议|首选|一线|二线|考虑|应当|应予|应使用|可用|可(?:以)?(?:选|使|给|行|采|应|作|联|加|接)|"
                        r"适用于|适应证|选用|给予|应用|治疗选择|必要时|有益|有效|获益|选择|宜用|主张",
                        re.sub(r"\s+", "", rel_span["quote"]),
                    )):
                        checks.append("recommendation_uncertain")
                if plan_population_unverified(rel_type, start_name, end_name, node_props_by_name,
                                              heading + "。" + citation, rel_props):
                    checks.append("plan_population_unverified")
                return checks

            # Pass 2: relations with real quality scoring (previously these
            # rows silently kept the column default quality_score=1.0).
            for item in rel_evaluated:
                r = item["rel"]
                start_name, end_name, rel_type = item["start_name"], item["end_name"], item["rel_type"]
                start_id = node_map.get(start_name, "")
                end_id = node_map.get(end_name, "")
                rel_cn_name = resolve_relation_cn_name(r.get("relation_name"), rel_type)
                rel_q = item["rel_q"]
                rel_flags = list(item["rel_flags"])
                # 端点门槛只要求“行存在且没被拒”：pending 端点靠这条边
                # 获得挂靠（挂靠判定在关系全部落库后统一做），不能因为
                # 它此刻还没激活就否掉关系。关系分不掺端点状态——那是
                # 拓扑信息，拿它加分等于让“有没有挂上”倒灌证据分。
                endpoints_ok = (
                    bool(start_id) and bool(end_id)
                    and node_status_map.get(start_name) != "rejected"
                    and node_status_map.get(end_name) != "rejected"
                )
                rel_evidence = str(r.get("evidence") or "").strip()
                # 依据边属性提升：模型把方向/极性写在**依据节点**上，而同步侧
                # `_rel_properties` 读的是**边属性**。不提升就会出现"节点有
                # polarity=POS、边上什么都没有"，CDSS 按 direction 过滤时全丢。
                raw_properties = r.get("properties")
                if (span_aligner is not None and not rel_evidence
                        and not (isinstance(raw_properties, dict) and raw_properties.get("evidence_text"))):
                    rel_evidence = span_aligner.structured_relation(start_name, rel_type, end_name)
                rel_props = dict(raw_properties) if isinstance(raw_properties, dict) else {}
                fields = relation_fields_for_edge(
                    property_schemas, str(rel_type), name_label.get(start_name, ""), name_label.get(end_name, ""),
                ) or {}
                basis_key = basis_edge_prop.get(rel_type)
                diff_fields = {
                    "priority", "overlap_points", "diff_points", "key_tests",
                    "evidence_text", "source_name",
                }
                clinical_decision_fields = {
                    "recommendation_class", "evidence_level", "condition",
                    "usage_note", "population", "evidence_text", "source_name",
                }
                if declared_edge_keys:
                    basis_fields = {basis_key, "evidence_text", "source_name", "reference_range", "role", "strength"}
                    rel_props = {
                        code: value for code, value in rel_props.items()
                        if (code in fields and valid_relation_property(value, fields[code]))
                        or (basis_key and code in basis_fields and code not in fields)
                        or (str(rel_type) == "DISEASE_HAS_DIFFERENTIAL" and code in diff_fields and code not in fields)
                        or (code in clinical_decision_fields and code not in fields)
                        or (not fields and code not in declared_edge_keys)
                    }
                if basis_key:
                    target_props = node_props_by_name.get(end_name) or {}
                    for key in (basis_key, "evidence_text", "source_name", "reference_range"):
                        value = str(target_props.get(key) or "").strip()
                        if value and not str(rel_props.get(key) or "").strip():
                            rel_props[key] = value
                    if rel_evidence and not str(rel_props.get("evidence_text") or "").strip():
                        rel_props["evidence_text"] = rel_evidence
                    if not str(rel_props.get("source_name") or "").strip():
                        rel_props["source_name"] = node_section_by_name.get(end_name) or ""
                    # role/strength：业务侧按 role 区分诊断依据与监测指标（演示批
                    # 已有 DIAGNOSTIC/SUPPORT 两档、strength 0.75~0.95）。重定向
                    # 产生的 MONITOR 已在 _repoint_basis_start 里写好，不覆盖。
                    role = str(rel_props.get("role") or "").strip().upper() or self._classify_basis_role(end_name)
                    section_for_role = str(rel_props.get("source_name") or node_section_by_name.get(end_name) or "")
                    from app.services.rule_evidence import non_initial_evidence
                    if (self._SURGICAL_OR_ENDSTAGE_SECTION_RE.search(section_for_role)
                            or non_initial_evidence(rel_props.get("evidence_text"))):
                        role = "MONITOR"
                    rel_props["role"] = role
                    if not str(rel_props.get("strength") or "").strip():
                        rel_props["strength"] = {"DIAGNOSTIC": 0.9, "MONITOR": 0.75}.get(role, 0.8)
                if endpoints_ok:
                    # 结构分（≤0.35）在 pass 1 已算；这里补端点存在 0.25
                    # 与原文引句 0.4。没有引句就停在 0.6 并打标。
                    rel_q = round(
                        min(1.0, rel_q + 0.25 + (0.4 if rel_evidence else 0.0)), 3
                    )
                    if not rel_evidence and "no_relation_evidence" not in rel_flags:
                        rel_flags.append("no_relation_evidence")
                    if "endpoint_missing" in rel_flags:
                        rel_flags.remove("endpoint_missing")
                    rel_status = "active" if item["provisional_active"] else "rejected"
                    if rel_status == "active":
                        counter_flags = self._relation_counter_evidence_flags(
                            rel_type=rel_type,
                            quote=rel_evidence,
                            end_label=name_label.get(end_name, ""),
                            end_name=end_name,
                        )
                        if counter_flags:
                            rel_status = "pending"
                            for flag in counter_flags:
                                if flag not in rel_flags:
                                    rel_flags.append(flag)
                    # 依据专项闸（2026-11）：业务侧按 direction/polarity 过滤依据边
                    # （recommendBasis 的 WHERE），没有方向的依据边同步出去只会被
                    # 当成"无方向依据"误用。医疗数据宁可少一条，不能错一条 ——
                    # 缺方向/极性、或出处未逐字命中原文的，落 pending 等人工，
                    # 而不是 active 直接进业务库。
                    if rel_status == "active" and str(rel_type) in basis_edge_prop:
                        gate_flags: list[str] = []
                        # 码域闸（终点）：依据节点无字典码（LabBasis 未锚
                        # K_LAB_SUBITEM_DICT / ExamBasis 不在 canonical 名单）
                        # 时，这条边同步出去 recommendBasis 按 b.code 永远
                        # join 不上——与节点级 basis_no_dict_code 同源，
                        # 边上显式打标，pending 面板可见。
                        if not node_code_map.get(end_name):
                            gate_flags.append("basis_endpoint_no_code")
                        if not str(rel_props.get(basis_edge_prop[str(rel_type)]) or "").strip():
                            gate_flags.append("basis_no_direction")
                        quote_for_check = str(rel_props.get("evidence_text") or rel_evidence or "").strip()
                        if not quote_for_check:
                            gate_flags.append("basis_no_evidence")
                        elif span_aligner is not None and _evidence_entry(quote_for_check) is None:
                            gate_flags.append("basis_evidence_unaligned")
                        # 证据成立性：支撑该依据的原句必须能落到这个疾病上。
                        # 注意上下文取**原文所在整段**（章节标题+全文），不能只看引句——
                        # 模型常只抄从句（"心电图表现PR段压低…"），主语在前一句里；
                        # 只看引句会把正确边误杀（实测一次误杀 10 条）。
                        if quote_for_check:
                            context = quote_for_check
                            span = None if span_aligner is None else _evidence_entry(quote_for_check)
                            if span is not None:
                                try:
                                    chunk = span_aligner.chunk_at(span["chunk_index"]) or {}
                                    context = (
                                        f"{chunk.get('section_title') or ''}"
                                        f"{chunk.get('content') or ''}"
                                    ) or quote_for_check
                                except Exception:
                                    context = quote_for_check
                            names = {start_name}
                            s_props = node_props_by_name.get(start_name) or {}
                            raw_aliases = s_props.get("aliases") or []
                            if isinstance(raw_aliases, str):
                                raw_aliases = re.split(r"[；;、,，\n]+", raw_aliases)
                            for alias in raw_aliases:
                                if str(alias).strip():
                                    names.add(str(alias).strip())
                            alias_syn = s_props.get("aliasSynonym")
                            if isinstance(alias_syn, str) and alias_syn.strip():
                                for alias in re.split(r"[；;、,，\n]+", alias_syn):
                                    if alias.strip():
                                        names.add(alias.strip())
                            elif isinstance(alias_syn, list):
                                for alias in alias_syn:
                                    if str(alias).strip():
                                        names.add(str(alias).strip())
                            ctx_compact = re.sub(r"\s+", "", context).lower()
                            if not any(
                                re.search(r"(?<![a-z0-9])" + re.escape(n.lower()) + r"(?![a-z])", ctx_compact)
                                if n.isascii() else re.sub(r"\s+", "", n).lower() in ctx_compact
                                for n in names if n
                            ):
                                gate_flags.append("basis_evidence_mismatch")
                            # 否定/干扰判定只看**模型引用的那一句**，不能看整段：
                            # 临床指南每段都有"排除/鉴别/禁忌"，按段判定会全灭（实测 22/26 被拦）。
                            if self._BASIS_NEGATION_RE.search(quote_for_check):
                                gate_flags.append("basis_negation_context")
                            # 手术/消融/终末期章节里引出的禁忌或病情评估语句（如"已经存在左束支传导阻滞"、
                            # "总胆红素升高等"）不是首诊依据，落 pending 待人工确认。
                            aligned_section = str(
                                (span.get("section_title") if span is not None else "")
                                or rel_props.get("source_name")
                                or node_section_by_name.get(end_name)
                                or ""
                            )
                            if (
                                aligned_section
                                and self._SURGICAL_OR_ENDSTAGE_SECTION_RE.search(aligned_section)
                            ):
                                rel_props["role"] = "MONITOR"
                                if self._BASIS_TREATMENT_CONTEXT_RE.search(quote_for_check):
                                    gate_flags.append("basis_treatment_context")
                            # 方向与原文符号矛盾：原文是上限条件（≤/<）却说"升高"，
                            # 或原文是下限（≥/>）却说"降低"。实测 `肾功能不全→血钾`
                            # 引的是"血钾≤5.0 mmol/L"（用药条件），方向被抽成 HIGH。
                            direction_value = str(
                                rel_props.get(basis_edge_prop[str(rel_type)]) or ""
                            ).strip().upper()
                            if direction_value == "HIGH" and re.search(r"[≤<]", quote_for_check):
                                gate_flags.append("basis_direction_contradicts_quote")
                            elif direction_value == "LOW" and re.search(r"[≥>]", quote_for_check):
                                gate_flags.append("basis_direction_contradicts_quote")
                        if gate_flags:
                            rel_status = "pending"
                            for flag in gate_flags:
                                if flag not in rel_flags:
                                    rel_flags.append(flag)
                    elif str(rel_type) == "DISEASE_HAS_DIFFERENTIAL":
                        # 鉴别诊断关系准确性硬闸：
                        # - 禁止自环（含同 ICD10 标准码指向自身）-> rejected；
                        # - 仅缺编码且原文可定位的鉴别目标保留待审，其余无依据的空壳仍拒绝。
                        prio = str(rel_props.get("priority") or "").strip().upper()
                        rel_props["priority"] = prio if prio in {"MUST_RULE_OUT", "COMMON"} else "COMMON"
                        if rel_evidence and not str(rel_props.get("evidence_text") or "").strip():
                            rel_props["evidence_text"] = rel_evidence
                        if not str(rel_props.get("source_name") or "").strip():
                            rel_props["source_name"] = node_section_by_name.get(start_name) or "鉴别诊断"
                        start_code = node_code_map.get(start_name)
                        end_code = node_code_map.get(end_name)
                        is_self_loop = (
                            start_id == end_id
                            or (start_code and end_code and start_code == end_code)
                        )
                        if is_self_loop:
                            rel_status = "rejected"
                            if "diff_self_loop" not in rel_flags:
                                rel_flags.append("diff_self_loop")
                        elif rel_status == "active":
                            diff_gate_flags: list[str] = []
                            if not end_code:
                                diff_gate_flags.append("diff_endpoint_no_code")
                            quote_for_check = str(rel_props.get("evidence_text") or rel_evidence or "").strip()
                            if not quote_for_check:
                                diff_gate_flags.append("diff_no_evidence")
                            elif span_aligner is not None and _evidence_entry(quote_for_check) is None:
                                diff_gate_flags.append("diff_evidence_unaligned")
                            if (
                                not str(rel_props.get("diff_points") or "").strip()
                                and not str(rel_props.get("key_tests") or "").strip()
                            ):
                                diff_gate_flags.append("diff_no_key_points")
                            try:
                                from app.services.differential_rule_drafter import (
                                    _NON_DISEASE_STOPWORDS,
                                    _is_parent_or_self_target,
                                )

                                if end_name in _NON_DISEASE_STOPWORDS or end_name.endswith("因素"):
                                    diff_gate_flags.append("diff_non_disease_target")
                                if _is_parent_or_self_target(
                                    start_name, end_name, start_code or "", end_code or "",
                                    str(rel_props.get("overlap_points") or "").strip(),
                                ):
                                    diff_gate_flags.append("diff_parent_or_self")
                            except Exception:
                                pass
                            if diff_gate_flags:
                                # A named target in an aligned quote is reviewable even when
                                # the dictionary contains several competing subtype codes.
                                aligned = _evidence_entry(quote_for_check) if span_aligner is not None else None
                                recoverable = (
                                    diff_gate_flags == ["diff_endpoint_no_code"]
                                    and aligned and aligned.get("status") in {"exact", "exact_ws"}
                                    and end_name and end_name in re.sub(r"\s+", "", aligned.get("quote") or "")
                                    and rel_evidence == quote_for_check
                                )
                                rel_status = "pending" if recoverable else "rejected"
                                for flag in diff_gate_flags:
                                    if flag not in rel_flags:
                                        rel_flags.append(flag)

                else:
                    # 端点缺失或已被拒：关系拒绝，重抽时重新生成评估
                    if "endpoint_missing" not in rel_flags:
                        rel_flags.append("endpoint_missing")
                    rel_status = "rejected"
                citation = str(rel_evidence or rel_props.get("evidence_text") or "").strip()
                submitted = citation
                rel_span = _evidence_entry(citation) if citation else None
                if rel_status == "active" and citation and span_aligner is not None:
                    extended = None
                    if not rel_span or rel_span["status"] == "fuzzy":
                        # A flattened table may contain a model-rendered inline
                        # marker. Both submitted cells must match the actual row.
                        rendered_marker = table_quote_body(citation)
                        if rendered_marker:
                            body, grade, level = rendered_marker
                            candidate = _graded_evidence(body)
                            marker = candidate["grade_marker"] if candidate else {}
                            if (marker.get("kind") == "table" and marker["recommendation_class"] == grade
                                    and marker["evidence_level"] == level):
                                extended = candidate
                    elif rel_props.get("recommendation_class") or rel_props.get("evidence_level"):
                        extended = _graded_evidence(citation)
                    if extended:
                        rel_span = extended
                        citation = extended["quote"]
                        if "evidence_text" in rel_props:
                            rel_props["evidence_text"] = citation
                if (rel_status == "active" and citation and span_aligner is not None
                        and (not rel_span or rel_span["status"] == "fuzzy")):
                    rel_span = _continuation(citation) or rel_span
                rel_evidence_payload: dict[str, Any] = {}
                if r.get("_verification"):
                    rel_evidence_payload["verification"] = r["_verification"]
                if r.get("other_claims"):
                    alternatives = []
                    for claim in r["other_claims"]:
                        if not isinstance(claim, dict):
                            continue
                        props = dict(claim.get("properties") or {})
                        quote = str(claim.get("quote") or props.get("evidence_text") or "")
                        aligned = _evidence_entry(quote)
                        if aligned and (props.get("recommendation_class") or props.get("evidence_level")):
                            aligned = _graded_evidence(quote) or aligned
                        evidence = dict(aligned or {"quote": quote, "status": "unaligned"})
                        if "evidence_text" in props:
                            props["evidence_text"] = evidence["quote"]
                        if claim.get("_verification"):
                            evidence["verification"] = claim["_verification"]
                        flags = check_statement(rel_type, start_name, end_name, props, aligned, evidence)
                        if not aligned:
                            flags.append("relation_source_missing")
                        elif aligned["status"] == "fuzzy":
                            flags.append("relation_source_fuzzy")
                        alternatives.append({
                            "quote": evidence["quote"], "properties": props, "flags": flags,
                            "span": evidence, "support_status": assessment(flags, evidence),
                            "scope": scope_details(props),
                        })
                    rel_evidence_payload["unreviewed_claims"] = alternatives
                if citation:
                    if rel_span is not None:
                        rel_evidence_payload.update(rel_span)
                        if span_aligner is not None:
                            parts = span_aligner.page_fragments(rel_span)
                            if parts:
                                rel_evidence_payload["fragments"] = parts
                        if rel_span["quote"] != submitted:
                            rel_evidence_payload["submitted_quote"] = submitted
                    else:
                        rel_evidence_payload.update(quote=citation, status="unaligned")
                if rel_status == "active":
                    checks = check_statement(rel_type, start_name, end_name, rel_props, rel_span, rel_evidence_payload)
                    if span_aligner is not None:
                        if not rel_span:
                            checks.append("relation_source_missing")
                        elif rel_span["status"] == "split":
                            checks.append("relation_source_split")
                        elif rel_span["status"] == "fuzzy":
                            checks.append("relation_source_fuzzy")
                        elif rel_type in {"HAS_SYMPTOM", "DISEASE_HAS_DANGER_SYMPTOM",
                                          "DISEASE_HAS_COMPLICATION", "DISEASE_HAS_IMAGEOLOGY",
                                          "DISEASE_HAS_EXAM_BASIS", "DISEASE_HAS_LAB_BASIS",
                                          "RECOMMEND_CHECK", "RECOMMEND_LAB_CHECK"}:
                            chunk = span_aligner.chunk_at(rel_span["chunk_index"]) or {}
                            aliases = (node_props_by_name.get(start_name) or {}).get("aliases") or []
                            if other_disease_section(chunk.get("content", ""), rel_span["start"],
                                                     start_name, aliases if isinstance(aliases, list) else [],
                                                     section_title=str(chunk.get("section_title") or "")):
                                checks.append("other_disease_section")
                            if rel_type in basis_edge_prop:
                                raw_text = chunk.get("content") or ""
                                # A row in a multi-condition table is scoped to
                                # its first column. The current rule format has
                                # no predicate representing this prerequisite.
                                if ("[TABLE]" in raw_text and "\t" in raw_text
                                        and re.search(r"[≥≤<>＞＜]\s*\d", citation)
                                        and re.search(r"人群|条件|情形|类型|分型|场景|难点|亚组|适用", raw_text[:180])):
                                    checks.append("table_condition_requires_review")
                                prefix = re.sub(r"\s+", "", chunk.get("content", "")[:rel_span["start"]])[-110:]
                                if re.search(r"治疗成功标准|血管再通标准|术后疗效|(?:术|治疗|梗死|发病|感染|[A-Z])后[^，。]{1,12}的诊断标准",
                                             prefix + re.sub(r"\s+", "", citation)):
                                    checks.append("basis_secondary_condition")
                    if rel_evidence_payload.get("unreviewed_claims"):
                        checks.append("multiple_claims")
                    if checks:
                        rel_status = "pending"
                        rel_flags.extend(flag for flag in checks if flag not in rel_flags)
                        rel_q = min(.6, rel_q)
                if lab_samples and rel_type == "DISEASE_HAS_LAB_BASIS":
                    quote = str(rel_props.get("evidence_text") or rel_evidence or "")
                    span = _evidence_entry(quote)
                    if span and span["status"] in {"exact", "exact_ws"}:
                        sample = sample_for_quote(lab_samples, quote)
                        if sample:
                            rel_evidence_payload["lab_sample"] = sample
                verification_flag = verifier_flag(rel_evidence_payload.get("verification"))
                if verification_flag and verification_flag not in rel_flags:
                    rel_flags.append(verification_flag)
                if start_name in {"肥厚型心肌病", "肥厚性心肌病"}:
                    from app.services.hcm_evidence import SUPPLEMENT
                    if any(end_name == name and rel_type == kind for name, _, kind in SUPPLEMENT.values()):
                        if rel_status == "active":
                            rel_status = "pending"
                        rel_flags.append("hcm_claim_review")
                    from app.services.clinical_scope import enrich_clinical_scope
                    rel_props = enrich_clinical_scope(rel_type, end_name, rel_props, citation, doc_title)
                if rel_evidence_payload or therapeutic(rel_type):
                    if therapeutic(rel_type):
                        scope_info = scope_details(
                            rel_props,
                            relation_type=rel_type,
                            target_name=end_name,
                            quote=citation,
                            doc_title=doc_title,
                        )
                        rel_evidence_payload["scope"] = scope_info
                        if (
                            scope_info.get("care_setting") == "provocation_test_emergency"
                            and rel_type in {"DISEASE_HAS_INDICATED_DRUG", "HAS_DRUG", "RECOMMEND_TREATMENT"}
                        ):
                            rel_status = "pending"
                            if "provocation_emergency_isolated" not in rel_flags:
                                rel_flags.append("provocation_emergency_isolated")
                    support_flags = [f for f in rel_flags if f in RELATION_REVIEW_FLAGS]
                    if rel_status != "active" and not support_flags:
                        support_flags.append("review_required")
                    rel_evidence_payload["support_status"] = assessment(support_flags, rel_evidence_payload)
                rel_evidence_json = self.db.json_dumps(rel_evidence_payload) if rel_evidence_payload else ""
                rel_confidence = float(r.get("confidence") or 0)
                if has_source_tables and start_id and end_id:
                    existing_rel = find_canonical_rel(conn, start_id, rel_type, end_id)
                else:
                    existing_row = conn.execute(
                        "SELECT id, doc_id, status, properties_json, evidence_json FROM kg_relationships WHERE doc_id = ? AND start_node_name = ? "
                        "AND relation_type = ? AND end_node_name = ?",
                        (doc_id, start_name, rel_type, end_name),
                    ).fetchone()
                    existing_rel = dict(existing_row) if existing_row else None

                # Align endpoint display names with canonical node rows
                canon_start_name = start_name
                canon_end_name = end_name
                if start_id:
                    srow = conn.execute("SELECT name FROM kg_nodes WHERE id = ?", (start_id,)).fetchone()
                    if srow and srow["name"]:
                        canon_start_name = str(srow["name"])
                if end_id:
                    erow = conn.execute("SELECT name FROM kg_nodes WHERE id = ?", (end_id,)).fetchone()
                    if erow and erow["name"]:
                        canon_end_name = str(erow["name"])

                if existing_rel:
                    rid = existing_rel["id"]
                    # Retry of the same claim may omit template fields. Only
                    # reuse the original document snapshot at the same span,
                    # never an aggregate or an unrelated pending source.
                    if (fields and citation and not rel_props and rel_status == "active"
                            and not rel_evidence_payload.get("verification")):
                        prior = existing_rel
                        if has_source_tables:
                            prior = conn.execute(
                                "SELECT doc_id, status, properties_json, evidence_json FROM kg_rel_sources "
                                "WHERE rel_id = ? AND doc_id = ?", (rid, doc_id),
                            ).fetchone()
                        if prior and prior["doc_id"] == doc_id and prior["status"] == "active":
                            old_ev = self.db.json_loads(prior["evidence_json"], {})
                            old_props = self.db.json_loads(prior["properties_json"], {})
                            if (isinstance(old_ev, dict) and isinstance(old_props, dict)
                                    and all(old_ev.get(k) == rel_evidence_payload.get(k) for k in
                                            ("quote", "page_no", "chunk_index", "start", "end", "status"))):
                                rel_props.update({
                                    code: old_props[code] for code, schema in fields.items()
                                    if code in old_props and valid_relation_property(old_props[code], schema)
                                })
                    if has_source_tables:
                        if rel_status == "rejected":
                            conn.execute(
                                "DELETE FROM kg_rel_sources WHERE rel_id = ? AND doc_id = ?",
                                (rid, doc_id),
                            )
                            reduce_rel(conn, rid, doc_meta=doc_meta, now=now, allow_delete=False)
                        else:
                            upsert_rel_source(
                                conn,
                                rel_id=rid, doc_id=doc_id, relation_name=rel_cn_name,
                                properties=rel_props, evidence=rel_evidence_json,
                                status=rel_status, quality_score=rel_q, quality_flags=rel_flags,
                                confidence=rel_confidence, source_section="",
                                doc_year=doc_year, now=now,
                            )
                            conn.execute(
                                "UPDATE kg_relationships SET start_node_name = ?, end_node_name = ? WHERE id = ?",
                                (canon_start_name, canon_end_name, rid),
                            )
                            reduce_rel(conn, rid, doc_meta=doc_meta, now=now, clear_ai_review=True)
                    else:
                        conn.execute(
                            "UPDATE kg_relationships SET start_node_id = ?, end_node_id = ?, "
                            "relation_name = ?, properties_json = ?, status = ?, quality_score = ?, quality_flags = ?, "
                            "evidence_json = ?, confidence = ?, "
                            "ai_verdict = NULL, ai_reason = NULL, ai_confidence = NULL, "
                            "ai_reviewed_at = NULL, reviewed_by = NULL, updated_at = ? WHERE id = ?",
                            (start_id, end_id, rel_cn_name, self.db.json_dumps(rel_props),
                             rel_status, rel_q, self.db.json_dumps(rel_flags),
                             rel_evidence_json, rel_confidence, now, rid),
                        )
                else:
                    rid = f"kg_rel_{uuid.uuid4().hex[:12]}"
                    if has_source_tables:
                        conn.execute(
                            "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                            "relation_type, relation_name, properties_json, status, quality_score, quality_flags, "
                            "evidence_json, confidence, source_doc_ids_json, source_count, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (rid, doc_id, start_id, canon_start_name, end_id, canon_end_name, rel_type, rel_cn_name,
                             self.db.json_dumps(rel_props), rel_status, rel_q, self.db.json_dumps(rel_flags),
                             rel_evidence_json, rel_confidence, self.db.json_dumps([doc_id]), 1, now, now),
                        )
                        if rel_status != "rejected":
                            upsert_rel_source(
                                conn,
                                rel_id=rid, doc_id=doc_id, relation_name=rel_cn_name,
                                properties=rel_props, evidence=rel_evidence_json,
                                status=rel_status, quality_score=rel_q, quality_flags=rel_flags,
                                confidence=rel_confidence, source_section="",
                                doc_year=doc_year, now=now,
                            )
                    else:
                        conn.execute(
                            "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                            "relation_type, relation_name, properties_json, status, quality_score, quality_flags, "
                            "evidence_json, confidence, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (rid, doc_id, start_id, canon_start_name, end_id, canon_end_name, rel_type, rel_cn_name,
                             self.db.json_dumps(rel_props), rel_status, rel_q, self.db.json_dumps(rel_flags),
                             rel_evidence_json, rel_confidence, now, now),
                        )
                relationships.append({
                    "id": rid, "doc_id": doc_id, "start_node_id": start_id, "start_node_name": canon_start_name,
                    "end_node_id": end_id, "end_node_name": canon_end_name,
                    "relation_type": rel_type, "relation_name": rel_cn_name, "properties": rel_props,
                    "status": rel_status, "quality_score": rel_q, "quality_flags": rel_flags,
                    "support_status": rel_evidence_payload.get("support_status"),
                })

            # Pass 3: 入图资格（status）在关系全部落库后统一结算：
            # 根类有出边才算入图，叶子经 active 关系挂到根上才入图。
            # 若配置了强制标准词典挂码类别（graph_require_dict_code_classes），
            # 对应类别未命中标准字典的节点不得自动 active，保留 pending 并转入字典补充审核。
            raw_req_classes = str(self._get_config("graph_require_dict_code_classes", "") or "").strip()
            require_dict_classes = {
                c.strip() for c in re.split(r"[,，;；\s]+", raw_req_classes) if c.strip()
            }
            uncoded_blocked_ids: set[str] = set()
            if require_dict_classes:
                for n in nodes:
                    if n["status"] == "rejected":
                        continue
                    if str(n.get("label") or "") in require_dict_classes and not str(n.get("code") or "").strip():
                        uncoded_blocked_ids.add(str(n["id"]))
                        if "dict_code_required" not in (n.get("quality_flags") or []):
                            n.setdefault("quality_flags", []).append("dict_code_required")
                if uncoded_blocked_ids:
                    for n in nodes:
                        if str(n["id"]) in uncoded_blocked_ids:
                            flags_json = self.db.json_dumps(n["quality_flags"])
                            if has_source_tables:
                                conn.execute(
                                    "UPDATE kg_node_sources SET status = 'pending', quality_flags = ?, updated_at = ? "
                                    "WHERE node_id = ? AND doc_id = ?",
                                    (flags_json, now, n["id"], doc_id),
                                )
                                reduce_node(conn, n["id"], doc_meta=doc_meta, now=now)
                            else:
                                conn.execute(
                                    "UPDATE kg_nodes SET status = 'pending', quality_flags = ?, updated_at = ? WHERE id = ?",
                                    (flags_json, now, n["id"]),
                                )
                    for r in relationships:
                        if r["status"] == "active" and (
                            str(r["start_node_id"]) in uncoded_blocked_ids
                            or str(r["end_node_id"]) in uncoded_blocked_ids
                        ):
                            r["status"] = "pending"
                            if "endpoint_no_dict_code" not in (r.get("quality_flags") or []):
                                r.setdefault("quality_flags", []).append("endpoint_no_dict_code")
                            rflags_json = self.db.json_dumps(r["quality_flags"])
                            if has_source_tables:
                                conn.execute(
                                    "UPDATE kg_rel_sources SET status = 'pending', quality_flags = ?, updated_at = ? "
                                    "WHERE rel_id = ? AND doc_id = ?",
                                    (rflags_json, now, r["id"], doc_id),
                                )
                                reduce_rel(conn, r["id"], doc_meta=doc_meta, now=now)
                            else:
                                conn.execute(
                                    "UPDATE kg_relationships SET status = 'pending', quality_flags = ?, updated_at = ? WHERE id = ?",
                                    (rflags_json, now, r["id"]),
                                )

            attached = self._graph_attached_ids(conn, doc_id, root_classes)
            activate_ids = [
                n["id"] for n in nodes
                if n["status"] != "rejected"
                and n["id"] in attached
                and str(n["id"]) not in uncoded_blocked_ids
            ]
            if activate_ids:
                if has_source_tables:
                    conn.executemany(
                        "UPDATE kg_node_sources SET status = 'active', updated_at = ? "
                        "WHERE node_id = ? AND doc_id = ?",
                        [(now, nid, doc_id) for nid in activate_ids],
                    )
                    for nid in activate_ids:
                        reduce_node(conn, nid, doc_meta=doc_meta, now=now)
                else:
                    conn.execute(
                        "UPDATE kg_nodes SET status = 'active', updated_at = ? WHERE id IN ({})".format(
                            ",".join("?" * len(activate_ids))
                        ),
                        (now, *activate_ids),
                    )
            for n in nodes:
                if n["status"] != "rejected":
                    n["status"] = "active" if (n["id"] in attached and str(n["id"]) not in uncoded_blocked_ids) else "pending"

            basis_review_flags = {
                "basis_endpoint_no_code",
                "basis_no_direction",
                "basis_no_evidence",
                "basis_evidence_unaligned",
                "basis_evidence_mismatch",
                "basis_negation_context",
                "basis_treatment_context",
                "basis_direction_contradicts_quote",
                "table_condition_requires_review",
                "basis_secondary_condition",
            }
            counter_evidence_node_ids = {
                str(nid)
                for r in relationships
                if r.get("status") == "pending"
                and any(
                    flag in RELATION_REVIEW_FLAGS or flag in basis_review_flags
                    for flag in (r.get("quality_flags") or [])
                )
                for nid in (r.get("start_node_id"), r.get("end_node_id"))
                if nid
            }
            # 保留有可复核关系的端点，其余未挂接的空壳病种仍清理。
            detached_nodes = [
                n for n in nodes
                if n["status"] == "pending"
                and not (standalone and n.get("evidence"))
                and "basis_no_dict_code" not in (n.get("quality_flags") or [])
                and "dict_code_required" not in (n.get("quality_flags") or [])
                and str(n["id"]) not in counter_evidence_node_ids
            ]
            if detached_nodes:
                # 未入图的节点不进实例列表，但名称要留给字典补充：
                # 字典里没有的词落成候选，补了字典下次抽取就能挂上。
                parsed["_detached_entities"] = [
                    {"id": str(n["id"]), "label": n["label"], "name": n["name"],
                     "evidence": n.get("evidence") or "", "section": n.get("section") or "",
                     "dict_term_code": n.get("code") or ""}
                    for n in detached_nodes
                ]
                detached_ids = {str(n["id"]) for n in detached_nodes}
                detached_names = {str(n["name"]) for n in detached_nodes}
                if has_source_tables:
                    # 全局唯一主表：只移除本篇文档在 sources 里的未挂接贡献并重算，
                    # 若其它文档仍挂接着该主节点，主节点完好保留；无其它来源才转 rejected。
                    conn.executemany(
                        "DELETE FROM kg_node_sources WHERE node_id = ? AND doc_id = ?",
                        [(nid, doc_id) for nid in detached_ids],
                    )
                    touch_rel_ids = [
                        r["id"]
                        for r in relationships
                        if r["status"] == "pending"
                        and (str(r["start_node_id"]) in detached_ids or str(r["end_node_id"]) in detached_ids)
                    ]
                    if touch_rel_ids:
                        conn.executemany(
                            "DELETE FROM kg_rel_sources WHERE rel_id = ? AND doc_id = ?",
                            [(rid, doc_id) for rid in touch_rel_ids],
                        )
                        for rid in touch_rel_ids:
                            reduce_rel(conn, rid, doc_meta=doc_meta, now=now, allow_delete=False)
                    for nid in detached_ids:
                        reduce_node(conn, nid, doc_meta=doc_meta, now=now, allow_delete=False)
                else:
                    conn.executemany(
                        "UPDATE kg_nodes SET status = 'rejected', updated_at = ? WHERE id = ?",
                        [(now, n["id"]) for n in detached_nodes],
                    )
                    conn.executemany(
                        "UPDATE kg_relationships SET status = 'rejected', updated_at = ? "
                        "WHERE doc_id = ? AND (start_node_name = ? OR end_node_name = ?)",
                        [(now, doc_id, name, name) for name in detached_names],
                    )
                for node in detached_nodes:
                    node["status"] = "rejected"
                    if "unattached" not in node["quality_flags"]:
                        node["quality_flags"].append("unattached")
                for rel in relationships:
                    if rel["status"] == "pending" and (
                        str(rel["start_node_id"]) in detached_ids
                        or str(rel["end_node_id"]) in detached_ids
                        or rel["start_node_name"] in detached_names
                        or rel["end_node_name"] in detached_names
                    ):
                        rel["status"] = "rejected"
                        if "unattached" not in rel["quality_flags"]:
                            rel["quality_flags"].append("unattached")
                logger.info(
                    "detached purge: rejected %d unattached node(s) (root=%s)",
                    len(detached_nodes), "Disease" in root_classes,
                )

            # ── 收尾清理：同名异类旧行清理（只清本篇 doc_id 的旧贡献）─────────
            try:
                keep_pairs = {(str(n["label"]), str(n["name"])) for n in nodes}
                keep_names = {name for _, name in keep_pairs}
                if has_source_tables:
                    stale_ids = [
                        row["node_id"]
                        for row in conn.execute(
                            "SELECT node_id, label, name FROM kg_node_sources WHERE doc_id = ?",
                            (doc_id,),
                        )
                        if str(row["name"]) in keep_names
                        and (str(row["label"]), str(row["name"])) not in keep_pairs
                    ]
                    for stale_id in stale_ids:
                        conn.execute(
                            "DELETE FROM kg_node_sources WHERE node_id = ? AND doc_id = ?",
                            (stale_id, doc_id),
                        )
                        outcome = reduce_node(conn, stale_id, doc_meta=doc_meta, now=now, allow_delete=True)
                        if outcome == "deleted":
                            conn.execute(
                                "DELETE FROM kg_relationships WHERE start_node_id = ? OR end_node_id = ?",
                                (stale_id, stale_id),
                            )
                else:
                    stale_ids = [
                        row["id"]
                        for row in conn.execute(
                            "SELECT id, label, name FROM kg_nodes WHERE doc_id = ?", (doc_id,))
                        if str(row["name"]) in keep_names
                        and (str(row["label"]), str(row["name"])) not in keep_pairs
                    ]
                    for stale_id in stale_ids:
                        conn.execute(
                            "DELETE FROM kg_relationships WHERE start_node_id = ? OR end_node_id = ?",
                            (stale_id, stale_id),
                        )
                        conn.execute("DELETE FROM kg_nodes WHERE id = ?", (stale_id,))
                if stale_ids:
                    logger.info("graph stale duplicate purge: %d row(s)", len(stale_ids))
            except Exception as exc:  # 清理失败不影响本次结果，下轮重抽会再试
                logger.warning("graph stale duplicate purge skipped (non-fatal): %s", exc)

            # ── 收尾门禁：语义冗余 HAS_DRUG 去重 + 极性冲突硬闸 + 悬空边清理 ─────
            try:
                # 1) 同 (start_node_id, end_node_id) 已存在具体极性边（INDICATED/CONTRAINDICATED）时，
                #    消去语义冗余的泛化 HAS_DRUG 边，避免双边重复。
                specific_drug_pairs = {
                    (str(r["start_node_id"]), str(r["end_node_id"]))
                    for r in conn.execute(
                        "SELECT start_node_id, end_node_id FROM kg_relationships "
                        "WHERE status IN ('active', 'pending') "
                        "  AND relation_type IN ('DISEASE_HAS_INDICATED_DRUG', 'DISEASE_HAS_CONTRAINDICATED_DRUG')"
                    ).fetchall()
                    if r["start_node_id"] and r["end_node_id"]
                }
                if specific_drug_pairs:
                    dup_has_drug_rows = conn.execute(
                        "SELECT id, start_node_id, end_node_id FROM kg_relationships "
                        "WHERE relation_type = 'HAS_DRUG' AND status IN ('active', 'pending')"
                    ).fetchall()
                    deduped_has_drug = 0
                    for row in dup_has_drug_rows:
                        pair = (str(row["start_node_id"] or ""), str(row["end_node_id"] or ""))
                        if pair not in specific_drug_pairs:
                            continue
                        rid = str(row["id"])
                        if has_source_tables:
                            # 同 (Disease, Drug) 已存在明确的推荐/禁忌边时，跨文档消去冗余 HAS_DRUG 边
                            conn.execute(
                                "DELETE FROM kg_rel_sources WHERE rel_id = ?",
                                (rid,),
                            )
                            reduce_rel(conn, rid, doc_meta=doc_meta, now=now, allow_delete=True)
                        else:
                            conn.execute(
                                "UPDATE kg_relationships SET status = 'rejected', updated_at = ? WHERE id = ?",
                                (now, rid),
                            )
                        for mem_r in relationships:
                            if str(mem_r.get("id")) == rid:
                                mem_r["status"] = "rejected"
                        deduped_has_drug += 1
                    if deduped_has_drug:
                        logger.info("graph relation dedup: dropped %d redundant HAS_DRUG edge(s)", deduped_has_drug)

                # 2) 极性冲突硬闸：同 (Disease, Drug/Operation/Treatment/Check) 同时存在正向推荐与禁忌边时：
                #    - 若双方携带明确且可判定互斥的适用前提条件（condition，例如"非梗阻性HCM合并房颤" vs "梗阻性HCM禁用"），
                #      属于指南明确的分亚型条件决策，保留 active 并打 conditional_polarity 提示标；
                #    - 若缺条件或条件相同，属于未消解极性冲突，双方降为 pending 并打 polarity_conflict 交人工/AI 复核。
                _POLARITY_CONFLICT_PAIRS = (
                    ("DISEASE_HAS_INDICATED_DRUG", "DISEASE_HAS_CONTRAINDICATED_DRUG"),
                    ("RECOMMEND_OPERATION", "DISEASE_HAS_CONTRAINDICATED_OPERATION"),
                    ("RECOMMEND_TREATMENT", "DISEASE_HAS_CONTRAINDICATED_TREATMENT"),
                    ("RECOMMEND_CHECK", "DISEASE_HAS_CONTRAINDICATED_CHECK"),
                )
                touched_rel_ids = {r["id"] for r in relationships}
                conflict_rel_ids: set[str] = set()
                conditional_rel_ids: set[str] = set()
                for pos_type, neg_type in _POLARITY_CONFLICT_PAIRS:
                    pos_rows = conn.execute(
                        "SELECT id, start_node_id, end_node_id, end_node_name, properties_json, evidence_json FROM kg_relationships "
                        "WHERE relation_type = ? AND status IN ('active', 'pending')",
                        (pos_type,),
                    ).fetchall()
                    neg_rows = conn.execute(
                        "SELECT id, start_node_id, end_node_id, end_node_name, properties_json, evidence_json FROM kg_relationships "
                        "WHERE relation_type = ? AND status IN ('active', 'pending')",
                        (neg_type,),
                    ).fetchall()
                    pos_by_pair = {
                        (str(r["start_node_id"]), str(r["end_node_id"])): r
                        for r in pos_rows if r["start_node_id"] and r["end_node_id"]
                    }
                    for nr in neg_rows:
                        pair = (str(nr["start_node_id"] or ""), str(nr["end_node_id"] or ""))
                        if pair not in pos_by_pair:
                            continue
                        pr = pos_by_pair[pair]
                        if not touched_rel_ids.intersection((pr["id"], nr["id"])):
                            continue
                        p_props = self.db.json_loads(pr["properties_json"], {}) or {}
                        n_props = self.db.json_loads(nr["properties_json"], {}) or {}
                        p_ev = self.db.json_loads(pr["evidence_json"], {}) or {}
                        n_ev = self.db.json_loads(nr["evidence_json"], {}) or {}
                        p_quote = str((p_ev.get("quote") if isinstance(p_ev, dict) else "") or p_props.get("evidence_text") or "")
                        n_quote = str((n_ev.get("quote") if isinstance(n_ev, dict) else "") or n_props.get("evidence_text") or "")
                        from app.services.clinical_support import disjoint_scope_edges
                        if disjoint_scope_edges(
                            p_props,
                            n_props,
                            target_name=str(pr["end_node_name"] or nr["end_node_name"] or ""),
                            left_quote=p_quote,
                            right_quote=n_quote,
                        ):
                            conditional_rel_ids.add(str(pr["id"]))
                            conditional_rel_ids.add(str(nr["id"]))
                        else:
                            conflict_rel_ids.add(str(pr["id"]))
                            conflict_rel_ids.add(str(nr["id"]))
                if conditional_rel_ids:
                    for cid in conditional_rel_ids:
                        row = conn.execute("SELECT quality_flags FROM kg_relationships WHERE id = ?", (cid,)).fetchone()
                        if not row:
                            continue
                        cflags = self.db.json_loads(row["quality_flags"], [])
                        if not isinstance(cflags, list):
                            cflags = []
                        if "conditional_polarity" not in cflags:
                            cflags.append("conditional_polarity")
                            conn.execute(
                                "UPDATE kg_relationships SET quality_flags = ?, updated_at = ? WHERE id = ?",
                                (self.db.json_dumps(cflags), now, cid),
                            )
                if conflict_rel_ids:
                    for cid in conflict_rel_ids:
                        row = conn.execute(
                            "SELECT status, quality_flags, reviewed_by FROM kg_relationships WHERE id = ?",
                            (cid,),
                        ).fetchone()
                        if not row or str(row["reviewed_by"] or "").strip().lower() == "human":
                            continue
                        cflags = self.db.json_loads(row["quality_flags"], [])
                        if not isinstance(cflags, list):
                            cflags = []
                        if "polarity_conflict" not in cflags:
                            cflags.append("polarity_conflict")
                        conn.execute(
                            "UPDATE kg_relationships SET status = 'pending', quality_flags = ?, updated_at = ?, "
                            "evidence_json = json_set(CASE WHEN json_valid(evidence_json) THEN evidence_json "
                            "ELSE '{}' END, '$.support_status', 'CONFLICTED') WHERE id = ?",
                            (self.db.json_dumps(cflags), now, cid),
                        )
                        if has_source_tables:
                            conn.execute(
                                "UPDATE kg_rel_sources SET status = 'pending', quality_flags = ?, updated_at = ?, "
                                "evidence_json = json_set(CASE WHEN json_valid(evidence_json) THEN evidence_json "
                                "ELSE '{}' END, '$.support_status', 'CONFLICTED') WHERE rel_id = ?",
                                (self.db.json_dumps(cflags), now, cid),
                            )
                        for mem_r in relationships:
                            if str(mem_r.get("id")) == cid:
                                mem_r["status"] = "pending"
                                mem_r["support_status"] = "CONFLICTED"
                                if "polarity_conflict" not in mem_r["quality_flags"]:
                                    mem_r["quality_flags"].append("polarity_conflict")
                    logger.info("graph polarity conflict gate: downgraded %d conflicting edge(s) to pending", len(conflict_rel_ids))

                # 3) 悬空边清理：清理起点或终点已不在 active/pending 节点集合中的孤儿关系。
                dangling_rows = conn.execute(
                    "SELECT r.id FROM kg_relationships r "
                    "WHERE r.status IN ('active', 'pending') AND ("
                    "  NOT EXISTS (SELECT 1 FROM kg_nodes n WHERE n.id = r.start_node_id AND n.status IN ('active', 'pending')) "
                    "  OR NOT EXISTS (SELECT 1 FROM kg_nodes n WHERE n.id = r.end_node_id AND n.status IN ('active', 'pending'))"
                    ")"
                ).fetchall()
                if dangling_rows:
                    d_ids = [str(r["id"]) for r in dangling_rows]
                    ph = ",".join("?" * len(d_ids))
                    if has_source_tables:
                        conn.execute(f"DELETE FROM kg_rel_sources WHERE rel_id IN ({ph})", tuple(d_ids))
                    conn.execute(f"DELETE FROM kg_relationships WHERE id IN ({ph})", tuple(d_ids))
                    logger.info("graph dangling edge cleanup: removed %d orphaned edge(s)", len(d_ids))
            except Exception as exc:
                logger.warning("graph relation post-gates skipped (non-fatal): %s", exc)

            # Physical purge: drop only outright rejects with no surviving source backing.
            if bool(self._get_config("graph_purge_low_score", True)):
                if has_source_tables:
                    conn.execute(
                        "DELETE FROM kg_nodes WHERE status = 'rejected' "
                        "AND NOT EXISTS (SELECT 1 FROM kg_node_sources s WHERE s.node_id = kg_nodes.id "
                        "AND s.status IN ('active', 'pending'))"
                    )
                    conn.execute(
                        "DELETE FROM kg_relationships WHERE status = 'rejected' "
                        "AND NOT EXISTS (SELECT 1 FROM kg_rel_sources s WHERE s.rel_id = kg_relationships.id "
                        "AND s.status IN ('active', 'pending'))"
                    )
                else:
                    conn.execute(
                        "DELETE FROM kg_nodes WHERE doc_id = ? AND status = 'rejected'",
                        (doc_id,),
                    )
                    conn.execute(
                        "DELETE FROM kg_relationships WHERE doc_id = ? AND status = 'rejected'",
                        (doc_id,),
                    )

        if exam_basis_dict_dirty:
            try:
                from app.services.exam_basis_dict import ExamBasisDict

                ExamBasisDict.invalidate()
            except Exception:
                pass

        logger.info(
            "graph persist doc=%s nodes=%d (active=%d pending=%d rejected=%d) rels=%d (active=%d rejected=%d)",
            doc_id, len(nodes),
            sum(1 for n in nodes if n["status"] == "active"),
            sum(1 for n in nodes if n["status"] == "pending"),
            sum(1 for n in nodes if n["status"] == "rejected"),
            len(relationships),
            sum(1 for r in relationships if r["status"] == "active"),
            sum(1 for r in relationships if r["status"] == "rejected"),
        )
        return nodes, relationships

