from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/ 根目录（config.py 位于 backend/app/core/config.py）
BACKEND_DIR = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    app_name: str = "专科知识生产"
    api_prefix: str = "/api"
    cors_origins: str = "http://localhost:5185,http://127.0.0.1:5185"

    data_dir: Path = Path("./data")
    upload_dir: Path = Path("./data/uploads")
    parsed_dir: Path = Path("./data/parsed")
    sqlite_path: Path = Path("./data/sqlite/zoe_cdss_knowledge.db")

    # --- Parser ---
    parser_api_url: str | None = None
    parser_api_key: str | None = None
    parser_timeout_seconds: int = 120
    # Local parse hard timeout (docling document_timeout + outer wait_for guard).
    parser_local_timeout_seconds: int = 300
    # docling document_timeout（内层硬停）的可配置基准值。
    parser_docling_timeout_seconds: int = 300

    @property
    def parser_docling_document_timeout(self) -> int:
        """实际传给 DoclingEngine 的 document_timeout（内层硬停）。

        回归：内层曾与外层守卫 parser_local_timeout_seconds 相等（都 300s），
        docling 僵死线程可一直跑到外层超时之后仍持 heavy 闸，外层
        wait_for 先放弃但线程不释放闸，形成持闸窗口。初始化时钳制：
        内层 = min(配置值, 外层 - 30s)，保证内层严格小于外层。
        """
        outer = self.parser_local_timeout_seconds
        inner = min(self.parser_docling_timeout_seconds, outer - 30)
        assert inner < outer, (
            "docling document_timeout 必须严格小于 parser_local_timeout_seconds"
        )
        return inner

    # Bound native OCR/layout work so concurrent uploads cannot exhaust RAM.
    # This gates the heavy Docling engine; light engines use the bound below.
    parser_max_concurrency: int = 1
    # Light engines (PyMuPDF text layer / python-docx / plain text) are cheap;
    # give them their own higher-concurrency gate so they never queue behind a
    # running Docling conversion.
    parser_light_max_concurrency: int = 4
    # Preload the shared Docling converter (layout model) at app startup so the
    # first PDF does not pay the one-off model-load cost.
    parser_warmup_enabled: bool = True
    # Split large PDFs before Docling conversion to bound peak memory.
    # 24 pages per batch halves the per-document convert() call count versus
    # the previous 12 while staying inside the CPU RAM budget.
    parser_pdf_batch_pages: int = 24
    # Upload/preflight guards for native parsers.
    parser_max_upload_bytes: int = 100 * 1024 * 1024
    parser_max_pdf_pages: int = 1000
    # Local engine routing: docx/python-docx, pdf/docling(+OCR), markitdown fallback.
    parser_engine: str = "auto"  # auto | docling | markitdown (reserved for future pinning)
    parser_ocr_enabled: bool = True  # retry scanned PDFs (quality gate miss) with docling OCR
    parser_quality_threshold: float = 0.3  # readability score below this triggers OCR retry / hard failure
    # --- PDF text-layer fast path (PyMuPDF) ---
    # Text-layer PDFs are extracted directly with PyMuPDF (seconds instead of
    # docling layout inference per page); complex/scanned documents detected
    # by the probe fall back to Docling, so the fast path never degrades output.
    parser_pdf_text_first: bool = True
    # A PDF is treated as text-layer when average chars per page is at least
    # this many and the ratio of near-empty pages stays under the bound below.
    parser_text_layer_min_chars_per_page: int = 150
    parser_text_layer_max_low_pages_ratio: float = 0.3
    # Table-page pre-detection: count vector drawing paths per page during the
    # probe. Dense drawings indicate tables, which the PyMuPDF text fast path
    # linearises into garbled rows — route those pages to Docling up front
    # instead of discovering the damage through the quality gate afterwards.
    parser_table_page_detection: bool = True
    parser_table_page_min_drawings: int = 12
    # When more than this share of pages are table-like, skip the fitz fast
    # path entirely and parse the whole document with Docling.
    parser_table_page_max_ratio: float = 0.5
    # LLM 标题结构复核：候选按出现顺序切片并行判定（每条候选独立分类，
    # 编号自带层级上下文），替代一次超长串行生成。实测 150 候选单次 ~29s，
    # 切 3 片并行墙钟约 1/3；失败切片重试 1 次，仍失败则整体回退确定性
    # 标题（半份复核会把未复核的真标题静默降级，宁缺毋滥）。
    parser_structure_review_slice_size: int = 60
    parser_structure_review_max_parallel: int = 3
    # 长指南候选标题上限（原 150 会静默丢弃 151+ 真实章节标题）；600 覆盖 300 页教材。
    parser_structure_review_max_candidates: int = 600
    # 复核结果按内容缓存：候选列表由解析产物决定（同文件重传必同候选），
    # 而引擎解析已有 content-hash 缓存——不缓存复核时，删除重传同一文件
    # 仍要重付 ~29s + ~5K tokens。键含 profile/模型/候选全文。
    parser_structure_review_cache_enabled: bool = True
    # 超长表格按行组拆分为多切片（每片重复表题+表头+表注），避免巨型表撑爆上下文。
    parser_max_table_chunk_chars: int = 2400
    # 电子 PDF 无框表优先用矢量文字层坐标映射填格（零 OCR 误差、更快）；无文字层自动回退 RapidOCR。
    parser_table_vector_text_enabled: bool = True
    # 跨页续表与跨页断句自动拼接。
    parser_cross_page_merge_enabled: bool = True
    # 解析子进程隔离：超时可真正 kill 僵死 C++/ONNX 进程，释放 CPU/RAM 与并发闸。
    # 仅对 .pdf 启用（.txt/.docx 毫秒级直跑无需进程通信开销）。
    parser_subprocess_enabled: bool = True
    parser_worker_max_tasks: int = 20
    # Existing text model only; candidates never silently replace source data.
    parser_table_recovery_enabled: bool = True
    parser_table_recovery_max_tables: int = 3
    parser_table_recovery_timeout_seconds: int = 45
    # 解析缓存 LRU 上限：防止长期运行后 parsed_dir/cache 无界增长撑爆磁盘。
    parser_cache_max_entries: int = 500
    parser_cache_max_bytes: int = 512 * 1024 * 1024

    # --- LLM (OpenAI-compatible) ---
    llm_api_url: str | None = None
    llm_api_key: str | None = None
    # 线上协议：openai（Chat Completions）/ anthropic（Messages）/ responses。
    # 客户端按「Base URL + 协议端点」拼接真实请求地址。
    llm_api_format: str = "openai"
    # Model identifiers are provider configuration, never application logic.
    llm_model: str = ""
    # Optional light model for enhancement passes (heading structure review,
    # field query expansion, graph entity identification). Empty disables the
    # heading/query passes; extraction itself always uses llm_model.
    llm_model_light: str = ""
    # Long extraction calls (40000-char segments, up to 8192 output tokens)
    # routinely exceed 120s on reasoning models; 300s keeps the guard useful
    # without killing legitimate jobs. Transient failures retry in _chat.
    llm_timeout_seconds: int = 300
    # Split timeouts: connect/pool/write are short; read (model generation) is
    # set above the observed P99 (A/B range 90-120s).
    llm_connect_timeout_seconds: int = 10
    llm_pool_timeout_seconds: int = 10
    llm_write_timeout_seconds: int = 30
    llm_read_timeout_seconds: int = 300
    # Total network attempts per call (initial + retries); 4xx except 429 are
    # never retried, 429 honours Retry-After, 5xx/network errors retry.
    # 网关(NewAPI 之类)抖动/重启会返回 502/503/504,持续几十秒;4 表示最多 5 次尝试、
    # 退避 2/4/8/16 秒 ≈ 30 秒窗口,足以跨过短时抖动而不至于让整篇抽取失败。
    llm_network_retries: int = 4
    # 思考型模型（reasoning_content）在抽取长提示时会先烧掉大量输出预算再回答，
    # 导致 JSON 被截断（finish_reason=length）且单次调用耗时上百秒。对下列名字
    # 关键字（逗号分隔、子串匹配、大小写不敏感）注入 thinking={"type":"disabled"}。
    # 只对 openai（Chat Completions）协议发送：OpenAI 官方模型会拒绝未知参数，
    # 因此不要加入 gpt-/o 系列；未列出的模型不发该字段。
    llm_disable_thinking: bool = True
    llm_thinking_disabled_models: str = "seed-2,deepseek,ark-code,glm,zhipu"

    # --- LLM extraction tuning (accuracy / speed) ---
    # 40000-char segments forced the model to emit near-max-length structured
    # JSON (8192 tokens), exceeding provider generation windows and producing
    # truncated/invalid output. 15000 chars keeps per-call output small and
    # fast while the doc is split into more, parallel segments.
    llm_max_input_chars: int = 15000   # max doc chars fed to one LLM call
    # Strict response_format:json_schema is only useful when the provider
    # honours `additionalProperties: false`; ark coding endpoints ignore it
    # (extra fields are emitted) and it is ~6x slower than json_mode, so it
    # defaults OFF. Output is filtered to declared keys + validated either way.
    llm_json_schema: bool = False      # strict output mode (provider-dependent)
    llm_extract_overlap: int = 2000    # overlap between segments when splitting long docs
    llm_extract_cache_size: int = 100  # in-memory extraction cache entries (0 disables)
    # Concurrent LLM extraction calls per document (provider rate limits).
    llm_extract_max_concurrency: int = 8
    # Retrieval-first extraction: Top-K evidence chunks for each template field.
    llm_retrieval_top_k: int = 3
    # Fields per LLM call; 6 balances call count against per-call context size
    # and prevents output token overflow on rich medical documents.
    llm_retrieval_group_fields: int = 6
    llm_retrieval_max_context_chars: int = 10000
    llm_extract_max_tokens: int = 4096
    # Character-level evidence grounding: extracted property values are aligned
    # back into source chunks (LangExtract-style two-tier alignment) and stored
    # as char spans in knowledge_items.content_json.evidence_spans, giving the
    # review UI a verifiable "where did this fact come from" pointer.
    llm_evidence_spans_enabled: bool = True
    llm_evidence_span_threshold: float = 0.75
    # Per-group checkpointing: each field-group LLM result is persisted under
    # a "<cache_key>:grp:<i>" extraction-cache entry so retrying a failed job
    # re-extracts only the groups that never completed.
    llm_group_checkpoint_enabled: bool = True
    # Targeted recall pass: template fields still empty after the first sweep
    # whose best evidence score is below this get one wider retrieval and one
    # more LLM call before giving up (bounded cost, recovers missed fields).
    llm_second_pass_enabled: bool = True
    llm_second_pass_min_score: float = 3.0
    llm_second_pass_top_k: int = 6
    # Graph entity identification slices the document into small segments
    # (one LLM call per segment, names merged afterwards). Slicing covers the
    # whole document instead of only the top-K retrieved chunks, which raises
    # recall for long multi-section guidelines and keeps each call small.
    llm_graph_identify_segment_chars: int = 8000
    # 识别阶段重复遍数（默认 1 = 不重复）。实测同一份文档两次独立抽取，
    # 实体召回差异很大（心指数/SaO2/PaO2 时有时无），而识别的成本只占整条
    # 链路的十几分之一 —— 跑 2 遍取并集是性价比最高的稳定化手段。
    graph_identify_passes: int = 1
    # 孤立疾病定向补抽上限（每个疾病一次 LLM 调用）。
    # 批量抽取按"4 实体/批"打包，疾病常和它的关系不在同一批里，于是抽完一条边
    # 都没有。这类疾病在落库阶段会被判定为"根未挂接"直接拒绝 —— 但拒绝之前先
    # 补抽一次：单独为它检索证据、单独要一次"该疾病与哪些实体有关"。
    # 补不到关系的才拒（数据不将就），补到的就是白捡的。0 = 关闭。
    graph_orphan_rescue_max: int = 15
    # Entity-dense slices can list hundreds of names; 2048 tokens truncates.
    llm_graph_identify_max_tokens: int = 6144
    # When a graph template declares more classes than this, identification
    # switches to two-pass per segment: a small class-presence call first, then
    # structured identification scoped to the present classes only (keeps the
    # output budget small for many-class merged templates).
    graph_identify_scope_threshold: int = 8
    # Entity-level knowledge extraction: a field is sent to the LLM only when
    # the retrieved evidence chunks actually mention the entity. Fields with
    # no entity-scoped evidence would return empty strings anyway; pruning
    # them cuts per-entity LLM calls (and prompt size) dramatically on
    # entity-heavy documents (e.g. 疾病知识: 23 fields -> only the relevant few).
    llm_entity_evidence_filter: bool = True
    # Minimum evidence coverage (kept fields / total template fields) required to
    # proceed with LLM extraction for an entity. Entities with coverage below this
    # are skipped upfront without initiating any LLM calls.
    llm_min_evidence_coverage: float = 0.6
    # Minimum quality score required for extracted knowledge items to land in the
    # pending review queue. Items scoring below this are skipped to prevent low-quality
    # noise from entering the review queue.
    llm_min_quality_score: float = 0.6
    # Entity identification mode: "auto" (adaptively select strategy based on document structure),
    # "core_only" (focus strictly on main primary entities covered in detail), or "all" (recall-first, list all entities).
    llm_entity_identify_mode: str = "auto"
    # 图谱实体识别策略："dictionary"（默认，字典先行）先用字典匹配器扫全文得到
    # 自带标准编码的词条清单，再让 LLM 逐条判断是否为本文档的知识点；只有模板里
    # 没有绑定字典的类仍走 LLM 自由识别。"llm" 保留旧的全量 LLM 识别。
    graph_identify_strategy: str = "dictionary"
    graph_claim_review_model: str = ""
    # 字典先行：每次相关性判断送入 LLM 的词条数。
    graph_identify_judge_batch: int = 40
    # NOTE: the deprecated llm_graph_max_entities knob was removed — the
    # graph pipeline is bounded by graph_section_candidate_limit /
    # graph_candidate_budget below (same default cap of 40 per section).
    # Number of graph entities to extract in one batched LLM call.
    llm_graph_batch_size: int = 4

    # --- Graph quality gates (graph-only; knowledge gates stay on llm_*) ---
    # 节点质量分只表示“抽得可不可信”（身份/内容/证据），不决定入图状态。
    # 低于 graph_min_node_quality 打 low_quality 标；低于
    # graph_reject_node_quality 打 weak_quality 标——两个标记只影响审核排序
    # 与前端提示。active/pending 由结构挂靠规则单独结算。
    graph_min_node_quality: float = 0.55
    graph_reject_node_quality: float = 0.3
    # Minimum relation quality score to be persisted; below it the relation
    # is recorded as 'rejected' instead of 'active'.
    graph_min_relation_quality: float = 0.5
    # Minimum evidence coverage (expected class props with evidence mentions)
    # required before an identified candidate enters extraction.
    graph_min_evidence_coverage: float = 0.2
    # Global candidate budget after dedup+scoring; 0 = unlimited (section
    # limit, token budget and concurrency still act as cost fuses).
    graph_candidate_budget: int = 0
    # Per-section candidate cap during identification (cost fuse, replaces
    # the old global head-truncation on llm_graph_max_entities).
    graph_section_candidate_limit: int = 40
    # Physical purge: after each graph persist pass, delete the doc's
    # `rejected` rows only. `pending` 是“未挂接”态，数据必须保留——补一条
    # 关系就会自动入图；业务同步只推 `active`。
    graph_purge_low_score: bool = True
    # 启动清理：删除"引用的文档全都已不存在"的历史任务记录。删文档时会
    # 就地清理，这里只兜历史残留；客户环境若想保留历史，置 false 只打日志。
    graph_purge_orphan_jobs: bool = True
    # 类闭包排除名单（逗号分隔）：自动补类时跳过这些"元数据/规则"类，它们不是
    # 临床实体，抽出来只会把图谱灌满证据片段/术语别名节点。
    graph_closure_exclude_classes: str = (
        "Evidence,Guideline,SourceSection,MedicalTermAlias,"
        "ThresholdRule,ClinicalRule,ClinicalPathway"
    )
    # 是否按所选模板的关系定义自动补全节点类（图类型闭包）。关闭后单类模板
    # 只能产出孤立节点：关系模板的跨类端点在 node_classes 里不存在。
    graph_closure_enabled: bool = True
    # 多文档归并产生属性差异（如诊断依据）时，是否自动调用 LLM 按医学合理性、
    # 完整性与指南时效性仲裁择优/融合并自动确认；实质医学矛盾仍保留人工审核。
    graph_auto_resolve_conflicts: bool = True
    # Relation candidate pipeline (phase 2): locally generate candidate pairs
    # (co-occurrence + type closure + trigger words) and LLM-verify them.
    graph_relation_candidates_enabled: bool = True
    # Max non-basis relation candidates verified per document (cost fuse); 0 = unlimited.
    graph_relation_candidate_max: int = 200
    # 依据边（DISEASE_HAS_LAB_BASIS / DISEASE_HAS_EXAM_BASIS）候选的独立配额：
    # 每种依据关系最多送验这么多条，不与其它关系类型抢上面的总配额；0 = 不限。
    # 两个键互相独立：总配额为 0 时只表示非依据关系不限。
    graph_basis_candidate_quota: int = 40
    # Candidates per verification LLM call.
    graph_relation_verify_batch: int = 12
    # Number of documents allowed to run LLM extraction concurrently.
    # 2 with the adaptive concurrency gate + 429 backoff keeps provider
    # rate-limit safety while doubling single-user throughput.
    llm_extract_max_concurrent_jobs: int = 2

    # --- Chunk ---
    default_top_k: int = 5
    chunk_size: int = 900
    chunk_overlap: int = 120

    # --- Oracle (dev only) ---
    oracle_url: str | None = None
    oracle_user: str | None = None
    oracle_password: str | None = None

    # --- Neo4j（删除实体时"取消同步"删图谱 + 对账脚本用）---
    neo4j_uri: str = ""
    neo4j_user: str = "neo4j"
    neo4j_password: str = ""
    # 图谱正式同步成功后，可选自动触发 CDSS 术语中心快照刷新
    # （例如 http://<cdss-host>/knowledge-dict/term-center/refresh-snapshot）
    cdss_term_center_refresh_url: str = ""
    cdss_dict_api_url: str = ""
    cdss_dict_api_token: str = ""
    # 发布后 CDSS 消费验证端点（接收固定测试病例 JSON，校验返回命中目标病种/依据）
    cdss_verify_url: str = ""

    # --- File serving ---
    # 对外可访问的文件服务基础地址（如 http://192.168.8.94:5185），
    # 配置后规则溯源 sourceUrl 存为 {file_base_url}/files/<文件名> 全路径。
    file_base_url: str = ""

    # --- Crawler ---
    crawler_timeout_seconds: int = 30
    crawler_user_agent: str = "Mozilla/5.0 (compatible; ZoeKnowledgeBot/1.0)"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    def ensure_dirs(self) -> None:
        for path in [self.data_dir, self.upload_dir, self.parsed_dir, self.sqlite_path.parent]:
            path.mkdir(parents=True, exist_ok=True)

@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    # 将相对路径统一基于 backend 目录解析为绝对路径，
    # 避免启动目录（CWD）不同导致数据目录漂移、文档读取不到。
    for attr in ("data_dir", "upload_dir", "parsed_dir"):
        path = getattr(settings, attr)
        if not path.is_absolute():
            setattr(settings, attr, BACKEND_DIR / path)
    if not settings.sqlite_path.is_absolute():
        settings.sqlite_path = BACKEND_DIR / settings.sqlite_path
    settings.ensure_dirs()
    return settings
