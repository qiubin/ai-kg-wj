# 抽取链路逻辑说明（解析 → 切片 → 抽取 → 门禁 → 落库）

> 面向排障与二次开发。所有结论都对应代码位置，阈值取自 `app/core/config.py` 的默认值；
> 页面「系统配置 → 模型配置」保存的值（`sys_configs` 表）优先于 env。

## 1. 全景

```mermaid
flowchart TD
    U[上传文档] --> P[ParseRouter 路由 + 解析]
    P --> Q[assess_quality 质量评估]
    Q -->|表格页 / 双栏丢页| D[Docling 重解析这些页 replace=True]
    D --> C[ChunkService 清洗 + 切片]
    Q --> C
    C --> DB[(chunks + parsed.json)]
    DB --> T[TaskService 提交抽取任务]
    T -->|knowledge 模板| K[知识链路]
    T -->|graph 模板| G[图谱链路]
    K --> KI[(knowledge_items + knowledge_sections)]
    G --> NQ{节点质量分 打标/排序}
    G --> AT{入图资格：挂到根类？}
    AT -->|是| A[active 已入图]
    AT -->|否| PD[pending 未挂接·数据保留]
    NQ -->|模板外/空壳/孤立别名| RJ[rejected]
    A --> LIB[知识资产库 GET /knowledge/generated]
    PD --> LIB
    RJ -->|graph_purge_low_score=true 物理删除| X[丢弃]
    KI --> LIB
```

## 2. 逐段逻辑

### 2.1 解析（`app/parsing/`）

| 环节 | 代码 | 说明 |
|---|---|---|
| 路由 | `ParseRouter._route` / `_probe_text_layer` | 探测每页字符数、空页比例、表格页（矢量图元数）决定引擎 |
| 快路径 | `FitzEngine` | 文本层 PDF 用 PyMuPDF 直读，无模型依赖 |
| 标题判定 | `FitzEngine._page_blocks` | 字号 ≥ 页面中位数 × 1.2，或首行命中编号正则；两路都有守卫（句末标点／纯数字单位／无中文须首字母大写／数字段限 2 位） |
| 页回补 | `ParseRouter._retry_pages_with_docling` | 双栏丢页 + 表格页抽子集交 Docling；`replace=True` 表示**替换**而非追加 |
| 质量 | `assess_quality` | coverage/乱码率/空页率/表格数/score；低分且开 OCR → 全量 OCR 重试 |
| 缓存 | `ParseCache` + `_cache_profile` | 键 = 内容哈希 + `parse-router-v6`（含 docling/pymupdf 版本、text_first、表格探测参数） |

### 2.2 切片（`ChunkService.build_chunks`）

1. **Pass 1 清洗**：`normalize_noise` 去字距噪声、`_split_fused_block` 拆融合标题、`_is_decorative_block` 丢期刊页眉/纯页码、`is_noise` 丢符号碎片。表格块保留。
2. **Pass 2 跑马页眉**：`_drop_running_headers` 按「忽略数字 + 空白」的指纹统计，出现在 > 40% 页面的短行整行删除。
3. **章节重锚**：`heading` 块即章节；`apply_inline_heading` 拆块内嵌编号标题；`参考文献` 出现在文档 40% 之后则整段丢弃。
4. **切分**：`_sliding_window(chunk_size=900, overlap=120)`，边界优先级 句末 → 逗号/换行 → 硬切；`_merge_small_fragments` 回收碎片。
5. **版本**：每块写 `chunker_version`；`document_service._is_stale_chunks` 据此判断是否需要重切。

### 2.3 任务编排（`TaskService`）

- `submit_extraction`：预检（模板二选一、**LLM 已配置**）→ 幂等（同文档 + 同模板有 running 则复用）→ 落 `knowledge_extraction_jobs` → `asyncio.create_task(_run)`。
- `_run`：解析（`needs_parse` 才跑）→ 抽取（进程级 `_extract_gate`，`llm_extract_max_concurrent_jobs=2`）→ 多文档时 `merge_documents` → 置 `success`。
- 状态机：`running → parsing → extracting → success | failed`；失败按 `classify_error` 归为 `parse_error / llm_error / validation_error`；20s 心跳刷新 `updated_at`。
- ⚠️ **`success` 只表示"未抛异常"**，不代表落库条数；消息固定为「完成」。

### 2.4 抽取入口（`KnowledgeCenterService.extract_document`）

- `llm.api_url()` 兜底校验 → 取正文 → 取模板 → `knowledge_type` 按模板名推断（疾病→"1"、药品→"6"…）→ `content_hash`。
- **抽取缓存键**：`kind:doc:模板:主模型:内容哈希:策略参数`（minq/cov/relq/seg/batch 等都进键）→ 改阈值会重新抽。
- 知识链路与图谱链路**并行**执行。

### 2.5 知识链路（`_llm_extract_knowledge`）

1. 按 `spec.item_key` 做**实体识别**（`_identify_knowledge_entities`）；
2. 每个实体做**证据检索**并计算**前置覆盖率**（字段名在证据里的命中率），低于 `llm_min_evidence_coverage(0.6)` → **跳过、0 次调用**；
3. 按 `llm_retrieval_group_fields(4)` 分组调 LLM；组级 checkpoint 支持失败重抽；
4. 空字段走二次召回（`llm_second_pass_*`）再抽一轮；
5. **质量分** `_knowledge_quality` = 属性填充率与栏目填充率的平均，低于 `llm_min_quality_score(0.6)` **不入库**；
6. 证据对齐（`evidence_spans`）后写 `knowledge_items` + `knowledge_sections`。

### 2.6 图谱链路（`_llm_extract_graph`）

| 步 | 函数 | 说明 |
|---|---|---|
| 1 | `_identify_entities_from_dictionary`（`graph_extract.py`） | **字典先行（默认，`graph_identify_strategy=dictionary`）**：`DictMatcher.scan_chunks` 用字典匹配器扫全部切片（零 LLM，毫秒级），得到自带标准编码的词条；LLM 分批（`graph_identify_judge_batch=40`）只判断每个词条是否为本文档的知识点、并从该字典类别绑定的节点类里选类型，不再自己起名。治疗方案按章节标题生成（见下方"治疗方案按章节构建"）。模板里没有字典的其余类（剂量方案、评估表单…）仍走 `_identify_graph_entities`（LLM 按 8000 字分段列名词，每段上限 `graph_section_candidate_limit`）。字典未导入时整体回退到 LLM 自由识别；置 `graph_identify_strategy=llm` 可切回旧的全量 LLM 识别 |
| 2 | `_existing_graph_entities` | 已 `active` 的 `(label, name)` 跳过（续跑支持） |
| 3 | `_score_graph_candidates` | 去重 + 提及度排序 |
| 4 | 证据覆盖门禁 | 按"该类期望属性名在证据中的命中率"，低于 `graph_min_evidence_coverage(0.2)` 丢弃 |
| 5 | `_extract_graph_entities_batch` | 每批 `llm_graph_batch_size(4)` 个实体、一次调用；按批内类型剪裁关系模板；产出 节点/属性/关系 |
| 6 | `_merge_graph` | 合并各批结果 |
| 7 | `_generate_relation_candidates` + `_verify_relation_candidates` | 本地按「共现 + 类型闭包 + 触发词」生成候选（≤ `graph_relation_candidate_max(80)`）→ LLM 逐批确认（`verify_batch=12`） |
| 8 | `_graph_node_quality` | 见 §3.3 |
| 9 | `_persist_graph` | 幂等 upsert + 同码归并 + 状态分级 + `graph_purge_low_score` 只物理删 rejected |

**当前实现是"扁平一层"**：识别 → 每实体一批（属性 + **直接**相关节点关系，即 1 跳）→ 已抽出节点之间连关系。**没有深度/层级/递归概念**（代码中不存在 `depth/frontier/hop`）。

> **字典先行的由来（2026-11 实测）**：旧流程让 LLM 通读全文自己列名词，每段只留前 40 个——4 份真实文档丢了约 1000 个候选（是保留数的 2 倍），而 AI 列出的名词 90% 不在字典里，所以 60% 的节点挂不上码。改为字典先扫后，字典里有的词全部进候选且天然带码；候选清单只取决于字典和文档，不再随模型抖动。
>
> 扫描的噪声规则（`dict_matcher.py`）：数字别名和不足 3 个字符的英文别名不参与扫描（字典里有数千个 `mi`/`pa`/`mg`/`12` 这类别名）；较长的英文别名要求整词；被更长词条包含的命中不计（"肾实质性高血压"里的"高血压"）；同一写法命中多个字典时疾病字典优先（症状字典里混入了约一万个疾病名）；同一写法连到多个编码时合并成一个候选且不自动挂码（交给字典候选处理）。
>
> 本地所见字典（`exam_basis`）的词条自本次起进入自动机，检查依据既能被扫到也能被精确锚定。抽取缓存键新增字典内容指纹：导入字典或补充同义词后重抽会重新识别，不再命中旧结果。
>
> **治疗方案按章节构建（2026-11 实测后新增，`graph_plans.py`）**：指南里的治疗方案就是"治疗类章节标题"（三、溶栓治疗 / 4.4 抗血小板、抗凝治疗 / 二、康复治疗）。以前这个类没有字典，交给 LLM 自由列名，实测 LLM 把 PCI、搭桥这类手术操作当成了方案，而真正的方案名（再灌注治疗、抗栓治疗）因为在治疗字典里被归成了治疗项目——方案节点只有 4 个，"方案→药品 / 手术"的关系几乎为零，知识被压平成"疾病→药品"。字典先行策略下现在这样处理：
> - 模板声明了 `TREATMENT_PALN` 时，方案节点 = 治疗类章节标题（确定性生成），不再交给 LLM 列名；LLM 在批量抽取时自己造的方案节点会被丢弃；
> - 既是治疗字典词、又是章节标题的词（如再灌注治疗）归治疗方案，不再作为治疗项目入图（方案类没有绑定字典，所以这类节点不带码）；
> - "方案→药品 / 手术 / 治疗 / 检查 / 检验"关系 = 该章节覆盖的切片里扫到的字典词，确定性生成、不经 LLM 验证。成员第一次出现所在**分句**是否定语气时不连（"对阿司匹林不能耐受者，可改用氯吡格雷"只排除阿司匹林）；标题含"禁忌 / 慎用 / 不良反应"的小节不进成员范围（"适应证和禁忌证"这类混合小节除外）；
> - "疾病→方案" = 该章节里出现切片数最多的疾病（并列时取全文出现更多的），疾病只从已入图的节点里选；章节里没有已入图的疾病时退到全文最主要的疾病。
>
> 章节归属按标题编号推导。层级按整篇文档的编号体系定：中式编号的文档是"一、(1) ＞（一）(2) ＞ 1.(3)"（有"第X章 / 第X节"时中文数字整体下移），小数编号的文档是"4 (1) ＞ 4.4 (2) ＞ 4.4.1 (3)"，零星出现的另一种编号不会被当成一级标题。小数编号的文档里，下级标题要以方案的编号为前缀才算在它之下——"5.2.4.x"不归"5.2.3 高血压的器械治疗"，哪怕它是前面最近的方案（实测这一条让器械治疗多挂了 71 个药）。编号与标题粘连的也算（"5高血压的治疗"），"第一部分：溶栓治疗"按无编号处理。"治疗"出现在这些标题里不算方案：指南 / 共识 / 指征 / 禁忌 / 评估 / 选择 / 原则 / 定义 等；以"患者 / 人群 / 时机"结尾的也不是方案。一级编号从头再来（"四、"之后又出现"一、"）视为新章节，之前打开的方案全部关闭。
>
> 病种聚焦模式下这些关系同样保留：引句定位先做 NFKC 归一（这些引句取自归一化后的原文），且"方案→成员"关系不再要求与前一条边的引句同在一个切片。孤立疾病补抽之后会再按章节规则清一遍，防止 LLM 补抽时又带回自己造的方案节点。

### 2.7 落库与资产库

- `GET /knowledge/generated` 返回：`knowledge_items`（全部状态）+ `knowledge_sections` + `kg_nodes/kg_relationships`（**仅 active**）+ `kg_pending_nodes/kg_pending_relationships`。
- 前端：**结构化页**读 `knowledge_items`；**图谱页**读 active + pending。被物理清除的 `rejected` 行在前端不可见。

### 2.8 审核 → 同步（本项目的产出闭环）

```
抽取 → kg_nodes / kg_relationships（active / pending / rejected）
   ↓  入图资格自动结算：根类由模板关系推导，根有出边、叶子经 active 关系挂根 → active
   ↓  资产库页面（图谱页 / 结构化页）展示 active + pending（未挂接）
   ↓  人工补挂：未挂接节点加一条关系 → 自动重算状态入图
   ↓  勾选已入图(active) → 同步
ZYCDSS.NEO4J_NODE / NEO4J_RELATIONSHIP / K_KNOWLEDGE（业务库）
```

| 动作 | 接口 | 行为 |
|---|---|---|
| 未挂接保留 | — | 结构规则判定为 pending，数据保留，前端显示“未挂接” |
| 补挂入图 | `POST /knowledge/kg/relationships`（status=active） | 人工加关系后按挂靠规则重算该文件节点状态 |
| 知识条目审核 | `POST /knowledge/items/approve`、`POST /knowledge/items/reject` | 知识条目仍是 pending → active / 删除 |
| 同步 | `POST /knowledge/sync-business/graph`、`.../knowledge` | **只取 `status='active'`**，支持 `dry_run` 预检 |

> ⚠️ **`pending` 是未挂接态**（已无人工“通过/驳回”图谱审核）。`graph_purge_low_score` 只清除 `rejected`；
> 曾因连 `pending` 一起删，导致待补数据连同补挂入口一起消失。

### 2.9 图谱类型闭包（单类模板 → 多类抽取）

模板族是"一类一模板"，而抽取接口只接受**一个** `graph_template_id`。单类模板（如
`疾病 图谱模型` 只声明 `Disease`）的 32 条关系里有 31 条指向 `Symptom/Sign/ExamItem/…`：

- 端点类不在 `node_classes` → 模型拿不到它们的属性定义；
- `_generate_relation_candidates` 要求"两端节点都存在" → 这 31 条关系**恒产出 0 个候选**；
- 没有关系分，Disease 质量分上限 = `0.30`（旧口径下 < `graph_min_node_quality` → 永远不可能 active；
  现口径下这种节点停在"未挂接"，补一条关系即可入图）。

`_expand_graph_template_closure`（`graph_closure_enabled`）在抽取前按关系定义补类：
`疾病 图谱模型` → **1 类扩张到 25 类**（排除 7 个元数据类），用户侧仍然只选「疾病」。
识别阶段的"多类两段式"（`graph_identify_scope_threshold=8`）会自动先探测本段出现哪些类，
再按出现的类做结构化识别，避免 25 个类一次列举把输出预算打爆。

---

## 3. 关键机制细节

### 3.1 `replace=True` 解决什么

`ParseRouter._retry_pages_with_docling(..., replace=True)` 决定 Docling 重解析结果是**替换**还是**追加**原引擎那些页的块：

```python
base_blocks = (
    [b for b in base.blocks if b.page_no not in replaced]   # replace=True：先剔掉原引擎这些页
    if replace else base.blocks                             # 否则全保留（追加语义）
)
merged = [*base_blocks, *retry_result.blocks]
```

- **双栏丢页**：fitz 没输出 → 追加即可；
- **表格页**：fitz 有输出但是乱的（表格被拉成字符行）→ 必须替换。

> 历史 bug：过滤原本在**合并之后**做，而 Docling 块页码已重映射回原页 → 替换块与原块一起被删，那 10 页全空。
> 修复后同一文档：空页 10 → 0、table 块 0 → 13、`coverage_ratio` 1.051 → 1.0。

### 3.2 抽取如何从切片取数（retrieval-first）

```python
_retrieval_chunks(doc_id)                       # 读 chunks 表
EvidenceRetriever(chunks).retrieve(FieldQuery(实体, 字段label, ...), top_k)
    → BM25（section_title + content）
    → 加权：label 命中 section_title +12、命中 content +6
    → 取 top_k 拼证据（≤ llm_retrieval_max_context_chars=10000）
```

| 链路 | 取数单元 | 参数 |
|---|---|---|
| 知识抽取 | chunks 检索，按实体×字段分组共用证据 | `top_k=3`、`group_fields=4` |
| 知识前置门禁 | 同上，算字段命中率 | `llm_min_evidence_coverage=0.6` |
| 图谱实体识别 | 有字典的类：**全部切片**（字典匹配器扫描）；无字典的类：整篇正文分段 | `graph_identify_judge_batch=40`；无字典类 `llm_graph_identify_segment_chars=8000` |
| 图谱属性/关系 | chunks 检索 | 批量 `top_k=6`／单实体 `top_k=10` |
| 图谱关系候选 | **chunk 共现** | 总配额 `graph_relation_candidate_max=200`；依据边另计，每种 `graph_basis_candidate_quota=40` |

没有 chunks 时退化为"正文再切段当伪 chunks"，仍走检索。注意**章节标题参与检索并 +12 加权**，所以标题脏会直接污染取数。

### 3.3 节点质量分与入图状态

**两套东西，互不决定。**

```python
# ① 质量分 = 抽取可信度（身份 25 / 内容 15 / 证据 25，按可用维度归一）
identity = 0.25 if 有标准码 else 0.15
content  = 必填属性填充率          # 该类没有必填属性 → N/A，不参与归一
evidence = 0.25 if 有原文引句 else 0.0
score    = (identity + content*0.15 + evidence) / (0.65 或 0.50)

# ② 入图状态 = 结构挂靠（与分数无关）
根类   = 模板关系里"只当起点、从不被指向"的类（疾病→Disease，检查方案→EXAM_PLAN…）
active = 根类有 ≥1 条 active 出边，或经 active 关系挂到根上（允许跨叶子中转）
pending = 其余（前端叫"未挂接"，数据保留，补一条关系即入图）
rejected = 模板外的类 / 空壳（无码无证据无属性无关系）/ 孤立别名
```

- 质量分只用于**打标与排序**（`low_quality`、`weak_quality`），**不决定入图**；
- 根类由模板关系推导（`_graph_root_classes`），不再维护硬编码名单；
- 同码归并：两个节点命中**同一个字典码**就合并（AMI 与 急性心肌梗死 都是 `I21.900`）；
  码不同不合并（心肌梗死 `I21.900x011` ≠ 急性心肌梗死 `I21.900`），上下位天然隔离；
- 关系状态只看结构合法性（类型在模板内 + 方向正确 + 端点存在）；
  关系分 = 结构 0.6 + 原文引句 0.4，没有引句的停在 0.6 并打 `no_relation_evidence`。

配置键含义已调整（见 §4）：`graph_min_node_quality` / `graph_reject_node_quality`
退化为**标记线**；`graph_min_relation_quality` 不再参与入图判定；`graph_purge_low_score` 只删
`rejected`，`pending` 永久保留。

### 3.4 模板类型闭包

`_validate_graph_template_closure` 会拒绝"关系引用了未声明节点类"的模板，但它**只在 `save_template` / `update_template` 时执行**。而模板是脚本直接写库的（`scripts/sync_v3_graph_templates.py`、`merge_v3_graph_templates.py`），**绕过校验**。

现状：`app/templating/v3_graph_schema.py::build_v3_graph_templates()` 生成的 46 个模板**每个只声明 1 个类**，关系却指向其它类 → 全部非闭包。
`merge_v3_graph_templates.py` 就是为此写的（合并出闭包多类模板 `tpl_v3_merged_clinical`），但该模板**当前不在库中**。

## 4. 门禁 / 开关速查

| 键 | 默认 | 作用点 | 触发后果 |
|---|---|---|---|
| `llm_min_evidence_coverage` | 0.6 | 知识：实体级 | 低于则 0 次 LLM 调用 |
| `llm_min_quality_score` | 0.6 | 知识：落库 | 低于则条目不入库 |
| `graph_min_evidence_coverage` | 0.2 | 图谱：候选 | 低于则候选丢弃 |
| `graph_min_node_quality` | 0.55 | 图谱：标记线 | 低于打 `low_quality`，仅影响排序 |
| `graph_reject_node_quality` | 0.3 | 图谱：弱质量线 | 低于打 `weak_quality`，仅影响排序 |
| `graph_min_relation_quality` | 0.5 | —（已退役） | 关系状态改由结构合法性决定，此键不再拦截 |
| `graph_purge_low_score` | true | 落库后 | **只物理删除 rejected**，pending 永久保留 |
| `graph_relation_candidates_enabled` | true | 图谱：关系补充 | 关闭则只剩批量抽取顺带的关系 |
| `llm_graph_batch_size` | 4 | 图谱：属性/关系 | 每批实体数 |
| `llm_graph_identify_segment_chars` | 8000 | 图谱：无字典类的识别 | 分段粒度 |
| `graph_identify_strategy` | dictionary | 图谱：识别 | `dictionary`=字典先行；`llm`=旧的全量 LLM 识别 |
| `graph_identify_judge_batch` | 40 | 图谱：字典词条相关性判断 | 每次调用判断的词条数 |
| `graph_basis_candidate_quota` | 40 | 图谱：关系候选 | 每种依据关系（检验/检查依据）单独的候选配额，不占下面的总配额 |
| `llm_extract_max_concurrency` | 8（.env 常设 6） | 全链路 | 并发调用数，过高会撞网关用户级闸门 |

## 5. 常见故障的因果链

| 现象 | 机制 | 状态 |
|---|---|---|
| **任务成功但 0 条** | 质量门禁 + `graph_purge_low_score` 把 pending/rejected 一起删；任务消息只有「完成」，不报计数 | purge 已改为只删 rejected（待审核保留）；消息仍未带计数 |
| **只有孤立 Disease 节点、关系≈0** | 抽取只接受**单个** `graph_template_id`，而每个模板只声明 1 个类 → 一次抽取只有 1 个节点类；关系模板的跨类端点不存在 → 候选恒为 0 → 0 关系的 Disease 上限 0.30 全被拒 | 已由**类型闭包**解决（`疾病 图谱模型` 1→25 类） |
| **审核队列永远为空** | 同上：`pending` 被物理清除，而同步只取 `active` → 等于绕过审核 | 已修（purge 只删 rejected） |
| **时好时坏** | 模型是否顺手吐"模板外的类"是非确定性的；这类标签会被判 `unknown_type`，只有被合规关系连接时才救回 | 闭包后模板外标签大幅减少；`unknown_type` 仍是兜底闸门 |
| **标题/章节异常** | 解析把表格碎片判成 heading → 假章节 → 切片变碎、检索加权被污染 | 已修（标题守卫 + 跑马页眉指纹） |
| **识别召回低、同一文档两次抽取差异大** | LLM 分段列名词 + 每段只留前 40 个；列出的名词大多不在字典里，挂不上码 | 已改为字典先行（默认）。无字典的类仍受 `graph_section_candidate_limit` 约束 |

## 6. 常见问答

**Q：`replace=True` 是什么？**
见 §3.1。核心：表格页必须用 Docling 结果**替换** fitz 的乱码块；过滤要作用于 `base.blocks`，不能在合并后按页码过滤。

**Q：切完片，抽取怎么从不同切片取数？**
不是顺序读，是按"实体 × 字段"构造查询词在 chunks 上 BM25 检索取 Top-K；知识链路走 chunks，图谱识别走全文分段，关系候选取 chunk 共现。见 §3.2。

**Q：PyMuPDF 和 Docling 各自的作用与场景？**

| | PyMuPDF (fitz) | Docling |
|---|---|---|
| 原理 | 读 PDF 文本层，按字号/坐标切块 | 版面模型（+ 表格结构，可选 OCR） |
| 产出 | 文本块 + 粗标题 | 标题层级、段落、**表格矩阵**、阅读顺序 |
| 速度 | 极快（98 页秒级）、内存小 | 慢（单页冷启动实测约 38s 含模型加载） |
| 弱点 | 不懂版面：双栏读串、表格拉成字符行 | 慢、吃内存；表格结构模型不给力时只出 1×1 单元格 |
| 场景 | 电子版期刊/指南（覆盖大多数） | 扫描件 OCR、复杂表格、多栏排版 |

调度：探测 → 文本层且表格页占比 ≤ `parser_table_page_max_ratio(0.5)` 时走 fitz 快路径，**只把少数页交 Docling 替换**；否则整篇 Docling；扫描件走 OCR。实测 98 页指南走混合路径重跑 57s（其中 Docling 仅处理 10 页）。

**Q：疾病模板要包含症状/检验/检查，需要"一层层递归往下找"吗？**

**先看清一个硬约束**：`ExtractRequest.graph_template_id: str | None` 是**单个**模板（前端 `Form.Item name="graph_template_id"` 也是单选），而 46 个图谱模板**每个只声明 1 个节点类**。所以：

> **一次抽取的图里，注定只有 1 个节点类。** 你只选了 `疾病 图谱模型` → 只会产出 Disease 节点，症状/检验/检查不可能出现；反过来单选 `症状 图谱模型` 就只有 Symptom。

而 `tpl_v3_disease` 的 32 条关系模板里有 31 条的 `targetClassCode` 是 Symptom / Sign / ExamItem / Complication… —— **这些不是"抽取范围声明"，只是关系类型约束**。端点类没声明 → `_generate_relation_candidates` 找不到目标节点 → 这 31 条关系**恒产出 0 个候选**。`tpl_v3_symptom` 同样：`Symptom → MedicalTermAlias / Evidence` 两个目标类都没声明。

结论：**这不是"要不要递归"的问题，而是"一次只能有一个类"的问题。** 递归解决不了它——递归也只会沿着同一个类往下走。

三条出路：

| 方案 | 做法 | 评价 |
|---|---|---|
| **A. 合并模板** | 用 `scripts/merge_v3_graph_templates.py` 生成闭包多类模板（`node_classes` = 各类并集，`relation_templates` 两端都必须落在并集内），抽取时选它 | **推荐**。历史数据最丰富的那几次（145~200 active）用的就是它产出的 `tpl_v3_merged_clinical`；该模板当前不在库中，需重新生成 |
| B. 允许多选 | 改 `ExtractRequest` 为 `graph_template_ids: list[str]`，前端多选，后端合并成闭包 payload | 开发量中等；要处理多模板重复声明同一关系的去重 |
| C. 往 `tpl_v3_disease` 里硬塞类 | 手改模板 `node_classes` | 不推荐：模板语义会糊，且 46 个模板都要改 |

**要真正做成多跳图**（疾病→并发症→该并发症的症状），才需要"有界 BFS"，做法见下：

1. frontier = 上轮新抽出的节点，按 `(label, name)` 全局去重，`active` 的跳过（可复用现有续跑逻辑）；
2. 每层沿用现有 `llm_graph_batch_size` 批量调用；
3. **三重刹车**：最大深度（建议 2）、每层候选预算、边际收益阈值（新增节点数低于阈值即停）；
4. 抽取缓存键要带层/前沿指纹，否则重跑会命中旧结果（现有键不含层级）；
5. **不要无限递归**：医学图里 疾病→并发症→疾病 会成环（高血压→脑卒中→…），没有深度与预算约束必然发散；且网关若有"用户级并发闸门"（本项目实测 GLM 只有 1~2），递归会成倍放大调用量直接撞 429。

成本参考（本项目数据）：98 页指南 → 识别 163 节点 → 1 跳批量抽取 = 163 / 4 ≈ 41 次调用；再加一层（每层新增约 150 节点）约 +38 次。单次 8~20s、并发 2 → 两轮合计 10~15 分钟量级。

**说明**：上面的"闭包"已经在 `_expand_graph_template_closure` 落地（一层，25 类），多跳 BFS 尚未实现——一层闭包已能覆盖"疾病 + 症状/体征/检查/检验/药物/并发症/诊断标准"，满足当前目标；多跳留待明确需求后再做。

---

## 7. 需求对照（立项文档 / 页面重做文档）

| 文档要求 | 现状 | 位置 |
|---|---|---|
| 文档上传 / 落盘 / 元信息 | ✅ | `api/documents.py` + `DocumentService` |
| 解析适配（PDF/Word，云端可选） | ✅ 本地方案：PyMuPDF 快路径 + Docling 按页回补 | `app/parsing/` |
| 文本切片 size=900 overlap=120 | ✅ 另含标题重锚、跑马页眉剔除、小碎片合并 | `chunk_service.py` |
| LLM 抽取（无 LLM 时正则 fallback） | ⚠️ 偏差：**不做降级**，未配 LLM 直接失败（更严格，避免脏数据入库） | `task_service.py` 预检 |
| 模板 CRUD（knowledge / graph） | ✅ 含图谱**类型闭包校验**（仅 save/update 时生效） | `api/knowledge.py`、`_validate_graph_template_closure` |
| 知识条目 → `zycdss.k_knowledge` | ✅ | `BusinessSyncService.sync_knowledge` |
| 图谱节点/关系 → `neo4j_node` / `neo4j_relationship` | ✅ 支持 `dry_run` 预检 | `BusinessSyncService.sync_graph` |
| **入图资格（已入图 / 未挂接）** | ✅ 结构规则自动结算：根类由模板关系推导（只当起点、从不被指向的类，不写死名单），根需 ≥1 条 active 出边，叶子经关系挂根；`pending` 保留为未挂接态（无人工通过/驳回） | `_graph_root_classes` / `_graph_attached_ids` / `_refresh_graph_attachment` |
| **节点质量分（身份/内容/证据）** | ✅ 只评抽取可信度，边数与拓扑不参与；分项落 `score_detail_json` | `_graph_node_quality` |
| 爬虫 | ✅ | `api/crawler.py` + `CrawlerService` |
| 端到端自验证脚本 | ✅ 本次重写，覆盖 上传→解析→切片→检索→抽取→审核→同步(dry-run)；⚠️ 必须对着运行中的服务跑 | `scripts/e2e_smoke.py` |
| 检索验证（生成数据可被检索） | ✅ 由 `/api/documents/search`（FTS5）承担；早期的向量库/RAG 已随轻量化移除 | `fts_search_service.py` |
