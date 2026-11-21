"""GraphPersistMixin：图谱落库（归一→同码归并→字典挂码→溯源→状态结算）。"""

import logging
import re
import uuid
from typing import Any

from app.db.database import utc_now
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
            relabeled = self._normalize_basis_labels(parsed)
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
        try:
            from app.services.dict_matcher import DictMatcher

            matcher = DictMatcher(self.db)
            link_targets = [
                {
                    "id": f"{str(n.get('label',''))}|{str(n.get('name',''))}",
                    "label": str(n.get("label", "")),
                    "name": str(n.get("name", "")),
                }
                for n in (parsed.get("nodes") or [])
                if str(n.get("name", "")).strip()
            ]
            sections = parsed.get("_document_text") or ""
            dict_text = str(sections)[:400_000]
            dict_matches = matcher.match_nodes(
                link_targets, dict_text,
                category_whitelist=set(pack_categories) if pack_categories else None,
            )
        except Exception as exc:  # 字典链接是增强，绝不让它失败抽取
            logger.warning("dict matching skipped: %s", exc)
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
        for r in parsed.get("relationships") or []:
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

        def _evidence_entry(value: Any) -> dict[str, Any] | None:
            """One aligned property/evidence record, or None (no source basis)."""
            if span_aligner is None:
                return None
            try:
                match = span_aligner.locate(str(value or "").strip())
            except Exception:  # 溯源是增强，绝不让它失败抽取
                return None
            if match is None:
                return None
            return {
                "chunk_index": match.chunk_index,
                "page_no": match.page_no,
                "section_title": match.section_title,
                "start": match.start,
                "end": match.end,
                "quote": match.quote[:200],
                "score": match.score,
                "status": match.status,
            }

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
            return {**entry, "start": s, "end": e, "quote": expanded[:200]}

        # 改名/归并先同步到已落库的行，避免重抽时"新名字插一行、旧名字留一行"
        try:
            moved, dropped = self._reconcile_renamed_graph(doc_id, name_redirect)
            if moved or dropped:
                logger.info(
                    "graph rename reconcile: renamed=%d duplicate_dropped=%d", moved, dropped)
        except Exception as exc:  # 历史数据异常不应该阻断本次抽取
            logger.warning("graph rename reconcile skipped (non-fatal): %s", exc)

        with self.db.connect() as conn:
            node_status_map: dict[str, str] = {}
            # 依据边属性提升用：依据节点上已经抽到 direction/polarity/依据原文/出处，
            # 落边时复制到边属性，供同步侧输出 CDSS recommendBasis 读取的平铺键。
            node_props_by_name: dict[str, dict[str, Any]] = {}
            node_section_by_name: dict[str, str] = {}
            # name -> dict_term_code（依据边码域闸用：终点无码 → 边 pending）
            node_code_map: dict[str, str] = {}
            for n in parsed_nodes:
                label = str(n.get("label", ""))
                name = str(n.get("name", ""))
                if not name:
                    continue
                if name in name_redirect:
                    # 已被同码归并到另一个节点：不建行，关系端点已重定向
                    continue
                props = n.get("properties", {}) or {}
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
                    try:
                        from app.services.exam_basis_dict import ExamBasisDict

                        canonical = ExamBasisDict.lookup(self.db, name)
                        if canonical and not dict_term_code:
                            dict_term_code = canonical[0]
                    except Exception as exc:
                        logger.warning("exam basis dict lookup failed (pass-through): %s", exc)

                mention_quote = str(info.get("evidence") or "").strip()[:200]

                # 质量分只回答“抽得可不可信”：身份/内容/证据。边数不参与
                # 打分——它是入库后、过完关系门槛才产生的结果，用它倒推
                # 节点分会让“有没有挂上”污染“抽得准不准”。
                quality_score, quality_flags, score_detail = self._graph_node_quality(
                    label, props, expected_map,
                    has_code=bool(dict_term_code or str(props.get("code") or "").strip()),
                    has_evidence=bool(mention_quote),
                    codable=self._dict_codable_label(label),
                    min_score=min_node_q,
                    reject_score=reject_node_q,
                )
                if dm is not None and getattr(dm, "conflict", False):
                    # 同一写法命中多个标准码：没有自动挂码，显式标记待人工确认
                    quality_flags.append("dict_conflict")

                # 入图状态：未知类/空壳/孤立别名直接拒；其余先 pending，
                # 关系落库后按“主干有出边、叶子挂主干”统一激活。
                props_filled = any(str(v or "").strip() for v in props.values())
                is_empty_shell = (
                    not dict_term_code
                    and not mention_quote
                    and not props_filled
                    and node_rel_count == 0
                )
                if self._looks_like_measurement(name):
                    # 名字里带阈值+单位（"血肌酐水平>265 μmol/L"）不是实体，是一条判断条件。
                    # 这类节点进图谱只会变成谁也查不到的怪节点。
                    status = "rejected"
                    if "invalid_entity_name" not in quality_flags:
                        quality_flags.append("invalid_entity_name")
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
                    # 依据节点码域闸（2026-11 受控抽取）：LabBasis 必须锚上
                    # K_LAB_SUBITEM_DICT，ExamBasis 必须在所见字典 canonical
                    # 名单内。无码依据节点同步出去，recommendBasis 按
                    # b.code = f.code 永远查不到——死数据。落 pending 等
                    # 人工补字典/补 canonical，而不是 active 带病发布。
                    # 例外：所见字典为空（未播种/载入失败）时不打标，避免
                    # 闸门把整类依据标红——但仍落 pending 等字典。
                    status = "pending"
                    exam_gate_ready = True
                    if label == "ExamBasis":
                        try:
                            from app.services.exam_basis_dict import ExamBasisDict

                            exam_gate_ready = bool(ExamBasisDict.all_codes(self.db))
                        except Exception:
                            exam_gate_ready = False
                    if exam_gate_ready and "basis_no_dict_code" not in quality_flags:
                        quality_flags.append("basis_no_dict_code")
                else:
                    status = "pending"

                # ── 溯源对齐结果 ──
                # 字典回填的属性（icd10 等标准编码）不参与原文对齐也不进
                # 分母：编码来自标准字典而非原文，对不齐是必然且正确，
                # 算进"证据 x/y"会把对的数据标红（噪音）。标记来源即可。
                evidence_payload: dict[str, Any] = {}
                merged_aliases = [str(a) for a in (info.get("merged_aliases") or []) if str(a).strip()]
                if merged_aliases:
                    # 同义归并的别名记录（抽取期自动归并 / 人工合并都会写这里），
                    # 审核页展示"已合并：xxx"用，同步侧不消费。
                    evidence_payload["aliases"] = merged_aliases
                if mention_quote:
                    evidence_payload["mention"] = {
                        "quote": mention_quote,
                        "section": str(info.get("section") or "").strip()[:100],
                    }
                    mention_span = _expand_to_sentence(_evidence_entry(mention_quote))
                    if mention_span is not None:
                        evidence_payload["mention"]["page_no"] = mention_span["page_no"]
                        evidence_payload["mention"]["chunk_index"] = mention_span["chunk_index"]
                        # 扩句后的完整句覆盖残句（展示与高亮同步受益）
                        evidence_payload["mention"]["quote"] = mention_span["quote"]
                        if mention_span["section_title"]:
                            evidence_payload["mention"]["section_title"] = mention_span["section_title"]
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
                source_section = str(info.get("section") or "")

                existing = conn.execute(
                    "SELECT id FROM kg_nodes WHERE doc_id = ? AND label = ? AND name = ?",
                    (doc_id, label, name),
                ).fetchone()
                if existing:
                    nid = existing["id"]
                    conn.execute(
                        "UPDATE kg_nodes SET properties_json = ?, status = ?, quality_score = ?, quality_flags = ?, "
                        "score_detail_json = ?, evidence_json = ?, confidence = ?, source_section = ?, "
                        "dict_code = ?, dict_term_code = ?, "
                        # 重抽后内容已变：陈旧的 AI 预审建议必须作废，否则
                        # 「采纳 AI 建议」会把未复审的 v2 内容一键放行。
                        "ai_verdict = NULL, ai_reason = NULL, ai_confidence = NULL, "
                        "ai_reviewed_at = NULL, reviewed_by = NULL, updated_at = ? WHERE id = ?",
                        (self.db.json_dumps(props), status, quality_score, self.db.json_dumps(quality_flags),
                         self.db.json_dumps(score_detail),
                         evidence_json, confidence, source_section, dict_code, dict_term_code, now, nid),
                    )
                else:
                    nid = f"kg_node_{uuid.uuid4().hex[:12]}"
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
                              "score_detail": score_detail})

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
                rel_props = dict(raw_properties) if isinstance(raw_properties, dict) else {}
                fields = relation_fields_for_edge(
                    property_schemas, str(rel_type), name_label.get(start_name, ""), name_label.get(end_name, ""),
                ) or {}
                basis_key = basis_edge_prop.get(rel_type)
                if declared_edge_keys:
                    basis_fields = {basis_key, "evidence_text", "source_name", "reference_range", "role", "strength"}
                    rel_props = {
                        code: value for code, value in rel_props.items()
                        if (code in fields and valid_relation_property(value, fields[code]))
                        or (basis_key and code in basis_fields and code not in fields)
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
                            for alias in (node_props_by_name.get(start_name) or {}).get("aliases") or []:
                                if str(alias).strip():
                                    names.add(str(alias).strip())
                            if not any(n and n in context for n in names):
                                gate_flags.append("basis_evidence_mismatch")
                            # 否定/干扰判定只看**模型引用的那一句**，不能看整段：
                            # 临床指南每段都有"排除/鉴别/禁忌"，按段判定会全灭（实测 22/26 被拦）。
                            if self._BASIS_NEGATION_RE.search(quote_for_check):
                                gate_flags.append("basis_negation_context")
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

                else:
                    # 端点缺失或已被拒：关系拒绝，重抽时重新生成评估
                    if "endpoint_missing" not in rel_flags:
                        rel_flags.append("endpoint_missing")
                    rel_status = "rejected"
                rel_evidence_payload: dict[str, Any] = {}
                if rel_evidence:
                    rel_evidence_payload["quote"] = rel_evidence[:200]
                    rel_span = _evidence_entry(rel_evidence)
                    if rel_span is not None:
                        rel_evidence_payload["page_no"] = rel_span["page_no"]
                        rel_evidence_payload["section_title"] = rel_span["section_title"]
                        rel_evidence_payload["chunk_index"] = rel_span["chunk_index"]
                rel_evidence_json = self.db.json_dumps(rel_evidence_payload) if rel_evidence_payload else ""
                rel_confidence = float(r.get("confidence") or 0)
                existing = conn.execute(
                    "SELECT id, properties_json FROM kg_relationships WHERE doc_id = ? AND start_node_name = ? "
                    "AND relation_type = ? AND end_node_name = ?",
                    (doc_id, start_name, rel_type, end_name),
                ).fetchone()
                if existing:
                    previous = self.db.json_loads(existing["properties_json"], {})
                    if isinstance(previous, dict):
                        for code, schema in fields.items():
                            if code not in rel_props and valid_relation_property(previous.get(code), schema):
                                rel_props[code] = previous[code]
                    rid = existing["id"]
                    conn.execute(
                        "UPDATE kg_relationships SET start_node_id = ?, end_node_id = ?, "
                        "relation_name = ?, properties_json = ?, status = ?, quality_score = ?, quality_flags = ?, "
                        "evidence_json = ?, confidence = ?, "
                        # 同 kg_nodes：重抽即作废陈旧 AI 建议。
                        "ai_verdict = NULL, ai_reason = NULL, ai_confidence = NULL, "
                        "ai_reviewed_at = NULL, reviewed_by = NULL, updated_at = ? WHERE id = ?",
                        (start_id, end_id, rel_cn_name, self.db.json_dumps(rel_props),
                         rel_status, rel_q, self.db.json_dumps(rel_flags),
                         rel_evidence_json, rel_confidence, now, rid),
                    )
                else:
                    rid = f"kg_rel_{uuid.uuid4().hex[:12]}"
                    conn.execute(
                        "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                        "relation_type, relation_name, properties_json, status, quality_score, quality_flags, "
                        "evidence_json, confidence, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (rid, doc_id, start_id, start_name, end_id, end_name, rel_type, rel_cn_name,
                         self.db.json_dumps(rel_props), rel_status, rel_q, self.db.json_dumps(rel_flags),
                         rel_evidence_json, rel_confidence, now, now),
                    )
                relationships.append({
                    "id": rid, "doc_id": doc_id, "start_node_id": start_id, "start_node_name": start_name,
                    "end_node_id": end_id, "end_node_name": end_name,
                    "relation_type": rel_type, "relation_name": rel_cn_name, "properties": rel_props,
                    "status": rel_status, "quality_score": rel_q, "quality_flags": rel_flags,
                })

            # Pass 3: 入图资格（status）在关系全部落库后统一结算：
            # 根类有出边才算入图，叶子经 active 关系挂到根上才入图。
            # pass 1 已把所有非拒节点写成 pending，这里只需把挂上的点亮。
            attached = self._graph_attached_ids(conn, doc_id, root_classes)
            activate_ids = [
                n["id"] for n in nodes
                if n["status"] != "rejected" and n["id"] in attached
            ]
            if activate_ids:
                conn.execute(
                    "UPDATE kg_nodes SET status = 'active', updated_at = ? WHERE id IN ({})".format(
                        ",".join("?" * len(activate_ids))
                    ),
                    (now, *activate_ids),
                )
            for n in nodes:
                if n["status"] != "rejected":
                    n["status"] = "active" if n["id"] in attached else "pending"

            # ── 疾病模板专属规则（2026-11 产品决策）─────────────────────
            # ── 未挂接 = 删除（2026-11 产品决策，取代上一版"只拒疾病"）───────
            # 判据统一：CDSS 的查询永远是"疾病 → X"，一个节点只要挂不到任何
            # 已入图疾病上，**没有任何查询路径能到达它** —— 不管它是疾病本身
            # 还是药品/检验/症状，留着都只是占空间、误导审核（"100% 可信但
            # 未挂接"这种自相矛盾的展示就是这么来的）。
            # 所以：判定不过的节点与关系一律并入 rejected，由下面的 purge 清掉。
            # 代价已知：原文"不推荐用比伐芦定"这类信息会丢，因为模板没有"禁忌"
            # 这种边能表达它 —— 那是模板要补的事，不是留孤儿节点的理由。
            # 例外：依据码域闸落 pending 的节点（basis_no_dict_code）不能清。
            # 它们 pending 的原因是"字典缺码等人工补"，不是挂靠拓扑——
            # README/交付记录承诺的"节点整批 pending 等字典"若被这里清掉，
            # 受控抽取的人工补字典闭环就断了（pending 面板永远空）。
            detached_nodes = [
                n for n in nodes
                if n["status"] == "pending"
                and "basis_no_dict_code" not in (n.get("quality_flags") or [])
            ]
            if detached_nodes:
                detached_names = {str(n["name"]) for n in detached_nodes}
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
                    # 只清触碰被清节点的 pending 边；依据边（终点是存活的
                    # 无码依据节点）保持 pending，审核面板可见。
                    if rel["status"] == "pending" and (
                        rel["start_node_name"] in detached_names
                        or rel["end_node_name"] in detached_names
                    ):
                        rel["status"] = "rejected"
                        if "unattached" not in rel["quality_flags"]:
                            rel["quality_flags"].append("unattached")
                logger.info(
                    "detached purge: rejected %d unattached node(s) (root=%s)",
                    len(detached_nodes), "Disease" in root_classes,
                )

            # ── 收尾清理（回归背景：原为独立事务，主提交成功而清理失败会留
            # 下半态行；移入主 with 块内、主提交前执行，保证原子）─────────
            # 同名异类旧行清理：归名/同名折叠只在内存里合并，上一轮落库的行
            # （如 AMI 改名后与上一轮的 Complication 急性心肌梗死 同名）会留下来，
            # 因为 upsert 键是 (label, name)。这里只删"名字在本次图里、但
            # (label, name) 不在本次图里"的行——不碰本次没抽到的其它数据。
            try:
                keep_pairs = {(str(n["label"]), str(n["name"])) for n in nodes}
                keep_names = {name for _, name in keep_pairs}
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

            # Physical purge: drop only outright rejects. `pending`（前端“未挂接”）
            # 是数据保留态——资产库展示 active+pending，人工补一条关系或修改
            # 结构后由 _refresh_graph_attachment 重新结算；业务同步只推送
            # active 行。这里绝不能顺手删 pending，否则未挂接数据连同补挂入口
            # 一起消失。
            if bool(self._get_config("graph_purge_low_score", True)):
                conn.execute(
                    "DELETE FROM kg_nodes WHERE doc_id = ? AND status = 'rejected'",
                    (doc_id,),
                )
                conn.execute(
                    "DELETE FROM kg_relationships WHERE doc_id = ? AND status = 'rejected'",
                    (doc_id,),
                )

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

