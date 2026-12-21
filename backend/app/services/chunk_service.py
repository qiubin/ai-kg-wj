import re
from dataclasses import dataclass
from typing import Any

from app.core.config import Settings
from app.parsing.diagnostics import set_chunk_extraction_scope
from app.services.prose_reconciliation import reconcile_prose
from app.services.page_continuation import split_chart_footer
from app.parsing.markdown_tables import split_markdown_tables
from app.parsing.base import infer_heading_level, normalize_noise  # noqa: F401  (re-exported for callers)

# Bumped whenever the chunking algorithm changes materially; task_service
# uses it to detect stale chunk sets produced by an older chunker.
# v5: 跑马页眉按「忽略页码/空白」的指纹去重（此前每页页码不同导致去重失效）。
# v6: 表格切片带上表名（[TABLE] 表1 推荐类别）与表注。
# v7: 表格行改用制表符分列（单元格里的半角逗号不再让列右移）。
# v8: 长英文跑马页眉去重、写作组/专家组名单截断、网页打印噪音过滤、幂等数字归一。
# v9: 参考文献后「附录/附表」恢复、超长表格按行组拆分并重复表头、层级路径 section_path、
#     坐标溯源 bboxes 透传、Markdown 管道表结构化切块、page_no=None 安全防护。
# v11: Refresh legacy chunks with source-conservation diagnostics and extraction gate.
# v24: Filter front-matter author/email/DOI metadata, stray reference entries
#      after dual-column appendices, and orphan heading-only chunks; allow
#      geometry-clipped native_prose chunks with normal figure/table citations.
# v25: Reconcile PDF text per page before mixing engine and native chunks.
# v26: Preserve ambiguous repeated blocks instead of deleting them as page furniture.
# v27: Order mixed full-width and two-column native pages.
# v28: Filter confirmed page banners and preserve mixed-page column starts.
# v29: Separate verified chart footers from cross-page diagnostic criteria.
CHUNKER_VERSION = 29


@dataclass
class ChunkDraft:
    content: str
    page_no: int | None
    section_title: str | None
    content_type: str = "text"
    metadata: dict[str, Any] = None

    def __post_init__(self):
        if self.metadata is None:
            self.metadata = {}


# PDF text layers kern digits apart ("2 0 2 4", "1 . 2 4") and pad CJK runs
# with spaces ("《 中国 … 》"); both wreck lexical retrieval downstream.
_CJK_CLASS = "\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af"
_NON_WORD_RE = re.compile(r"[\W_]+", re.UNICODE)
_WORD_CHAR_RE = re.compile(rf"[{_CJK_CLASS}A-Za-z]")

_HEADING_PATTERN = re.compile(
    r"^(?:#{1,6}\s+.+|第[一二三四五六七八九十0-9]+[章节条部].+|"
    r"[0-9]+(?:[.、][0-9]+)*[.、]?\s*[\u4e00-\u9fff\u3040-\u30ffA-Za-z].*)$"
)
_MAX_HEADING_LEN = 60
# Heading lines must not end like a sentence (list items often do).
_SENTENCE_END_RE = re.compile(r"[。！？；;]$")
# Sentence-final punctuation anywhere in a heading line marks body text
# ("0万人。年20"), never a section title.
_MID_SENTENCE_END_RE = re.compile(r"[。！？；;]")
# A line starting with a bare digit immediately followed by CJK/letter is
# almost always a text-layer fragment ("0多万人因烟草失去生命,10预计…"),
# not a numbered heading; real headings separate the number from the label
# ("1.3.5 过量饮酒", "1 生活方式干预", "第三章 诊断").
_BARE_DIGIT_CJK_RE = re.compile(r"^[0-9]+[\u4e00-\u9fff\u3040-\u30ffA-Za-z]")
# Multi-dot numbered headings ("1.3.5 过量饮酒") are almost always real
# headings, while single-dot numbered lines are often list items.
_MULTI_DOT_RE = re.compile(r"^[0-9]+(\.[0-9]+)+")
_CHAPTER_RE = re.compile(r"^第[一二三四五六七八九十0-9]+[章节条部]")
# Fused lines: layout output sometimes merges a heading with the paragraph
# that follows it ("1.3.5 过量饮酒 长期过量饮酒或偶尔大量饮酒..."); the
# heading prefix is the short numbered label before the body text.
_FUSED_HEADING_RE = re.compile(
    r"^([0-9]+(?:[.、][0-9]+)*[.、]?\s*[\u4e00-\u9fff\u3040-\u30ffA-Za-z]"
    r"[\u4e00-\u9fff\u3040-\u30ffA-Za-z·、（）()\- ]{0,14}?)\s+[\u4e00-\u9fff]"
)
# "参考文献" chapter headings; citation entries are noise, but an appendix
# ("附录" / "附表" / "Appendix") placed AFTER references resumes extraction.
_REF_HEADING_RE = re.compile(
    r"^(?:第\s*[0-9一二三四五六七八九十]+\s*[章节部]?\s*)?"
    r"(?:参考文献|参考文献列表|参考书目|References?|Bibliography)$",
    re.IGNORECASE,
)
_APPENDIX_HEADING_RE = re.compile(
    r"^(?:#{1,6}\s*)?(?:附录|附表|附件|Appendix)(?:\s*[0-9一二三四五六七八九十A-Za-z]+)?(?:\s*[:：.\-、]?\s*\S*)?$",
    re.IGNORECASE,
)
# Committee/author-list chapters at the end of guidelines ("中国高血压
# 防治指南(2024年修订版)修订委员会") — name+affiliation lists carry no
# extraction value. "国家卫生健康委员会" style body mentions never match.
_COMMITTEE_HEADING_RE = re.compile(
    r"^(?:中国[^，。；;]{0,30}?)?(?:修订|编写|制定|撰)?委员会(?:名单|成员)?$|"
    r"^(?:编写|修订|制定)人员名单$|"
    r"^(?:写作组|专家组|共识专家组|编写组|核心专家组|起草组|学术委员会)(?:成员)?$|"
    r"^(?:本共识)?(?:执笔专家|主要起草人|专家委员会|审稿专家)$|"
    r"^利益冲突"
)
# High-density author/affiliation roster lines at the tail of Chinese guidelines
# ("何松清（中国人民解放军东部战区总医院），洪梅（南京医科大学第二附属医院）…").
_AFFILIATION_ITEM_RE = re.compile(
    r"[\u4e00-\u9fff]{2,4}\s*[（(][^）)]{2,32}(?:医院|医学中心|医学院|大学|研究所)[）)]"
)
_ROSTER_PREFIX_RE = re.compile(
    r"^(?:写作组成员|专家组成员|共识专家组|本共识执笔专家|执笔专家|审稿专家|编写组成员|指导专家|通讯作者)"
)
_WEB_UI_NOISE_RE = re.compile(
    r"^(?:点击查看表格|点击查看大图|查看原图)$|"
    r"^发表者[：:].{0,120}(?:人已访问|访问人次)|"
    r"^https?://\S+$|"
    r"^[·•\-—]\s*(?:标准与规范|指南与共识|专家共识|临床指南|述评|论著)\s*[·•\-—]$|"
    r"^(?:收稿日期|修回日期|网络首发日期|本文编辑)\s*[:：]?\s*\d{4}|"
    r"^中图分类号\s*[:：]"
)
_FRONT_META_START_RE = re.compile(
    r"^(?:通信作者|通讯作者|基金项目|作者单位|第一作者|文献标志码|文章编号)\s*[:：]|"
    r"^(?:Co-?corresponding\s*Authors?|Corresponding\s*author)\b|"
    r"^DOI\s*[:：]?\s*10\.\d{4,9}",
    re.IGNORECASE,
)
_FRONT_META_ZH_CONT_RE = re.compile(
    r"@|Email|E-mail|邮编|\b\d{6}\b|(?:sinacom|educn|163com|126com|qqcom)|"
    r"(?:医院|重点实验室|分中心|医学中心|医学院|大学|心内科|超声.*科|基金|SFGC|YFF|YFC)",
    re.IGNORECASE,
)
_FRONT_META_STOP_EN_RE = re.compile(
    r"^(?:Abstract|Key\s*words?|Introduction|Background|Methods?|Results?|Conclusion)\b",
    re.IGNORECASE,
)
_REF_DOI_RE = re.compile(r"DOI\s*[:：]?\s*10(?:\.\d{4,9}|\b)", re.IGNORECASE)
_REF_ENTRY_START_RE = re.compile(
    r"^(?:\[\d{1,3}\]|\d{1,3}\s+)[A-Z][A-Za-z\-]{1,24}\s*[A-Z]{1,3}\b"
)
_REF_YEAR_PAGES_DOI_RE = re.compile(
    r"(?:19|20)\d{2}\s*\d{0,4}\s*\d{1,5}\s*[-–—]\s*\d{1,5}.*DOI",
    re.IGNORECASE,
)
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
# Journal running heads ("中国循环杂志 2024 年 10 月 第 39 卷 第 10 期").
_JOURNAL_HEADER_RE = re.compile(
    # Optional leading page marker ("·604·中华高血压杂志…"); the trailing
    # variant is covered because match() only anchors the start.
    r"^(?:[-—·•]\s*\d{1,4}\s*[-—·•]\s*)?"
    r"(?:[\u4e00-\u9fff]{2,}(?:杂志|期刊|学报)|Chinese\s+[A-Za-z]+\s*[A-Za-z]*)"
    # Parenthesised qualifier ("(中英文)", "(电子版)"); without it the common
    # 《中华高血压杂志(中英文)》 running head never matched.
    r"(?:[（(][^）)]{1,16}[）)])?"
    r"\s*[，,．.:：\s]*"
    r"(?:\d{4}\s*年|Vol\.?\s*\d+|第\s*\d+\s*卷|总第\s*\d+\s*期)",
    re.IGNORECASE,
)
# Bare page-number lines ("944", "·944·", "— 944 —").
_PAGE_NUMBER_RE = re.compile(r"^[-—·•]?\s*\d{1,4}\s*[-—·•]?$")
_EDGE_PAGE_MARKER_RE = re.compile(r"^[·•]\s*\d{1,4}\s*[·•]|[·•]\s*\d{1,4}\s*[·•]$")
_BANNER_DOI_RE = re.compile(r"\bdoi\s*[:：]?\s*10\.\d{4,9}/\S+$", re.IGNORECASE)


def _running_head_key(text: str) -> str | None:
    """Require a marked page number or a trailing DOI. Keep all other digits."""
    text = text.strip()
    if not text or "\n" in text or len(text) > 180:
        return None
    title = _EDGE_PAGE_MARKER_RE.sub("", text).strip()
    if title == text and not _BANNER_DOI_RE.search(text):
        return None
    return " ".join(title.split()) or None


def is_noise(text: str) -> bool:
    """True for fragments that carry no retrievable content."""
    stripped = text.strip()
    if len(stripped) < 2:
        return True
    return bool(_NON_WORD_RE.fullmatch(stripped))


def is_heading_line(line: str) -> bool:
    stripped = line.strip()
    return bool(
        stripped
        and 2 <= len(stripped) <= _MAX_HEADING_LEN
        and not _SENTENCE_END_RE.search(stripped)
        and _HEADING_PATTERN.match(stripped)
        and looks_like_heading(stripped)
    )


def looks_like_heading(text: str) -> bool:
    """Structural sanity for a heading candidate: short and mostly words.

    Layout models mislabel table cells ("7.7", "0.8") and whole paragraphs
    as headings; both shapes break section attribution, so they are
    demoted to content.
    """
    stripped = str(text).strip()
    if not stripped or len(stripped) > _MAX_HEADING_LEN:
        return False
    # Fragments of body text ("0万人。年20") contain sentence-final
    # punctuation mid-line; real headings never do.
    if _MID_SENTENCE_END_RE.search(stripped):
        return False
    # "0多万人因烟草失去生命,10预计…" starts mid-sentence: a bare digit
    # glued to CJK/letter is not a numbered label.
    if _BARE_DIGIT_CJK_RE.match(stripped):
        return False
    # Numbered headings never read like a sentence ("50.9岁)的分析显示,与
    # 正常血压相比…"): a clause comma inside a digit-led line is body text.
    # "1、概述" uses 、 and "1 生活方式干预" has no comma, so both stay.
    if stripped[0].isdigit() and ("，" in stripped or "," in stripped):
        return False
    return len(_WORD_CHAR_RE.findall(stripped)) >= 2


def heading_key(text: str) -> str:
    """Whitespace-insensitive identity used to match LLM-confirmed headings."""
    return re.sub(r"\s+", "", str(text)).lower()


# Sentence ends are strong boundaries. A single line break inside a
# paragraph is weak: CJK wraps anywhere, so cutting at every "\n" splits
# words ("将增至每\n年200万人"). Only when neither sentence ends nor clause
# punctuation are in range does the window cut at a line break.
_STRONG_BOUNDARY_RE = re.compile(r"[。！？；;]")
_WEAK_BOUNDARY_RE = re.compile(r"[，、,.\n]")


def _splits_number(text: str, pos: int) -> bool:
    """True when cutting right after `pos` would split a digit run."""
    left = text[pos]
    right = text[pos + 1] if pos + 1 < len(text) else ""
    if left.isdigit() and right.isdigit():
        return True
    # Decimal point between digits ("1.24"): cutting at the dot separates
    # the fractional part from the integer part.
    return bool(
        left == "."
        and right.isdigit()
        and pos > 0
        and text[pos - 1].isdigit()
    )


class ChunkService:
    def __init__(self, settings: Settings):
        self.settings = settings

    def build_chunks(
        self,
        parsed: dict[str, Any],
        doc_title: str,
        confirmed_headings: dict[str, str] | None = None,
    ) -> list[ChunkDraft]:
        blocks = parsed.get("blocks") or []
        diagrams = [b for b in blocks if (b.get("metadata") or {}).get("isolated_diagram")]
        body = parsed
        if diagrams:
            body = {**parsed, "blocks": [b for b in blocks if not (b.get("metadata") or {}).get("isolated_diagram")]}
        source = parsed.get("source_pdf") or {}
        native = [b for page in source.get("pages", []) for b in page.get("reading_blocks", [])]
        native_pages = {b["page_no"] for b in native}
        # Already stitched paragraphs can span a native and an OCR page.
        # Keep the original engine authoritative across that entire span.
        for block in body.get("blocks") or []:
            span = (block.get("metadata") or {}).get("page_range")
            if span and block.get("type") != "table":
                pages = set(range(span[0], span[1] + 1))
                if not pages <= native_pages:
                    native_pages.difference_update(pages)
        native = [b for b in native if b["page_no"] in native_pages]
        if native:
            body = {**body, "metadata": {**(body.get("metadata") or {}), "_native_pages": native_pages}}
        chunks = self._build_chunks(body, doc_title, confirmed_headings)
        if native:
            # Existing table chunks remain authoritative. Rebuild prose from
            # native source rows so font/layout mistakes are corrected upstream,
            # while verifying that no non-duplicate original prose is silently lost.
            retained = []
            replaced_candidates = []
            for chunk in chunks:
                pages = {chunk.page_no, *(chunk.metadata.get("page_range") or [])}
                for box in chunk.metadata.get("bboxes", []):
                    pages.add(box.get("page_no"))
                if chunk.content_type == "table" or chunk.metadata.get("suspected_diagram") or not pages <= native_pages:
                    retained.append(chunk)
                else:
                    replaced_candidates.append(chunk)
            # Native prose can repeat a caption already bound to a table.
            # Exclude only exact, same-page matches immediately above its box.
            captions = {}
            for chunk in retained:
                title = chunk.metadata.get("table_caption")
                if chunk.content_type == "table" and title and chunk.content.startswith("[TABLE] "):
                    captions[chunk.page_no, heading_key(title)] = chunk.metadata.get("bboxes", [])

            def duplicate_caption(block):
                box = block.get("metadata", {}).get("bbox")
                if not box:
                    return False
                boxes = captions.get((block.get("page_no"), heading_key(block["text"])), [])
                return any(item.get("page_no") == block.get("page_no")
                           and (table := item.get("bbox")) and 0 <= table[1] - box[3] <= 16
                           and table[0] <= box[0] < box[2] <= table[2] for item in boxes)

            # Native PDF rows may lose the space after a section number.
            # Trust a title only on the exact page specified by the PDF outline.
            toc = {(entry.get("page_no"), heading_key(entry.get("title") or "")): entry["title"]
                   for entry in (parsed.get("metadata") or {}).get("toc") or []
                   if isinstance(entry, dict) and entry.get("title")}
            native = [dict(b, outline_title=toc.get((b["page_no"], heading_key(b["text"]))))
                      for b in native if not duplicate_caption(b)]
            native, footers = split_chart_footer(native, body.get("blocks") or [])
            for group in footers:
                retained.append(ChunkDraft(
                    "\n".join(row["text"] for row in group), group[0]["page_no"], None,
                    metadata={"doc_title": doc_title, "block_id": group[0]["id"],
                              "block_ids": [row["id"] for row in group],
                              "page_no": group[0]["page_no"], "chunker_version": CHUNKER_VERSION,
                              "needs_review": True, "review_region": "chart_footer",
                              "extraction_eligible": False,
                              "bboxes": [box for row in group
                                         for box in self._extract_block_bboxes(row, row["page_no"])]},
                ))
            prose = self._chunks_from_blocks(native, doc_title, body["metadata"])
            unmatched_retained = reconcile_prose(
                replaced_candidates,
                retained,
                prose,
                diagrams,
                source.get("pages", []),
                body.get("blocks", []),
                lambda line: is_noise(line) or self._is_decorative_block(line),
                self.settings.chunk_size,
            )
            chunks = self._resolve_heading_only_chunks(
                sorted([*retained, *prose, *unmatched_retained], key=lambda chunk: chunk.page_no or 0)
            )
        for diagram in diagrams:
            graph = diagram["metadata"].get("diagram_evidence") or {}
            content = "[流程图文字：箭头及分支关系待复核]\n" + diagram["text"]
            if graph.get("relationships_verified") and graph.get("edges"):
                lines = ["[流程图] " + graph["caption"].replace("\n", " ")]
                for i, node in enumerate(graph["nodes"]):
                    lines.append(f"N{i+1} " + node["text"].replace("\n", " "))
                for edge in graph["edges"]:
                    label = f" [{edge['label']}]" if edge.get("label") else ""
                    lines.append(f"N{edge['source']+1}{label} → N{edge['target']+1}")
                # Keep each verified edge together with its own source, label
                # and target. Never infer reachability through another branch.
                for edge in graph["edges"]:
                    left = graph["nodes"][edge["source"]]["text"].replace("\n", " ")
                    right = graph["nodes"][edge["target"]]["text"].replace("\n", " ")
                    branch = f" [{edge['label']}]" if edge.get("label") else ""
                    lines.append(f"[连接] {left}{branch} → {right}")
                if graph.get("notes"):
                    lines.append(graph["notes"].replace("\n", " "))
                content = "\n".join(lines)
            chunks.append(ChunkDraft(
                content,
                diagram["page_no"], diagram.get("section_title"),
                metadata={**diagram["metadata"], "block_id": diagram["id"], "doc_title": doc_title,
                          "chunker_version": CHUNKER_VERSION, "content_type": "text",
                          "bboxes": self._extract_block_bboxes(diagram, diagram["page_no"])},
            ))
        for page in source.get("pages", []):
            n = page["page_no"]
            for idx, region in enumerate(page.get("image_prose", [])):
                if n not in native_pages and any(
                    c.page_no == n and heading_key(region["text"]) in heading_key(c.content)
                    for c in chunks
                ):
                    continue
                chunks.append(ChunkDraft(
                    region["text"], n, None,
                    metadata={"block_id": f"image_{n}_{idx}", "doc_title": doc_title,
                              "page_no": n, "chunker_version": CHUNKER_VERSION, "content_type": "text",
                              "image_prose": True, "ocr_min_confidence": region["min_confidence"],
                              "bboxes": [{"page_no": n, "bbox": region["bbox"]}]},
                ))
            for idx, region in enumerate(page.get("review_regions", [])):
                chunks.append(ChunkDraft(
                    "[版面关系待复核] " + region["caption"] + "\n" + region["text"], n, None,
                    metadata={"block_id": f"review_{n}_{idx}", "doc_title": doc_title,
                              "page_no": n, "chunker_version": CHUNKER_VERSION, "content_type": "text",
                              "needs_review": True, "review_region": region["code"],
                              "bboxes": [{"page_no": n, "bbox": region["bbox"]}]},
                ))
        if diagrams or any(page.get("review_regions") or page.get("image_prose") for page in source.get("pages", [])):
            chunks.sort(key=lambda chunk: chunk.page_no or 0)
        set_chunk_extraction_scope(parsed, chunks)
        return chunks

    def _build_chunks(
        self, parsed: dict[str, Any], doc_title: str, confirmed_headings: dict[str, str] | None,
    ) -> list[ChunkDraft]:
        blocks = parsed.get("blocks") or []
        if blocks:
            chunks = self._chunks_from_blocks(
                blocks, doc_title, parsed.get("metadata") or {}, confirmed_headings
            )
            if chunks:
                chunks = self._merge_small_fragments(chunks)
                if (parsed.get("metadata") or {}).get("page_numbers_known") is False:
                    for chunk in chunks:
                        chunk.page_no = None
                        chunk.metadata["page_no"] = None
                        chunk.metadata["page_numbers_known"] = False
                return chunks

        text = parsed.get("markdown") or parsed.get("text") or ""
        pages = parsed.get("pages") or []
        if pages and len(pages) > 1:
            return self._merge_small_fragments(self._chunks_from_pages(pages, doc_title))
        return self._merge_small_fragments(
            self._chunks_from_text(
                text, doc_title, page_no=1, section_title=None, extra_metadata={}
            )
        )

    # ── blocks path (docling / docx structured output) ──

    @staticmethod
    def _split_fused_block(raw_text: str) -> tuple[str, str] | None:
        """Split a heading fused with its first paragraph (raw, pre-normalize).

        Layout output merges "1.3.5 过量饮酒" with the following sentence
        into one line. Returns (heading, body) or None. Only multi-dot
        numbered or chapter prefixes split; plain sentences and single-dot
        list items are untouched.
        """
        stripped = raw_text.strip()
        if "\n" in stripped:
            stripped = stripped.split("\n", 1)[0].strip()
        # PDF text layers kern digits apart ("1 . 3 . 5"); fix only the
        # digit spacing so the numbered prefix still matches, while the CJK
        # space between heading and body (needed as the boundary) stays.
        digits_fixed = re.sub(r"(?<=[\d.]) (?=[\d.])", "", stripped)
        fused = _FUSED_HEADING_RE.match(digits_fixed)
        if not fused:
            return None
        prefix = fused.group(1)
        if not (_MULTI_DOT_RE.match(prefix) or _CHAPTER_RE.match(prefix)):
            return None
        heading = prefix.strip()
        rest = digits_fixed[fused.end(1):].strip()
        if not rest:
            return None
        # A short mixed-language heading ("4.4.11 Friedreich 共济失调")
        # contains a space too, but has no attached body paragraph.
        if len(digits_fixed) <= _MAX_HEADING_LEN and not _MID_SENTENCE_END_RE.search(rest):
            return None
        return heading, rest

    @staticmethod
    def _is_decorative_block(text: str) -> bool:
        """True for single-line journal running heads, bare page numbers and web-print UI text.

        Multi-line blocks are never decorative, so body paragraphs that
        mention years/journals pass through untouched.
        """
        stripped = text.strip()
        if "\n" in stripped:
            return False
        header = _JOURNAL_HEADER_RE.match(stripped)
        if header:
            suffix = re.sub(r"[年月第卷期总]", "", stripped[header.end():])
            # A running head fused with Chinese body/caption text is not a
            # disposable banner. Keep it rather than lose the paragraph.
            if not re.search(r"[\u4e00-\u9fff]", suffix):
                return True
        return (
            bool(_PAGE_NUMBER_RE.match(stripped))
            or bool(_WEB_UI_NOISE_RE.match(stripped))
        )

    @staticmethod
    def _is_roster_block(text: str) -> bool:
        """True for tail-of-document author/expert hospital rosters with no heading."""
        stripped = (text or "").strip()
        if not stripped:
            return False
        hits = len(_AFFILIATION_ITEM_RE.findall(stripped))
        if hits >= 4:
            return True
        if _ROSTER_PREFIX_RE.match(stripped) and hits >= 2:
            return True
        return False

    @staticmethod
    def _is_front_meta_start(text: str) -> str | None:
        """Return 'zh', 'en', or 'single' when a page-1 block starts journal metadata."""
        stripped = (text or "").strip()
        if not stripped or "\n" in stripped:
            return None
        if re.match(r"^(?:Co-?corresponding\s*Authors?|Corresponding\s*author)", stripped, re.IGNORECASE):
            return "en"
        if re.match(r"^(?:通信作者|通讯作者|作者单位|第一作者)\s*[:：]", stripped):
            return "zh"
        if re.match(r"^(?:基金项目|文献标志码|文章编号)\s*[:：]", stripped):
            return "single"
        if re.match(r"^DOI\s*[:：]?\s*10\.\d{4,9}", stripped, re.IGNORECASE):
            return "single"
        return None

    @staticmethod
    def _is_front_meta_continuation(text: str, lang: str) -> bool:
        stripped = (text or "").strip()
        if not stripped or "\n" in stripped:
            return False
        if lang == "en":
            if _CJK_CHAR_RE.search(stripped) or _FRONT_META_STOP_EN_RE.match(stripped):
                return False
            # Stop if this looks like an English body sentence (multi-word prose
            # ending with a period and without email/affiliation markers).
            if stripped.endswith(".") and " " in stripped and not re.search(
                r"@|Email|University|Hospital|Department|Laboratory|Institute|Society|Association|Committee|China",
                stripped, re.IGNORECASE,
            ):
                return False
            return True
        if lang == "zh":
            if re.match(r"^(?:摘要|关键词|引言|前言|一、|1[\s.、])", stripped):
                return False
            return bool(_FRONT_META_ZH_CONT_RE.search(stripped))
        if lang == "single":
            # Wrapped grant number line like "(2021SFGC0503)".
            return bool(re.match(r"^[（(][A-Za-z0-9\-_,，、\s]{4,40}[）)]$", stripped))
        return False

    @staticmethod
    def _is_stray_reference_line(text: str) -> bool:
        stripped = (text or "").strip()
        if not stripped:
            return False
        if _REF_DOI_RE.search(stripped) or _REF_YEAR_PAGES_DOI_RE.search(stripped):
            return True
        if _REF_ENTRY_START_RE.match(stripped) and not _CJK_CHAR_RE.search(stripped):
            return True
        return False

    @staticmethod
    def _is_stray_reference_continuation(text: str) -> bool:
        stripped = (text or "").strip()
        if not stripped or _CJK_CHAR_RE.search(stripped):
            return False
        if stripped.startswith(("□", "☐", "☑")):
            return False
        return True

    @staticmethod
    def _is_reference_heading(text: str) -> bool:
        return bool(_REF_HEADING_RE.match(str(text).strip()))

    @staticmethod
    def _is_appendix_heading(text: str) -> bool:
        """True for appendix/supplement headings that resume content after references."""
        stripped = str(text).strip()
        if not stripped or len(stripped) > _MAX_HEADING_LEN:
            return False
        if _MID_SENTENCE_END_RE.search(stripped):
            return False
        return bool(_APPENDIX_HEADING_RE.match(stripped))

    _split_markdown_tables = staticmethod(split_markdown_tables)

    @staticmethod
    def _extract_block_bboxes(block: dict[str, Any], page_no: int | None) -> list[dict[str, Any]]:
        """Collect provenance bbox entries from a block's metadata."""
        meta = block.get("metadata") or {}
        entries: list[dict[str, Any]] = []
        multi = meta.get("bboxes")
        if isinstance(multi, list):
            for item in multi:
                if isinstance(item, dict) and item.get("bbox"):
                    entries.append(item)
        if not entries and meta.get("bbox"):
            entries.append({"page_no": int(page_no or 0), "bbox": meta["bbox"]})
        return entries

    def _build_table_chunks(
        self,
        block: dict[str, Any],
        doc_title: str,
        page_no: int | None,
        current_section: str,
        section_path: list[str],
        parse_metadata: dict[str, Any],
    ) -> list[ChunkDraft]:
        """Build one or more table chunks; split oversized tables repeating caption+header+footnote."""
        table = block.get("table")
        shared = ((block.get("metadata") or {}).get("native_matrix") or {}).get("shared_rows")
        if shared:
            table = [list(row) for row in table]
            for item in shared:
                table[item["row"]][1] = " / ".join(item["labels"])
        if ((block.get("metadata") or {}).get("native_matrix") or {}).get("column_group"):
            # Separate lines of a grouped cell are distinct source entries.
            # Keep boundaries visible even between two Chinese characters.
            table = [[cell.replace("\n", " ") for cell in row] for row in table]
        raster = (block.get("metadata") or {}).get("raster_matrix") or {}
        if raster.get("text_consistent"):
            # Carry vertical spans into the plain-text view only. Do not
            # infer any visual finding from a placeholder.
            table = [list(row) for row in table]
            for cell in raster["cells"]:
                for row in range(cell["row"]+1, cell["row"]+cell["rowspan"]):
                    table[row][cell["column"]] = cell["text"]
        rendered = self._render_table(table)
        if not rendered.strip():
            return []

        block_id = block.get("id") or ""
        block_meta = block.get("metadata") or {}
        caption = (block.get("text") or "").strip()
        base_header = "[TABLE]" if not caption or caption == "表格" else f"[TABLE] {caption}"
        if raster.get("text_consistent"):
            base_header += "（仅文字列，图像内容未解读）"
        footnote = str(block_meta.get("table_footnote") or "").strip()
        bboxes = self._extract_block_bboxes(block, page_no)
        page_range = block_meta.get("page_range")
        max_table_chars = max(
            int(getattr(self.settings, "parser_max_table_chunk_chars", 2400)),
            self.settings.chunk_size * 2,
        )

        def make_chunk(
            content_text: str,
            part_index: int | None = None,
            parts_total: int | None = None,
            source_row_range: list[int] | None = None,
        ) -> ChunkDraft:
            meta: dict[str, Any] = {
                "doc_title": doc_title,
                "block_id": block_id,
                "table_caption": caption,
                "section_title": current_section or "",
                "section_path": list(section_path),
                "page_no": page_no or 0,
                "content_type": "table",
                "chunker_version": CHUNKER_VERSION,
                "parser_contract_version": parse_metadata.get("parser_contract_version", ""),
            }
            for key in ("needs_review", "review_reasons", "table_recovery", "table_recovery_candidate",
                        "cell_repairs", "cell_position_conflicts", "native_matrix", "raster_matrix"):
                if key in block_meta:
                    meta[key] = block_meta[key]
            if bboxes:
                meta["bboxes"] = bboxes
            if page_range:
                meta["page_range"] = page_range
            if source_row_range:
                meta["source_row_range"] = source_row_range
            if len(content_text) > max_table_chars:
                meta["oversized_row_group"] = True
                meta["needs_review"] = True
            if part_index is not None and parts_total is not None:
                meta["table_part"] = part_index
                meta["table_parts_total"] = parts_total
            return ChunkDraft(
                content=content_text,
                page_no=page_no,
                section_title=current_section or caption or "table",
                content_type="table",
                metadata=meta,
            )

        full_content = f"{base_header}\n{rendered}" + (f"\n{footnote}" if footnote else "")
        if block_meta.get("suspected_diagram"):
            text = "\n".join(str(cell) for row in table for cell in row if str(cell).strip())
            if block_meta.get("source_regions"):
                text += "\n[原始区域文字]\n" + "\n".join(s["text"] for s in block_meta["source_regions"])
            chunk = make_chunk("[疑似流程图局部文字：箭头及分支关系未恢复]\n" + text)
            chunk.content_type = "text"
            chunk.metadata["content_type"] = "text"
            chunk.metadata["suspected_diagram"] = True
            return [chunk]
        source_regions = block_meta.get("source_regions") or []
        if source_regions:
            source_text = "\n".join(str(s.get("text") or "") for s in source_regions)
            # Never present an incomplete matrix as a reliable column mapping.
            # Keep the original region as its own source unit for review.
            full_content += "\n[原始区域文字：表格内容存在差异，行列对应待复核]\n" + source_text
            chunk = make_chunk(full_content)
            chunk.metadata["source_regions"] = source_regions
            return [chunk]
        if (
            len(full_content) <= max_table_chars
            or not (isinstance(table, list) and len(table) >= 3 and isinstance(table[0], list))
        ):
            return [make_chunk(full_content)]

        # Split oversized matrix by row groups while preserving header row + caption + footnote.
        header_row = self._render_row(table[0])
        # Keep merged/blank-label row groups intact without inventing labels.
        row_groups: list[list[str]] = []
        for row in table[1:]:
            line = self._render_row(row)
            if row_groups and row and not str(row[0]).strip():
                row_groups[-1].append(line)
            else:
                row_groups.append([line])
        body_lines = ["\n".join(group) for group in row_groups]
        overhead = len(base_header) + len(header_row) + len(footnote) + 32
        row_budget = max(300, max_table_chars - overhead)

        groups: list[list[str]] = []
        current_rows: list[str] = []
        current_len = 0
        for row_line in body_lines:
            line_len = len(row_line) + 1
            if current_rows and current_len + line_len > row_budget:
                groups.append(current_rows)
                current_rows = [row_line]
                current_len = line_len
            else:
                current_rows.append(row_line)
                current_len += line_len
        if current_rows:
            groups.append(current_rows)

        if len(groups) <= 1:
            return [make_chunk(full_content)]

        total = len(groups)
        drafts: list[ChunkDraft] = []
        row_start = 1
        group_start = 0
        for idx_part, row_group in enumerate(groups, start=1):
            part_header = (
                f"[TABLE] {caption} (第{idx_part}/{total}部分)"
                if caption and caption != "表格"
                else f"[TABLE] (第{idx_part}/{total}部分)"
            )
            body_text = "\n".join([header_row, *row_group])
            content_text = f"{part_header}\n{body_text}" + (f"\n{footnote}" if footnote else "")
            row_count = sum(len(g) for g in row_groups[group_start:group_start + len(row_group)])
            drafts.append(make_chunk(content_text, part_index=idx_part, parts_total=total,
                                     source_row_range=[row_start, row_start + row_count]))
            row_start += row_count
            group_start += len(row_group)
        return drafts

    @staticmethod
    def _is_noise_heading(text: str) -> bool:
        """Pure-text chapter titles that cut the document: reference lists
        and committee/author lists (both are noise for extraction)."""
        stripped = str(text).strip()
        return bool(
            _REF_HEADING_RE.match(stripped)
            or _COMMITTEE_HEADING_RE.match(stripped)
        )

    @staticmethod
    def _deterministic_heading_line(
        lines: list[str], index: int, stripped: str
    ) -> tuple[str, int] | None:
        """Heuristic heading check for the no-confirmation path.

        Returns (heading_text, rest_offset) when the line is a heading;
        rest_offset points past the heading inside a fused line so the
        trailing paragraph is kept as content. None means content.

        Chapter headings ("第三章 诊断") always count. Multi-dot numbered
        headings ("1.3.5 过量饮酒") almost always count, even when fused
        with the paragraph that follows. Single-dot numbered lines only
        count when neither neighbour is itself numbered, which filters
        consecutive list items ("1. 减少钠盐摄入\n2. 增加钾盐摄入").
        """
        if re.match(r"^(?:19|20)\d{2}\s*年", stripped):
            return None
        if is_heading_line(stripped):
            if _CHAPTER_RE.match(stripped) or _MULTI_DOT_RE.match(stripped):
                return stripped, len(stripped)
            prev = lines[index - 1].strip() if index > 0 else ""
            nxt = lines[index + 1].strip() if index + 1 < len(lines) else ""
            if prev and is_heading_line(prev):
                return None
            if nxt and is_heading_line(nxt):
                return None
            return stripped, len(stripped)
        # Fused line: "1.3.5 过量饮酒 长期过量饮酒...健康。" — the layout
        # model merged the heading with its first paragraph. Only numbered
        # (multi-dot / chapter) prefixes split, so plain sentences and
        # single-dot list items are untouched.
        fused = _FUSED_HEADING_RE.match(stripped)
        if fused:
            prefix = fused.group(1)
            if _MULTI_DOT_RE.match(prefix) or _CHAPTER_RE.match(prefix):
                return prefix.strip(), len(prefix)
        return None

    def _chunks_from_blocks(
        self,
        blocks: list[dict[str, Any]],
        doc_title: str,
        parse_metadata: dict[str, Any],
        confirmed_headings: dict[str, str] | None = None,
    ) -> list[ChunkDraft]:
        confirmed_keys = set(confirmed_headings) if confirmed_headings else None

        # Pass 0: expand any embedded Markdown pipe tables in text blocks.
        expanded_blocks: list[dict[str, Any]] = []
        for block in blocks:
            btype = str(block.get("type") or "text").lower()
            if btype == "text":
                expanded_blocks.extend(self._split_markdown_tables(block))
            else:
                expanded_blocks.append(block)

        # Pass 1: normalize text and drop pure noise fragments.
        cleaned: list[dict[str, Any]] = []
        for block in expanded_blocks:
            block_type = str(block.get("type") or "text").lower()
            if block_type == "table":
                cleaned.append(block)
                continue
            raw_text = block.get("text") or ""
            # Fused headings must split BEFORE normalization: normalize_noise
            # removes the CJK space between heading and body ("酒 长"), which
            # would hide the boundary from the inline scanner.
            fused = self._split_fused_block(raw_text)
            if fused is not None:
                heading_part, body_part = fused
                if normalize_noise(heading_part):
                    cleaned.append({**block, "type": "heading", "text": normalize_noise(heading_part)})
                if normalize_noise(body_part):
                    cleaned.append({**block, "type": "text", "text": normalize_noise(body_part)})
                continue
            text = normalize_noise(raw_text)
            if not text or is_noise(text):
                continue
            # Journal running heads and bare page numbers carry no
            # retrievable content (single-line blocks only, so body
            # paragraphs mentioning years/journals are never touched).
            if self._is_decorative_block(text):
                continue
            cleaned.append({**block, "type": block_type, "text": text})

        # Pass 2: remove confirmed page banners before DOI/reference handling.
        cleaned = self._drop_running_headers(cleaned)
        source_ranges = {
            b.get("id"): (b.get("metadata") or {}).get("page_range")
            or [b.get("page_no") or 0, b.get("page_no") or 0]
            for b in cleaned
        }
        source_types = {b.get("id"): b.get("type") for b in cleaned}

        # Pass 3: merge consecutive small blocks of the same section into
        # ~chunk_size semantic chunks; headings and tables are boundaries.
        chunks: list[ChunkDraft] = []
        current_section = ""
        section_stack: list[tuple[int, str]] = []
        buffer: list[str] = []
        buffer_page: int | None = None
        buffer_section = ""
        buffer_section_path: list[str] = []
        buffer_block_ids: list[str] = []
        buffer_bboxes: list[dict[str, Any]] = []
        buffer_has_content = False
        # Reference lists at the end of medical guidelines are citation
        # noise: once a 参考文献 heading appears past 40% of the document,
        # citations are skipped — unless an explicit 附录/附表/Appendix heading
        # appears afterwards, which resumes extraction for clinical appendices.
        total_pages = max(
            (int(b.get("page_no") or b.get("page") or 0) for b in cleaned),
            default=0,
        )
        ref_threshold_page = max(1, int(total_pages * 0.4))
        in_references = False
        in_stray_reference = False
        front_meta_lang: str | None = None

        def push_heading(heading_text: str, level: int = 0) -> None:
            nonlocal current_section
            lvl = int(level) if level and int(level) > 0 else infer_heading_level(heading_text, default=1)
            while section_stack and section_stack[-1][0] >= lvl:
                section_stack.pop()
            section_stack.append((lvl, heading_text))
            current_section = heading_text

        def flush() -> None:
            nonlocal buffer_has_content
            if not buffer:
                return
            # Normalize the joined text once more so wrapped numbers split
            # across block boundaries ("…8" + "0多万人…") merge back into
            # "…80多万人…" before the window cuts at them.
            joined = normalize_noise("\n".join(buffer))
            pieces = self._sliding_window(
                joined, self.settings.chunk_size, self.settings.chunk_overlap
            )
            for piece in pieces:
                # A whole buffer that stays under the size limit is one
                # semantic unit — keep it even when short. Only the tail
                # fragments of an oversized window are dropped as noise.
                if not piece.strip():
                    continue
                metadata: dict[str, Any] = {
                    "doc_title": doc_title,
                    "block_id": buffer_block_ids[0] if buffer_block_ids else "",
                    "block_ids": list(buffer_block_ids),
                    "section_title": buffer_section or "",
                    "section_path": list(buffer_section_path),
                    "page_no": buffer_page or 0,
                    "content_type": "text",
                    "chunker_version": CHUNKER_VERSION,
                    "parser_contract_version": parse_metadata.get("parser_contract_version", ""),
                }
                is_heading_only = (
                    not buffer_has_content
                    and bool(buffer_section)
                    and (
                        (bool(buffer_block_ids) and all(source_types.get(bid) == "heading" for bid in buffer_block_ids))
                        or heading_key(piece) == heading_key(buffer_section)
                    )
                )
                metadata["heading_only"] = is_heading_only
                if buffer_bboxes:
                    metadata["bboxes"] = list(buffer_bboxes)
                pages = [int(p) for bid in buffer_block_ids for p in source_ranges.get(bid, []) if p]
                if pages and min(pages) != max(pages):
                    metadata["page_range"] = [min(pages), max(pages)]
                chunks.append(
                    ChunkDraft(
                        content=piece.strip(),
                        page_no=buffer_page,
                        section_title=buffer_section or None,
                        content_type="text",
                        metadata=metadata,
                    )
                )
            buffer.clear()
            buffer_block_ids.clear()
            buffer_bboxes.clear()
            buffer_has_content = False

        def append_text(
            text: str,
            page_no: int | None,
            block_id: str,
            bboxes: list[dict[str, Any]] | None = None,
            *,
            is_heading: bool = False,
        ) -> None:
            nonlocal buffer_page, buffer_section, buffer_section_path, buffer_has_content
            if buffer and len("\n".join(buffer)) + len(text) + 1 > self.settings.chunk_size:
                flush()
            if not buffer:
                buffer_page = page_no
                buffer_section = current_section
                buffer_section_path = [title for _, title in section_stack]
                buffer_has_content = False
            buffer.append(text)
            if not is_heading:
                buffer_has_content = True
            if block_id and (not buffer_block_ids or buffer_block_ids[-1] != block_id):
                buffer_block_ids.append(block_id)
            if bboxes:
                for entry in bboxes:
                    if not buffer_bboxes or buffer_bboxes[-1] != entry:
                        buffer_bboxes.append(entry)

        def apply_inline_heading(
            text: str,
            page_no: int | None,
            block_id: str,
            bboxes: list[dict[str, Any]] | None = None,
        ) -> bool:
            """Split a block at every inline heading line, if any.

            Returns True when at least one heading boundary was applied. With a
            confirmed heading map only listed headings count (also as a prefix
            of a fused line); otherwise the regex heuristic decides, with a
            list-item guard and the reference-chapter cut-off.
            """
            nonlocal in_references
            lines = text.split("\n")
            applied = False
            pending: list[str] = []
            safe_page = int(page_no or 0)
            for index, line in enumerate(lines):
                stripped = line.strip()
                if not stripped:
                    continue
                # Pure-text noise titles (参考文献 / 修订委员会) pause extraction
                # until an explicit appendix heading appears.
                if self._is_noise_heading(stripped) and safe_page > ref_threshold_page:
                    if pending:
                        append_text("\n".join(pending), page_no, block_id, bboxes)
                    flush()
                    in_references = True
                    return True
                heading_text: str | None = None
                rest_offset = len(stripped)
                if confirmed_headings is not None:
                    key = heading_key(stripped)
                    if key in confirmed_headings:
                        heading_text = stripped
                    else:
                        # Layout output sometimes fuses a heading with the
                        # paragraph that follows it ("1.3.3 增龄增龄是...");
                        # a confirmed heading prefix still anchors a split.
                        for cand_key, cand_text in confirmed_headings.items():
                            if key.startswith(cand_key) and len(stripped) > len(cand_text):
                                heading_text = cand_text
                                # Candidate matching ignores whitespace, so
                                # its raw length is not a source-text offset.
                                seen = 0
                                for pos, char in enumerate(stripped):
                                    if not char.isspace():
                                        seen += len(char.lower())
                                    if seen >= len(cand_key):
                                        rest_offset = pos + 1
                                        break
                                break
                else:
                    detected = self._deterministic_heading_line(lines, index, stripped)
                    if detected is not None:
                        heading_text, rest_offset = detected
                if heading_text is None:
                    pending.append(lines[index])
                    continue
                # 参考文献 heading past the guard page pauses extraction.
                if self._is_reference_heading(heading_text) and safe_page > ref_threshold_page:
                    if pending:
                        append_text("\n".join(pending), page_no, block_id, bboxes)
                    flush()
                    in_references = True
                    return True
                prefix = "\n".join(pending).strip()
                if prefix:
                    append_text(prefix, page_no, block_id, bboxes)
                pending = []
                flush()
                push_heading(heading_text)
                append_text(heading_text, page_no, block_id, bboxes, is_heading=True)
                rest = stripped[rest_offset:].strip()
                if rest:
                    append_text(rest, page_no, block_id, bboxes)
                applied = True
            remaining = "\n".join(pending).strip()
            if applied and remaining:
                append_text(remaining, page_no, block_id, bboxes)
            return applied

        for block in cleaned:
            block_type = block["type"]
            page_no = block.get("page_no") or block.get("page")
            safe_page = int(page_no or 0)
            block_id = block.get("id") or ""
            block_bboxes = self._extract_block_bboxes(block, page_no)

            # Never let an OCR-only page share a replaceable native draft.
            native_pages = parse_metadata.get("_native_pages")
            if buffer and native_pages and buffer_page != page_no:
                if (block.get("metadata") or {}).get("native_prose"):
                    if any(n not in native_pages for n in range(buffer_page or 0, safe_page)):
                        flush()
                elif buffer_page in native_pages or page_no in native_pages:
                    flush()
            if safe_page != 1:
                front_meta_lang = None

            if in_references:
                # Resume if an explicit appendix ("附录" / "附表" / "Appendix")
                # starts after the reference/committee section.
                if block_type != "table":
                    first_line = str(block.get("text") or "").strip().split("\n", 1)[0].strip()
                    if self._is_appendix_heading(first_line):
                        in_references = False
                        in_stray_reference = False
                        push_heading(first_line, int(block.get("level") or 1))
                        append_text(block["text"], page_no, block_id, block_bboxes)
                continue

            if block_type != "table" and safe_page == 1:
                meta_kind = self._is_front_meta_start(block["text"])
                if meta_kind:
                    flush()
                    front_meta_lang = meta_kind
                    continue
                if front_meta_lang:
                    if self._is_front_meta_continuation(block["text"], front_meta_lang):
                        continue
                    front_meta_lang = None

            if block_type != "table" and safe_page > ref_threshold_page:
                if self._is_stray_reference_line(block["text"]):
                    flush()
                    in_stray_reference = True
                    continue
                if in_stray_reference:
                    if self._is_stray_reference_continuation(block["text"]):
                        continue
                    in_stray_reference = False

            if block_type == "table":
                flush()
                chunks.extend(
                    self._build_table_chunks(
                        block,
                        doc_title,
                        page_no,
                        current_section,
                        [title for _, title in section_stack],
                        parse_metadata,
                    )
                )
                continue

            text = block["text"]
            if block.get("paragraph_start"):
                flush()
            if block.get("outline_title") and (block.get("metadata") or {}).get("native_prose"):
                flush()
                push_heading(block["outline_title"])
                append_text(text, page_no, block_id, block_bboxes, is_heading=True)
                continue
            if block_type == "heading":
                if confirmed_keys is not None:
                    trusted = heading_key(text) in confirmed_keys or self._is_appendix_heading(text)
                else:
                    # Deterministic path: the layout model mislabels table
                    # cells ("7.7") and whole paragraphs as headings; only
                    # structurally plausible ones may act as boundaries.
                    trusted = looks_like_heading(text) or self._is_appendix_heading(text)
                if self._is_noise_heading(text) and safe_page > ref_threshold_page:
                    flush()
                    in_references = True
                    continue
                if not trusted:
                    append_text(text, page_no, block_id, block_bboxes)
                    continue
                # 语义分块：换节不立即 flush —— 段落块已在引擎层合并
                # （~200-400 字），同一节的后续小标题继续装填至软上限再切。
                # 不同顶级节（level 1-2）仍是硬边界，防止跨节语义混杂。
                level = int(block.get("level") or 0)
                same_section = (
                    buffer_section
                    and current_section
                    and buffer_section == current_section
                )
                if (
                    level <= 2
                    or len("\n".join(buffer)) > self.settings.chunk_size * 0.6
                    or not same_section
                ):
                    flush()
                push_heading(text, level)
                append_text(text, page_no, block_id, block_bboxes, is_heading=True)
                continue

            # text / list: skip tail-of-document author/expert affiliation rosters
            # that appear without a standalone committee heading.
            if safe_page > ref_threshold_page and self._is_roster_block(text):
                flush()
                continue
            # an inline numbering header ("1.3.5 过量饮酒") that
            # the layout model missed still re-anchors the section.
            if apply_inline_heading(text, page_no, block_id, block_bboxes):
                continue
            append_text(text, page_no, block_id, block_bboxes)

        flush()
        return chunks

    @staticmethod
    def _drop_running_headers(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Only suppress recurring banners at the same edge of distinct pages."""
        edges: dict[int, tuple[int, int]] = {}
        for i, block in enumerate(blocks):
            page = int(block.get("page_no") or block.get("page") or 0)
            if page > 0:
                edges[page] = (edges.get(page, (i, i))[0], i)
        if len(edges) < 3:
            return blocks

        occurrences: dict[tuple[int, str], list[int]] = {}
        for first, last in edges.values():
            if first == last:
                continue
            for edge, i in enumerate((first, last)):
                block = blocks[i]
                if block.get("type") != "text":
                    continue
                key = _running_head_key(block.get("text") or "")
                if key:
                    occurrences.setdefault((edge, key), []).append(i)
        drop = {
            i
            for indices in occurrences.values()
            if len(indices) >= 3 and len(indices) * 2 >= len(edges)
            for i in indices
        }
        return [block for i, block in enumerate(blocks) if i not in drop]

    # ── fallback paths (no structured blocks) ──

    def _chunks_from_pages(self, pages: list[dict[str, Any]], doc_title: str) -> list[ChunkDraft]:
        chunks: list[ChunkDraft] = []
        for page in pages:
            page_no = page.get("page_no")
            section_title = page.get("section_title") or None
            chunks.extend(
                self._chunks_from_text(
                    page.get("text") or "",
                    doc_title,
                    page_no=page_no,
                    section_title=section_title,
                    extra_metadata={},
                )
            )
            chunks.extend(self._chunks_from_tables(page.get("tables") or [], doc_title, page_no=page_no))
        return chunks

    def _chunks_from_text(
        self,
        text: str,
        doc_title: str,
        page_no: int | None,
        section_title: str | None,
        extra_metadata: dict[str, Any],
    ) -> list[ChunkDraft]:
        normalized = self._normalize_text(text)
        sections = [(section_title, normalized)] if section_title else self._split_sections(normalized)
        chunks: list[ChunkDraft] = []
        for current_title, section_text in sections:
            for piece in self._sliding_window(section_text, self.settings.chunk_size, self.settings.chunk_overlap):
                if len(piece.strip()) < 20:
                    continue
                metadata = {
                    "doc_title": doc_title,
                    "section_title": current_title or "",
                    "page_no": page_no or 0,
                    "content_type": "text",
                    "chunker_version": CHUNKER_VERSION,
                }
                metadata.update(extra_metadata)
                metadata["section_title"] = current_title or metadata.get("section_title", "")
                chunks.append(
                    ChunkDraft(
                        content=piece.strip(),
                        page_no=page_no,
                        section_title=current_title,
                        content_type="text",
                        metadata=metadata,
                    )
                )
        return chunks

    def _chunks_from_tables(self, tables: list[Any], doc_title: str, page_no: int | None) -> list[ChunkDraft]:
        chunks: list[ChunkDraft] = []
        for index, table in enumerate(tables):
            rendered = self._render_table(table)
            if not rendered.strip():
                continue
            section_title = f"table_{index + 1}"
            chunks.append(
                ChunkDraft(
                    content=f"[TABLE]\n{rendered}",
                    page_no=page_no,
                    section_title=section_title,
                    content_type="table",
                    metadata={
                        "doc_title": doc_title,
                        "section_title": section_title,
                        "page_no": page_no or 0,
                        "content_type": "table",
                        "chunker_version": CHUNKER_VERSION,
                    },
                )
            )
        return chunks

    @staticmethod
    def _render_row(row: list[Any]) -> str:
        # Only physical rows may contain TSV delimiters. Keep the original
        # line breaks in the source matrix and its positional evidence.
        def cell_text(value: Any) -> str:
            text = re.sub(r"(?<=[\u3400-\u9fff])[ \t]*[\r\n]+[ \t]*(?=[\u3400-\u9fff])", "", str(value))
            return re.sub(r"[\r\n\t]+", " ", text)

        return "\t".join(cell_text(cell) for cell in row)

    @staticmethod
    def _render_table(table: Any) -> str:
        """Cell matrix -> tab-separated lines for the LLM.

        The delimiter must not appear inside a cell: half-width commas do
        (实测 54 张表里 40 个单元格，如"5~100 μg/min ,IV"、"1, 10 肾功能
        受损")，用 ", " 分隔会让这些行多出一列，抽取时整列语义右移；
        制表符在单元格文本里不存在，列位置因此是唯一可信的对齐依据。
        """
        if isinstance(table, list) and table and isinstance(table[0], list):
            return "\n".join(ChunkService._render_row(row) for row in table)
        if isinstance(table, list) and table and isinstance(table[0], dict):
            keys = list(table[0].keys())
            lines = ["\t".join(keys)]
            lines.extend("\t".join(str(row.get(k, "")) for k in keys) for row in table)
            return "\n".join(lines)
        return str(table) if table else ""

    @staticmethod
    def _normalize_text(text: str) -> str:
        return normalize_noise(text)

    @staticmethod
    def _split_sections(text: str) -> list[tuple[str | None, str]]:
        if not text:
            return []
        lines = text.splitlines()
        sections: list[tuple[str | None, list[str]]] = []
        current_title: str | None = None
        current_lines: list[str] = []

        for line in lines:
            stripped = line.strip()
            if is_heading_line(stripped):
                if current_lines:
                    sections.append((current_title, current_lines))
                current_title = stripped.lstrip("#").strip()
                current_lines = [stripped]
            else:
                current_lines.append(line)
        if current_lines:
            sections.append((current_title, current_lines))

        return [(title, "\n".join(content).strip()) for title, content in sections if "\n".join(content).strip()]

    @staticmethod
    def _sliding_window(text: str, size: int, overlap: int) -> list[str]:
        if len(text) <= size:
            return [text]
        chunks = []
        start = 0
        measurements = list(re.finditer(
            r"\d+(?:\.\d+)?(?:[~～–−-]\d+(?:\.\d+)?)?\s*(?:mmHg|mmol/L|μg|µg|ug|mg|kg|ml|mL|cm|mm|%|g)?",
            text,
        ))
        while start < len(text):
            end = min(start + size, len(text))
            if end < len(text):
                segment = text[start : start + size]
                # Prefer the LAST strong boundary (sentence/paragraph end)
                # inside the second half of the window; fall back to a weak
                # boundary (comma/line break) in the last 40%. Only when
                # neither exists does the window hard-cut (rare, overlap
                # covers it). Boundaries that would split a number are
                # skipped so "1.24" / "2030" stay intact.
                strong = [m.start() for m in _STRONG_BOUNDARY_RE.finditer(segment)]
                weak = [m.start() for m in _WEAK_BOUNDARY_RE.finditer(segment)]
                boundary = max(
                    [
                        p
                        for p in strong
                        if p >= size * 0.5 and not _splits_number(segment, p)
                    ]
                    or [
                        p
                        for p in weak
                        if p >= size * 0.6 and not _splits_number(segment, p)
                    ]
                    or [-1]
                )
                if boundary >= 0:
                    end = start + boundary + 1
            for measurement in measurements:
                if measurement.start() < end < measurement.end():
                    end = measurement.end()
                    break
            chunks.append(text[start:end])
            if end >= len(text):
                break
            next_start = max(end - overlap, start + 1)
            for measurement in measurements:
                if measurement.start() < next_start < measurement.end():
                    next_start = max(measurement.start(), start + 1)
                    break
            start = next_start
        return chunks

    # Fragments shorter than this are merged back into a neighbour unless
    # they are complete (sentence-final punctuation) or a real heading.
    _MIN_FRAGMENT_LEN = 40
    _FRAGMENT_END_EXEMPT = ("。", "！", "？", "；", ";", "%", "）", ")")

    @staticmethod
    def _should_drop_orphan_heading(draft: ChunkDraft, nxt: ChunkDraft | None) -> bool:
        """Drop only dead-end sibling headings superseded by an unrelated section.

        Parent headings introducing a child subsection (present in the next
        chunk's section_path) and trailing headings at the end of a document
        are preserved so section hierarchy and provenance are never lost.
        """
        if nxt is None:
            return False
        section = draft.section_title or ""
        if not section:
            return False
        nxt_path = nxt.metadata.get("section_path") or []
        if section in nxt_path:
            return False
        return True

    def _resolve_heading_only_chunks(self, chunks: list[ChunkDraft]) -> list[ChunkDraft]:
        """Attach heading-only drafts to their same-section successor or drop dead-end orphans."""
        if len(chunks) <= 1:
            return chunks
        resolved: list[ChunkDraft] = []
        for idx, draft in enumerate(chunks):
            if draft.metadata.get("heading_only"):
                nxt = chunks[idx + 1] if idx + 1 < len(chunks) else None
                if nxt is not None and self._try_attach_heading(draft, nxt):
                    continue
                if self._should_drop_orphan_heading(draft, nxt):
                    continue
            resolved.append(draft)
        return resolved or chunks

    def _try_attach_heading(self, draft: ChunkDraft, nxt: ChunkDraft) -> bool:
        if draft.section_title != nxt.section_title:
            return False
        same_caption = (nxt.content_type == "table" and nxt.metadata.get("block_id")
                        and draft.page_no == nxt.page_no
                        and heading_key(nxt.metadata.get("table_caption") or "") == heading_key(draft.content))
        if same_caption:
            # The table marker must stay at the start. Keep both
            # sources when the layout model repeated the caption.
            nxt.metadata.setdefault("block_ids", [nxt.metadata["block_id"]])
        elif nxt.content_type == "table" and nxt.content.startswith("[TABLE]\n"):
            # Keep [TABLE] at position 0 and promote the section
            # heading onto the table header line for captionless tables.
            if nxt.metadata.get("block_id"):
                nxt.metadata.setdefault("block_ids", [nxt.metadata["block_id"]])
            heading_text = draft.content.strip()
            nxt.content = f"[TABLE] {heading_text}\n" + nxt.content[len("[TABLE]\n"):]
            if not nxt.metadata.get("table_caption") or nxt.metadata.get("table_caption") == "表格":
                nxt.metadata["table_caption"] = heading_text
        elif nxt.content_type == "table" and nxt.content.startswith("[TABLE] "):
            # Keep [TABLE] at position 0 when attaching a distinct
            # section heading ahead of a captioned table.
            if nxt.metadata.get("block_id"):
                nxt.metadata.setdefault("block_ids", [nxt.metadata["block_id"]])
            first_line, sep, rest = nxt.content.partition("\n")
            if not heading_key(first_line).endswith(heading_key(draft.content)):
                nxt.content = f"{first_line}\n{draft.content.rstrip()}{sep}{rest}"
        elif not heading_key(nxt.content).startswith(heading_key(draft.content)):
            nxt.content = draft.content.rstrip() + "\n" + nxt.content.lstrip()
        self._merge_provenance(nxt, draft)
        return True

    def _merge_small_fragments(self, chunks: list[ChunkDraft]) -> list[ChunkDraft]:
        """Merge undersized incomplete text fragments into their neighbours.

        Text-layer wrapping/interleaving leaves tiny fragments ("0万人。年20")
        that are useless as standalone chunks; docling's HybridChunker does
        the same via its merge_peers pass. Fragments are only merged when
        they are short, incomplete (no sentence-final punctuation), not real
        headings, and on the same page; tables and complete units are left
        untouched.
        """
        if len(chunks) <= 1:
            return chunks
        merged: list[ChunkDraft] = []
        # 回归 2026-11：next_index=len(merged)+1 用合并后列表长度估算原文
        # 邻居，片段被并入错误对象导致文本顺序错乱。改用原列表下标取邻居。
        for idx, draft in enumerate(chunks):
            # Do not leave a chapter title as a 4-character retrieval unit.
            # Attach it to its immediate content/table, including across a
            # page break, while preserving both sources.
            if draft.metadata.get("heading_only"):
                nxt = chunks[idx + 1] if idx + 1 < len(chunks) else None
                if nxt is not None and self._try_attach_heading(draft, nxt):
                    continue
                if self._should_drop_orphan_heading(draft, nxt):
                    continue
                merged.append(draft)
                continue
            if draft.content_type == "table":
                merged.append(draft)
                continue
            content = draft.content.strip()
            if (
                len(content) >= self._MIN_FRAGMENT_LEN
                or content.endswith(self._FRAGMENT_END_EXEMPT)
                or is_heading_line(content)
            ):
                merged.append(draft)
                continue
            # Try the previous chunk first; fall back to the next one.
            target_index = len(merged) - 1
            if (
                target_index >= 0
                and merged[target_index].content_type != "table"
                and merged[target_index].page_no == draft.page_no
                and merged[target_index].section_title == draft.section_title
            ):
                prev = merged[target_index]
                if not is_heading_line(prev.content.strip()):
                    prev.content = (prev.content.rstrip() + "\n" + content).strip()
                    self._merge_provenance(prev, draft)
                    continue
            # The chunk right after the current draft in the original list.
            next_index = idx + 1
            if (
                next_index < len(chunks)
                and chunks[next_index].content_type != "table"
                and chunks[next_index].page_no == draft.page_no
                and chunks[next_index].section_title == draft.section_title
            ):
                nxt = chunks[next_index]
                nxt.content = (content + "\n" + nxt.content.lstrip()).strip()
                self._merge_provenance(nxt, draft)
                continue
            merged.append(draft)
        return merged or chunks

    @staticmethod
    def _merge_provenance(target: ChunkDraft, source: ChunkDraft) -> None:
        pages = [p for chunk in (target, source) for p in (chunk.metadata.get("page_range") or [chunk.page_no]) if p]
        if pages and min(pages) != max(pages):
            target.metadata["page_range"] = [min(pages), max(pages)]
        for key in ("block_ids", "bboxes"):
            entries = list(target.metadata.get(key) or [])
            for entry in source.metadata.get(key) or []:
                if entry not in entries:
                    entries.append(entry)
            if entries:
                target.metadata[key] = entries
