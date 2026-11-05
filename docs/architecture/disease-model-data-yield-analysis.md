# 疾病模型产数分析：怎么跑才能「抛出 80%+ 的数据」

> 日期：2026-11-05
> 性质：**只分析，不实现**。
> 读法建议：先看 §0（含更正），再看 §4（80% 怎么定义），最后按 §5 执行。

---

## ⚠️ 更正（2026-11-05 二次核对，以本地运行时库为准）

初版把**仓库根目录的 `data/sqlite/zoe_cdss_knowledge.db`**（git 跟踪的旧副本：53 模板 / 46 图谱 / 含 `tpl_v3_disease`）当成了运行时库，因此 §1.3、§2.1、§2.2、§6.3、§6.7 里"46 类 / 28 类闭包 / 79 关系 / 43 条死关系"这套数字**全部属于那份旧副本，不是当前在跑的系统**。

真实运行时库由 `config.py` 解析得到（`./data` 相对 `backend/` 解析）：

```
sqlite_path = E:\work\zoe-cdss-knowledge\backend\data\sqlite\zoe_cdss_knowledge.db   (34MB, gitignored)
```

该库的实际情况：

| 项 | 值 |
|---|---|
| `knowledge_templates` | 23（15 图谱 + 8 知识） |
| 图谱模板族 | `tpl_biz_*` ×13（从业务库同步）+ `tpl_exam_basis` / `tpl_lab_basis` |
| 疾病模型 | **`tpl_biz_Disease`**，不是 `tpl_v3_disease` |
| 节点类 | 15（Disease / Symptom / Drug / Check / LabCheck / Operation / Treatment / Complication / Alias / Imageology / VITAL_SIGNS / EXAM_PLAN / TREATMENT_PALN / ExamBasis / LabBasis） |
| 关系定义 | 22，**全部 live（无死关系）** |
| 根类 | **只有 `Disease`**（`EXAM_PLAN` / `TREATMENT_PALN` 都是它的目标） |
| 出边分布 | Disease 14、EXAM_PLAN 5、TREATMENT_PALN 3，其余 12 类 0 |

因此：

- **"疾病模型只活在老库里"对本地不成立** —— 本地模型健康，而且比代码内置的 2 个模板完整得多；
- §2.3 的"干净库补不出 Disease"仍然成立（这是空库启动的风险，不是本地现状）；
- §3.8 的"关系门禁算术 0.35 < 0.5 ⇒ 0 active"**仍然成立且是当前最硬的 blocker**（`sys_configs.graph_min_relation_quality = 0.5`）；
- §6 其余各条（证据预算 413 字/片、表格前置、覆盖率门禁空转、知识链路全有全无）与模板无关，**继续成立**。

本地实测回放（缓存里 2026-11-05 01:59 那次真实抽取，模板指纹与当前一致 155 节点 / 158 关系，跑 `_persist_graph`）：

| 口径 | 数值 |
|---|---|
| 节点（去重折叠后） | 139 = **active 102** / pending 30 / rejected 7 |
| R2 = active/(active+pending) | **77.3%** |
| active/total | 73.4% |
| 关系 | 158 → active 138 / rejected 20（全部 `direction_mismatch`） |
| 门禁 0.5 vs 0.30 对比 | **结果完全相同**（说明工作区那份修复已让该门禁失效） |

⇒ 距 80% 只差 **4 个节点**（106/132）；pending 里 **23 个完全没有关系**。

---

---

## 0. 一页结论

| # | 结论 | 证据 |
|---|---|---|
| 1 | 这个项目的核心资产确实是**数据**，但不是"文档"，而是三样：**模板（结构定义）+ chunks（可检索语料）+ kg_nodes/kg_relationships（图谱库存）**。代码是管道。 | 见 §1.1 |
| 2 | **代码与库分叉**：代码内置图谱模板只剩 2 个（检验/检查依据），运行时库是 23 个（15 图谱 + 8 知识），疾病模型是 `tpl_biz_Disease`。播种只在空库执行，所以代码里那 2 个模板在本地**从未生效**。 | `v3_graph_schema.py:144`；`_seed_default_templates` 判空 `:1022` |
| 3 | 在**干净库**上，疾病模型跑不出任何可同步数据：`Disease` 类补不出来、`DISEASE_HAS_*_BASIS` 端点不存在、根类为空 ⇒ active 恒为 0。 | 见 §2.3 演算 |
| 4 | 在**现有库**上，按 HEAD 默认配置，**关系恒为 rejected ⇒ 节点恒为 pending ⇒ 同步恒为 0**。原因是入图门禁 0.5 而 pass1 关系分上限只有 0.35。工作区那份未提交改动正好修这条。 | 实测：pass1 得分 0.35 < 0.5，见 §3.3 |
| 5 | 结构上「入图率 80%」**可达但很紧**：28 个类里 20 个没有合法出边，全靠 `Disease` 的 26 条出边供边；43/79 条关系模板指向被闭包排除的元数据类，永远不可能成立。 | 见 §2.2 / §6 |

一句话：**现在的瓶颈不是模型能力，是"关系能不能合法成立"这一件事**——它同时决定了 `active`、决定了同步、也决定了你看到的"数据量"。

---

## 1. 重新梳理：这个项目的数据长什么样

### 1.1 三层资产

```
结构层（模板）          语料层（解析产物）           库存层（抽取产物）
knowledge_templates  →  documents + chunks      →  knowledge_items
  ├ 7 个 knowledge        （900 字/片，120 重叠）     kg_nodes
  └ 46 个 graph           带 page_no / section_title   kg_relationships
kg_node_classes /                                     ↓
kg_relation_templates                                 business_sync_log
                                                      ↓ 只推 active
                                                   Oracle: K_KNOWLEDGE /
                                                   NEO4J_NODE / NEO4J_RELATIONSHIP
```

- **模板层**是可复用的"产能"，改一次影响全部历史重抽（模板指纹进缓存键）。
- **语料层**是一次性投入但可复用（解析按内容哈希缓存，同一文件全局只解析一次）。
- **库存层**是唯一能变现的产出，也是审核/同步的对象。

结论：**能"抛出"的东西只有库存层**。讨论 80% 必须落到 `kg_nodes` / `kg_relationships` 的行数与状态上，而不是"抽取任务 success"。

### 1.2 表清单（本地库实测）

| 表 | 行数 | 语义 | 是否产出 |
|---|---|---|---|
| `knowledge_templates` | 53 | 模板（7 knowledge + 46 graph） | 产能 |
| `kg_node_classes` | 46 | 模板声明的节点类（含属性定义） | 产能 |
| `kg_relation_templates` | 103 | 模板声明的关系（类级，非实例） | 产能 |
| `documents` / `chunks` | 0 / 0 | 解析语料 | 中间物 |
| `kg_nodes` / `kg_relationships` | 0 / 0 | 图谱实例（active/pending/rejected） | **产出** |
| `knowledge_items` / `knowledge_sections` | 0 / 0 | 结构化条目 | 产出（前端已隐藏） |
| `knowledge_extraction_jobs` | 0 | 任务与统计（`stats_json` 存 active/pending/rejected） | 度量 |
| `business_sync_log` | 0 | 同步流水（幂等） | 度量 |

> 本地库被清过（commit `974d1c2` "删除没用的数据"），**真实数据在服务器 `192.168.8.94` 的 `backend/data/sqlite/`**，部署脚本会整包带上并先备份。

### 1.3 代码与库的分叉（最重要的一条）

| | 代码认为的图谱模板 | 库里实际在用的 |
|---|---|---|
| 数量 | **2 个** | 46 个 |
| 类 | `ExamBasis` / `LabBasis`（各 2 个属性） | 46 类（Disease 22 属性等） |
| 疾病关系 | `DISEASE_HAS_EXAM_BASIS` / `DISEASE_HAS_LAB_BASIS` | 旧 32 条小写关系 |

原因：`_seed_default_templates()` 只在 `knowledge_templates` **为空**时播种（`knowledge_center_service.py:1021-1024`）。老库非空 ⇒ 永远不会被新代码覆盖 ⇒ 代码里已经把 46 个模板精简成 2 个依据模板，但库还是老的。

**风险**：
- 换新库 / 清库重播 ⇒ 疾病图谱模板消失，`Disease` 类也没有了；
- 反向：老库里的 `ExamObservation` / `LabSubitem` 又和 `docs/architecture/lab-exam-basis-migration.md` 的新契约冲突（G9）。

### 1.4 前端已经收窄成"图谱生产线"

`App.tsx` 里 static knowledge 相关路由全部重定向掉了；`Documents.tsx:484-496` 的抽取弹窗**只有图谱模板**，一次选一个。所以今天的"跑疾病模型"就是：

> 勾选若干文档 → 选「疾病 图谱模型」→ 批量图谱抽取 → 去图谱资产库看 active / 未挂接 → 同步。

---

## 2. "疾病模型"到底有几个

### 2.1 老代：库里这套（1 类 → 闭包 28 类）

`tpl_v3_disease` 只声明 `Disease`（22 属性），32 条关系指向 25 个未声明的类。抽之前 `_expand_graph_template_closure`（`knowledge_center_service.py:2763`）按关系定义迭代补类：

| 指标 | 实测值 |
|---|---|
| 闭包后类数 | **28**（原 1 + 补 27） |
| 闭包后关系定义 | **79**（原 32 + 补 47） |
| 其中两端都在 28 类内的「活关系」 | **36** |
| 指向被排除元数据类的「死关系」 | **43**（`has_alias`→MedicalTermAlias、`supported_by_evidence`→Evidence、`based_on_guideline`、`has_clinical_rule`、`has_threshold_rule`、`has_clinical_pathway`、`has_differential_rule`） |
| 有合法出边的类 | **8 个**（Disease 26、TreatmentPlan 3、ExamPlan 2、Definition/DiagnosisCriteria/ExamItem/LabItem/LabSubitem 各 1） |
| **零合法出边的类** | **20 个**（Symptom、Sign、Medication、Complication、StandardDiagnosis…） |

排除名单来自 `config.py:212-215`：
`Evidence, Guideline, SourceSection, MedicalTermAlias, ThresholdRule, ClinicalRule, ClinicalPathway`

**推论**：36 条活关系里 26 条是 `Disease → X`。也就是说——

> 整张图能不能立起来，几乎完全取决于 **Disease 节点有没有出边**，以及模型有没有把这些边写出来。

### 2.2 关系拓扑（实测）

| 类 | 活出边 | 活入边 |
|---|---|---|
| Disease | 26 | 1（`has_clinical_subtype` 自指） |
| TreatmentPlan | 3 | 1 |
| ExamPlan | 2 | 2 |
| ExamItem / LabItem / LabSubitem | 1 | 2 |
| Definition / DiagnosisCriteria | 1 | 1 |
| **其余 20 个类** | **0** | 1~2 |

### 2.3 新代：代码这套（2 类，依据边模型）

`build_v3_graph_templates()` 现在只返回：

```
tpl_v3_exam_basis: ExamBasis(检查依据)
  DISEASE_HAS_EXAM_BASIS: Disease -> ExamBasis
  supported_by_evidence : ExamBasis -> Evidence        (Evidence 被闭包排除)
tpl_v3_lab_basis:  LabBasis(检验依据)
  DISEASE_HAS_LAB_BASIS: Disease -> LabBasis
  supported_by_evidence : LabBasis -> Evidence
```

在**干净库**上演算闭包的结果：

```
fresh catalog: ['ExamBasis', 'LabBasis']
tpl_v3_exam_basis: classes=['ExamBasis']  rels=2  unresolvable=['Disease']
   roots = ['Disease']       ← 根类是个补不出来的类
   relation (两端都声明的): [] ← 一条活关系都没有
```

即：`Disease` 在类目录里无定义 → 补不出来 → `DISEASE_HAS_EXAM_BASIS` 的起点永远不存在 → `_generate_relation_candidates` 产 0 → `_persist_graph` 里 `expected_map` 只有 ExamBasis，任何 Disease 节点都会被判 `unknown_type` 并删除 → 根类 `Disease` 的 backbone 为空 → **active 恒 0**。

**结论**：新代模型必须先把 `Disease` 类定义补进模板（或补进类目录）才能工作；它现在能在老库上"看起来能跑"，纯粹是因为老库的 46 个模板顺带提供了 `Disease` 和它的 32 条出边。

---

## 3. 数据漏斗：从 PDF 到 active，每一级漏在哪

```mermaid
flowchart TD
    A[PDF/DOCX] -->|解析+切片| B[chunks 900字/片]
    B -->|全文分段 8000字| C[识别候选]
    C -->|每段上限 40| C2[去重+打分]
    C2 -->|mentions>0 & coverage≥0.2| D[待抽实体]
    D -->|每批 4 个, 证据 10000 字封顶| E[节点+关系]
    E -->|关系候选补充 ≤80| E2[关系全集]
    E2 -->|类型在模板内 + 方向对 + 端点存在| F[kg_nodes/rels]
    F -->|unknown_type / empty_shell / orphan_alias| X[rejected → purge 物理删除]
    F -->|结构挂靠 root| G[active]
    F -->|挂不上| P[pending 未挂接]
    G -->|同步只取 active| H[Oracle 业务库]
```

### 3.1 L0 解析与切片

- 切片 `chunk_size=900 / overlap=120`，表格独立成片。98 页指南实测 249 片。
- 解析侧对产数影响最大的是**标题结构**：章节标题参与 BM25 并 +12 加权（`evidence_retrieval_service_v2.py:120-125`），标题脏会直接污染取数。
- 切片阶段会丢"参考文献"（40% 位置之后）、跑马页眉、装饰块——这部分丢失是**预期行为**，不算产数损失。

### 3.2 L1 识别（`_identify_graph_entities`, `:3687`）

| 机制 | 参数 | 产数影响 |
|---|---|---|
| 全文按章节切段 | `llm_graph_identify_segment_chars=8000` | 98 页 ≈ 194K 字 ≈ **25 段** |
| 多类两段式 | `graph_identify_scope_threshold=8`；本模板 28 类 > 8 ⇒ 触发 | 每段 **2 次调用**（类型存在性 + 结构化识别），共 ≈50 次 |
| **类型存在性返回空 ⇒ 整段丢弃** | `:3780-3783` `if not scoped_classes: return []` | 一次误判 = 该段所有实体全丢。这是最高风险的静默丢失点 |
| 每段候选上限 | `graph_section_candidate_limit=40` | 表格密集段（如"常用降压药"一张 14×5 表）会撞上限被截断 |
| 输出 token 上限 | `llm_graph_identify_max_tokens=6144` | 稠密段会截断；有 `allow_partial` + salvage 兜底，但截断即丢尾部 |
| 识别模型 | `llm_model_light` | 轻量模型召回低于主模型（可接受，但影响 L1） |

### 3.3 L2/L3 抽取与证据预算（最被低估的一环）

`_extract_graph_entities_batch`（`:4308`）每批最多 4 个实体，每个实体 `top_k=6` 片证据，然后交给 `build_evidence_text` 按 **10000 字总预算**平均分配（`evidence_retrieval_service_v2.py:172-193`）：

```
fields = 4（每个实体 1 个 FieldQuery）
weight_sum = 4 → field_budget = 10000/4 = 2500
chunk_budget = (2500 - header) / 6 ≈ 413 字/片
每实体 ≈ 6 × 413 ≈ 2.5K 字证据
4 个实体合计 ≈ 10.2K > 10000 ⇒ 末尾切片被硬截断
```

对比**单实体路径**（`_extract_graph_entity`, `:4355`）：`top_k=10`，预算全给它 ⇒ `chunk_budget ≈ 997`，**单实体证据量是批量模式的 4 倍**。

> 这解释了为什么"批量省成本"和"抽得全"在这个实现里是直接对立的：
> `batch=4` 时第 3、4 个实体基本只能看到"半份证据"，属性和关系都会缺。

### 3.4 L4 关系产出（三条通路）

| 通路 | 位置 | 供给量 | 方向合法性 |
|---|---|---|---|
| ① 批量抽取顺带产出 | `_llm_graph_segment` | 批内 + 证据里出现的关联节点 | 模型自由，可能错 |
| ② 本地候选生成 + LLM 验证 | `_generate_relation_candidates` `:4123` | **每文档上限 80**（`graph_relation_candidate_max`），按类型保底 `80/关系类型数 ≈ 1~2` 条 | **构造上必然合法**（端点类型取自模板对） |
| ③ 人工补挂 | `POST /knowledge/kg/relationships` | 逐条 | 合法 |

通路②是**唯一"零风险增边"**的手段，但被 80 的天花板卡死：一份 495 节点的文档最多补 80 条边，约占 16%。

### 3.5 L5 落库状态（`:4859-4887`）

```python
rejected  ⟸ label 不在模板声明的类里（unknown_type）
           ⟸ 空壳：无码/无证据/无属性/无边 同时成立（empty_shell）
           ⟸ 别名类且零关系（orphan_alias）
pending   ⟸ 其余全部
```

`graph_purge_low_score=true` 时 **只物理删除 rejected**（`:5068-5077`），pending 永久保留。

**质量分（`:2967`）不参与状态判定**，只打 `low_quality` / `weak_quality` 标记用于排序。所以"分数低"不会让你丢数据，`unknown_type` / `empty_shell` 才会。

### 3.6 L6 入图资格（`:3052`）

```python
root_classes = sources - targets  （为空则退化为 sources）
backbone = 属于 root_classes 的节点
seeds    = backbone 中有 ≥1 条 active 出边的节点
attached = 从 seeds 出发、沿 active 边（无向）BFS 能到达的所有节点
active   = attached
```

在 28 类闭包下，`sources - targets` 为空（每个类都既是起点又是终点），**退化成"所有源类都是根"= 28 个根**。于是：

> `active ⟺ 该节点至少有 1 条合法（active）关系。

这既是好消息（门槛低）也是坏消息（完全依赖边供给，见 §3.4）。

### 3.7 L7 同步（`business_sync_service.py:782,803`）

只取 `status='active'`。所以：

```
你看到的"数据量" = active 行数
pending 虽然在库里、在前端"未挂接"里能看到，但同步不出去 = 没进业务库
```

### 3.8 关键算术：为什么 HEAD 版本抛出 0 条

关系状态在 pass 1 就定了（`:4718-4744`）：

```python
rel_q, rel_flags = self._graph_relation_quality(r, "", "", ...)   # 端点 id 尚未解析！
provisional_active = rel_q >= min_rel_q and direction_ok          # HEAD 版本
```

pass 1 传进去的 `start_id/end_id` 是空串，`_graph_relation_quality` 的端点项 `+0.25` 拿不到，只剩"类型 0.2 + 方向 0.15" = **0.35 上限**。

实测（直接调真实函数）：

```
pass1 (端点 id 尚未解析): 0.35 ['endpoint_missing']
pass2 (端点已解析)      : 0.6  []
方向反了                : 0.45 ['direction_mismatch']

HEAD 判定: 0.35 >= graph_min_relation_quality(0.5)  →  False
```

⇒ HEAD 版本下**每条关系都是 rejected** → 被 purge 删除 → `active` 边 0 条 → `attached` 为空 → **全部节点 pending** → 同步 0 条。

> 工作区那份未提交改动已把判定改成 `bool(rel_type) and direction_ok and type_ok`，正是修这个问题。
> 兜底方案（不改代码）：把 `graph_min_relation_quality` 在系统配置里设成 ≤0.35。

---

## 4. "80%" 到底指什么：五种分母

| 代号 | 定义 | 公式 | 现状 | 说明 |
|---|---|---|---|---|
| **R1 保留率** | 识别出的候选里，还有多少行留在库里 | `(active+pending)/识别候选` | 高（≈95%+） | 只有 rejected 被删，且 rejected 只在三种条件下触发 |
| **R2 入图率** | 库里的节点有多少能入图 | `active/(active+pending)` | **0%（HEAD）** / 历史 ≈35% | **建议作为主 KPI**，直接等于"能同步出去的比例" |
| R3 同步成功率 | active 里同步成功多少 | `sync_ok/active` | 未测 | 受 Oracle 幂等/编码约束 |
| R4 字段填充率 | 模板属性填了多少 | `有值属性/模板属性` | 低（疾病类必填属性全是元数据，恒 0） | 只影响展示，不影响产数 |
| R5 事实召回 | 抽到的金标准事实占比 | `∀ Gold` | 未测（需标注集） | 唯一能证明"抽得全"的指标 |

**推荐验收口径**：

```
主指标：R2 = active / (active + pending) ≥ 0.80
护栏：  R1 ≥ 0.90（别为了 R2 把 pending 删了）
        人工抽检 50 条，错边率 ≤ 5%
```

**为什么 80% 很紧**：`active` 完全由边供给决定。历史实测 121 个节点里 42 active / 79 pending（65% 未挂接，见 `scripts/rescore_graph_nodes.py` 注释）。要把 65% 的未挂接压到 20% 以内，需要**边数翻倍以上**——这只能靠 L4 的三个通路同时加量。

---

## 5. 跑法：不改代码就能做的

### 5.1 跑之前先确认四件事

1. **库里有几套模板**：`SELECT COUNT(*) FROM knowledge_templates` → 53 才是老模型，2 就是新模型（新模型必须先补 `Disease` 类，否则别跑）。
2. **关系门禁的实际值**：`SELECT * FROM sys_configs WHERE key='graph_min_relation_quality'`。页面值优先于 env；显示 0.5 或没有该行 ⇒ HEAD 代码会全灭。
3. **模型是否可用**：`llm_model`（抽取）与 `llm_model_light`（识别/同义归并/关系验证）都要配；轻量模型留空会让识别回落到主模型（更慢更贵，但不错）。
4. **文档形态**：见 5.3，这一条对产出率的影响比任何参数都大。

### 5.2 配置清单（系统配置页可直接改，改完不必重启）

| 键 | 现值 | 建议 | 理由 | 代价 |
|---|---|---|---|---|
| `graph_min_relation_quality` | 0.5 | **≤0.35**（或直接上工作区修复） | P0：否则 active 恒 0 | 无 |
| `llm_retrieval_max_context_chars` | 10000 | **24000** | 批内 4 个实体现在分不到证据（§3.3） | 单次 prompt 变长，延迟 +30~60% |
| `llm_graph_batch_size` | 4 | **2**（保守）或 4 配 24000 | 实体证据翻倍，属性和关系都会多 | 调用数 ×2 |
| `llm_extract_max_tokens` | 4096 | **8192** | 批内要吐"节点+属性+关系"，4096 常截断 | 无（只影响上限） |
| `graph_relation_candidate_max` | 80 | **400** | 唯一零风险的增边通路（§3.4） | 验证调用 ≈400/12 ≈ 34 次/文档 |
| `graph_section_candidate_limit` | 40 | **80** | 表格密集段会撞 40 | 候选变多，后续调用变多 |
| `llm_graph_identify_max_tokens` | 6144 | **8192** | 减少识别截断 | 无 |
| `graph_min_evidence_coverage` | 0.2 | **保持**（或 0） | 实测该门禁已"名存实亡"（§6.4），调它没收益 | — |
| `graph_candidate_budget` | 0 | 保持 0 | 0 = 不限 | — |
| `llm_extract_max_concurrent_jobs` | 2 | 按网关定 | 高于网关并发会 429，整批更慢 | — |
| `llm_extract_max_concurrency` | 8（.env 常 6） | 6~8 | 同上 | — |

> 注意：这些参数大多进了**抽取缓存键**（`_graph_cache_strategy`, `:1593`），改完重跑不会命中旧缓存——这是好事，别以为是 bug。

### 5.3 文档形态：影响最大的"非参数"变量

| 文档类型 | R2 预期 | 原因 |
|---|---|---|
| 单病种指南/专家共识（如《中国高血压防治指南》整本） | 高 | 一个 Disease 主干 + 大量从属类，出边供给充足 |
| 多病种手册/教科书章节 | 中低 | 多个 Disease 竞争，识别候选被 40/段截断，从属节点挂不到主干 |
| 单篇文献/病例报告 | 低 | 实体少，边更少，大量 pending |
| 检验/检查说明书 | 不适用 | 应该跑 `tpl_v3_exam_basis` / `tpl_v3_lab_basis`，不是疾病模型 |

**建议**：先把"一份文档 = 一个主病种"这个前提守住。**按病种切分 PDF 再上传**，比任何参数调整都有效——它同时解决识别截断、证据分散、以及"谁是谁的从属"三个问题。

### 5.4 一次完整跑批的顺序

```
① 文档：按病种切分 → 上传 → 等 parsed（确认 chunks>0、空页率低）
② 抽前核对：模板选「疾病 图谱模型」，不要同时勾知识模板（前端已无此入口）
③ 抽取：小批量先跑 1 份，看任务消息
         "nodes=NNN(active=.. pending=.. rejected=..) rels=.."
         —— 这条消息就是产数看板（task_service.py:279-298）
④ 判断：
   active==0        → 见 §3.8（关系门禁）
   pending 占比>50% → 走 §5.5 补边
   rejected 占比>30% → 模板/归一问题（unknown_type），查日志 "label %r not in template"
⑤ 补边：要么调 graph_relation_candidate_max 重抽，要么人工在图谱页补关系
⑥ 重算状态：pending 补边后自动重算（`_refresh_graph_attachment`），或跑 rescore 脚本
⑦ 同步：先 dry-run，再正式；只推 active
```

### 5.5 把 pending 拉进 active 的三种手段（按性价比排）

| 手段 | 成本 | 效果 | 现状 |
|---|---|---|---|
| **A. 重跑关系候选**（`graph_relation_candidate_max` 调大后重抽） | LLM：34 次/文档 | 直接、合法边 | 已实现，只是上限太低 |
| **B. 人工补一条 `Disease → 本节点` 的关系** | 人力 | 100% 生效（补完自动入图） | 已实现（前端"未挂接"入口） |
| **C. 重算挂靠**（`scripts/rescore_graph_nodes.py --apply`） | 0 | 把"其实已经连上、只是旧口径没算"的节点升上来 | 已实现，**建议先 dry-run 看能升多少** |

> C 是唯一"零 LLM 成本"的提产手段，而且脚本注释里已记录过它能把大量高质量 pending 升成 active。跑之前先 `--apply` 前 dry-run。

### 5.6 成本估算（98 页指南 / 495 实体）

| 环节 | 调用次数 | 说明 |
|---|---|---|
| 识别 | ≈50 | 25 段 × 2（类型探测 + 结构化） |
| 批量抽取 | 124（batch=4）/ **248（batch=2）** | 每批一次 |
| 关系候选验证 | ≤7（cap=80）/ **≈34（cap=400）** | 12 条/次 |
| 同义归并 + 元数据 | 2~3 | — |
| **合计** | ≈183（现状）/ **≈335（80% 配置）** | 单次 8~20s，并发 6 ⇒ **6~15 分钟/文档** |

---

## 6. 不改代码就到不了 80% 的七个坎

> 以下每条都只描述问题与改法，**未实现**。

### 6.1 P0｜关系门禁算术（`knowledge_center_service.py:4718-4744`）
**现象**：HEAD 下 active 恒 0、同步恒 0。
**根因**：pass 1 用未解析端点算分（上限 0.35），却拿 0.5 做门槛。
**改法**：工作区那份改动（`provisional_active = bool(rel_type) and direction_ok and type_ok`）已在做；或配置兜底 ≤0.35。

### 6.2 P0｜干净库上 `Disease` 类补不出来（`_graph_class_catalog` `:2727` + `v3_graph_schema.py`）
**现象**：新环境首跑，疾病模型产不出任何 Disease 节点，`DISEASE_HAS_*_BASIS` 一条都建不起来。
**根因**：内置模板只剩 2 个依据类，类目录里没有 `Disease`；闭包日志会打 `class Disease 无定义可补`。
**改法**：把 `Disease`（及必要从属类）作为类目录的一部分，而不是依赖"老库里恰好有"。

### 6.3 P1｜43/79 条死关系在污染提示词（`_expand_graph_template_closure:2864`）
**现象**：模型被要求输出 `has_alias` / `supported_by_evidence` / `based_on_guideline` 等关系，但目标类被闭包排除，端点永远不存在 ⇒ 关系必然 `endpoint_missing` ⇒ rejected。
**影响**：79 条关系定义里 54% 是死关系，白占输出 token、稀释注意力、制造 rejected 行。
**改法**：闭包时把"两端不在最终类集内"的关系**移出** `relation_templates`（而不是留在里面）。

### 6.4 P1｜证据覆盖率门禁已名存实亡（`_class_expected_prop_names:3924` + `_entity_evidence_coverage:4088`）
**现象**：`graph_min_evidence_coverage=0.2` 实际什么都滤不掉。
**根因**：它取 `max_props=8` 个属性名，而模板前 8 个属性是 `图谱内部ID / 实体类型 / 图谱编码 / 标准主名称 / 展示名称 / 别名 / 描述 / 数据状态` —— 全是元数据。用这些词检索，实体名必然出现，覆盖率恒 ≈1.0。
**影响**：既没起过滤作用，也没起排序作用；"低质候选"拦不住。
**改法**：改成用**模板业务属性**（如 `icd10`、`clinicalManifestation`）或"实体名 + 章节"的口径重算。

### 6.5 P1｜`_document_text` 把所有表格排到正文前面（`:5980-5985`）
**现象**：识别看到的是"全部表格 + 全部正文"，不是阅读顺序。
**影响**：表格密集的指南 → 前若干段全是表格碎片 → 每段 40 个候选上限被撞满 → 截断；且章节上下文错位。
**改法**：按 `chunk_index` 单键排序即可（表格本来就有独立 chunk，不需要前置）。

### 6.6 P1｜跨类同名折叠会制造 `direction_mismatch`（`:4610-4635` → `:4526-4529`）
**现象**："蛋白尿"同时被识别成 Disease / Symptom / Complication，折叠后只留 Disease。
**后果**：原本合法的 `Disease -[has_symptom]-> 蛋白尿` 变成 `(Disease, Disease)`，与模板对不上 ⇒ 方向错配 ⇒ 关系 rejected。
**改法**：折叠时若幸存者 label 与关系模板的端点类型冲突，应**重定向该关系类型**（Symptom→该节点改成 Disease→该节点），而不是直接判死。

### 6.7 P2｜20 个类没有合法出边，只能当叶子
**现象**：Symptom/Sign/Medication 等 20 个类 `liveOut=0`，它们的一切关系都必须由 Disease 发起。
**影响**：任何没被 Disease 出边覆盖到的从属节点，永远 pending。这是 R2 的**结构性天花板**。
**改法**（择一）：
- 给这些类补"类内关系"（如 `Symptom -has_related_symptom-> Symptom`、`Medication -combines_with-> Medication`），把边供给从单点扩成网状；
- 或接受它们只能靠 `Disease → X` 覆盖，并在抽取时**强制**每批都带 Disease 作为上下文（现在只有证据里恰好出现才会带）。

### 6.8 P2｜知识链路是"整篇一条、全有全无"
**现象**：7 个知识模板**都没有 `item_key`**（实测），所以 `_llm_extract_entities` 那条按实体产出的路是死代码。
**后果**：`_persist_knowledge` 对整篇只产 **1** 条，且 `_knowledge_quality` = 属性填充率与栏目填充率的平均，**< 0.6 直接 0 条**（`:3264`）。指南类文档属性（别名/英文名/是否遗传…）多为空 ⇒ 均值 ~0.5 ⇒ 整篇 0 条。
**改法**：给疾病知识模板加 `item_key`（按疾病名逐实体产出），这把"全有全无"变成"逐实体淘汰"。
**现状判断**：前端已隐藏结构化页，**这条链路可以暂时不管**，但如果要"数据"，这是唯一能产出属性级知识的路。

---

## 7. 怎么证明到了 80%

### 7.1 现成的计数器（不用开发）

- 任务消息：`完成：nodes=495(active=396 pending=99 rejected=0) rels=644`（`task_service.py:279-298`）
- `knowledge_extraction_jobs.stats_json`（`extract_document:1528-1541` 写入）
- 前端图谱页分类展示 active / 未挂接

### 7.2 一条 SQL 看产数

```sql
-- 按文档看入图率
SELECT doc_id,
       COUNT(*) AS total,
       SUM(status='active')  AS active,
       SUM(status='pending') AS pending,
       ROUND(1.0*SUM(status='active')/COUNT(*), 3) AS r2
FROM kg_nodes GROUP BY doc_id ORDER BY r2;

-- 关系为什么死（把 quality_flags 展开看）
SELECT relation_type,
       SUM(status='active') AS ok,
       SUM(json_extract(quality_flags,'$') LIKE '%endpoint_missing%') AS endpoint_missing,
       SUM(json_extract(quality_flags,'$') LIKE '%direction_mismatch%') AS direction_mismatch
FROM kg_relationships GROUP BY relation_type;

-- 哪些类永远挂不上
SELECT label, COUNT(*) FROM kg_nodes WHERE status='pending' GROUP BY label ORDER BY 2 DESC;
```

### 7.3 唯一的"召回"证明：小样本标注

抽 1 份 10 页的单病种指南，人工列出 50 条应有事实（病-症、病-药、病-检查），跑完后算命中率 = R5。**这个数才是"抽得全不全"的唯一硬证据**，R2 只证明"抽到的没丢"。

---

## 8. 解决方案（四条发现 → 分档处置）

> **前置约定**
> - 档位：**A = 只改配置/数据**（页面即可，零发版）｜**B = 改模板数据**（需业务侧确认契约）｜**C = 改代码**（待批准，本文不实现）。
> - 是否**击穿抽取缓存**：击穿 = 要重跑 LLM（花钱、按小时计）；不击穿 = 重抽时命中缓存、只重算落库（0 成本）。
> - 实测缓存键组成（`_graph_cache_strategy:1600`）：
>   `tpl` / `merge` / `minq` / `rej` / **`relq`** / `cov` / `budget` / **`seg`** / **`batch`** / `mode` / `relcand` / **`relmax`**
> - **不在缓存键里**：`llm_retrieval_max_context_chars`、`llm_extract_max_tokens`、`llm_graph_identify_*`、**全局提示词（`/prompts`）**。
>   ⇒ 只改这几项，重抽会命中旧缓存、**看起来"改了没效果"**；必须搭一个进键的旋钮（如 `batch`）或清 `extraction_cache` 对应行才会生效。

---

### 8.1 发现一｜关系全被判死 → `active = 0`

**现象**：任务 success，节点全是"未挂接"，同步 0 条。
**根因**：pass1 用**未解析端点**算分，上限 0.35，却拿 0.5 做门槛（实测 `0.35 < 0.5`）。

| 档 | 做法 | 改码 | 击穿缓存 | 代价 | 预期 |
|---|---|---|---|---|---|
| **A1** | 系统配置 `graph_min_relation_quality = 0.3` | 否 | **是**（`relq` 在键里） | 全量重抽 | 0% → 77% |
| **C1** | 上工作区那份修复（状态只看结构：类型在内 + 方向对） | 是（已写好） | 否（键不变） | **0 元**：重抽命中缓存，只重算落库 | 0% → 77%（实测） |

**推荐 C1，不推荐 A1**：A1 要为此重跑全部文档的 LLM；C1 键不变，`extraction_cache` 里有历史结果，重抽 = 命中缓存 + 重算状态。
**例外**：C1 要发版，如果线上等不了，A1 可以先顶上（接受一次全量重抽）。

**验收**：同一份文档重抽后 `kg_nodes` 出现 `status='active'`；任务消息从 `active=0` 变为 `active>0`。

---

### 8.2 发现二｜证据预算被稀释到 413 字/片

**现象**：批内第 3、4 个实体抽出的属性/关系明显偏少。
**根因**：`build_evidence_text` 把 10000 字按"字段数"均分，4 个实体 ⇒ 2500/字段 ⇒ `/6 片` = **413 字/片**；单实体路径是 **997 字/片**（4 倍差距）。

| 档 | 做法 | 改码 | 击穿缓存 | 代价 | 预期 |
|---|---|---|---|---|---|
| **A2** | `llm_graph_batch_size 4→2` + `llm_retrieval_max_context_chars 10000→24000` + `llm_extract_max_tokens 4096→8192` | 否 | 是（`batch` 在键里） | 调用数 ×2，单次 prompt 变长 | 每实体证据 ≈1.0K 字/片；属性与关系同步增加 |
| **A2'** | 只调 `context`（不动 batch） | 否 | **否** ⇒ 无效 | — | 做不成，别单独改 |
| C2 | 证据预算按"实体重要性"分配，而非均分 | 是 | — | 中 | 同 A2 但不用翻倍调用 |

**推荐 A2**（三个一起改，一次重抽到位）。风险：并发不变时单文档耗时约翻倍；网关有用户级闸门时先测 1 份。

---

### 8.3 发现三｜关系供给不足 + 22 个 pair 的类型天花板

拆成两个独立问题，方案不同：

#### 8.3.1 供给不足：30 个 pending 里 **23 个一条关系都没有**

| 档 | 做法 | 改码 | 击穿缓存 | 代价 | 预期 |
|---|---|---|---|---|---|
| **A3** | `graph_relation_candidate_max 80→400`（每文档验证调用 7→34 次） | 否 | 是（`relmax` 在键里） | +27 次调用/文档 | 共现节点基本都能补到边 |
| **A3'** | 提示词加一条硬规则："每个实体至少要有一条关系；证据里出现主疾病名时必须连到主疾病"（`PUT /prompts`） | 否 | **是**（提示词不进键，但需搭 `batch` 一起改） | 可能造出无证据边（`no_relation_evidence` 已占 134/138） | 边数↑，质量存疑 |
| **A3''** | 人工在图谱页对 pending 节点补 `疾病 → 本节点` | 否 | 否 | 23 条 × ~10s | **100% 确定性**，补完自动入图 |
| C3 | 候选生成加"文档级兜底"：表格/孤立片段里没和主疾病共现的节点，也允许生成 `主疾病→节点` 候选让 LLM 判 | 是 | — | 中 | 根治表格段断供 |

**注意**：候选生成要求"两端节点都存在且**同片共现**"。药品表里的 `氯吡格雷` 与 `AMI` 往往不在同一片 ⇒ 即使把 cap 提到 400，这类节点仍可能是 0 候选。所以 **A3 覆盖不到的那部分，只能靠 A3'' 人工兜底或 C3**。

#### 8.3.2 类型天花板：20 条关系"医学上对、模板上不合法"

实测样本：

```
硝酸甘油          -HAS_SYMPTOM->  头痛          药品→不良反应，模板只允许 Disease→Symptom
硝酸酯类药物       -HAS_DRUG->     硝酸甘油       药品类别→成员，模板只允许 Disease→Drug
AMI              -HAS_COMPLICATION-> 心源性休克   并发症本身就是疾病，两边都是 Disease
心肌梗死           -ALIAS_IS->     AMI            AMI 被标成 Disease 而不是 Alias
```

| 档 | 做法 | 改码 | 击穿缓存 | 说明 |
|---|---|---|---|---|
| **B1** | **同一关系码追加第二个合法端点组合**：`rel_pairs` 是 `set`，由模板关系累积（`:4590-4597`）。在 `tpl_biz_Disease` 里再挂一条 `DISEASE_HAS_COMPLICATION → Disease`，则 `(Disease,Complication)` 与 `(Disease,Disease)` **同时合法** | 否（模板数据） | 是（`tpl=` 指纹变） | 一眼见效；但**新端点组合会写进业务库**，必须先和 CDSS 侧确认消费方认不认 |
| **B2** | 同理给 `HAS_DRUG` 加 `(Drug,Drug)`、给 `HAS_SYMPTOM` 加 `(Drug,Symptom)` | 否 | 是 | 语义要业务定义（"药品的类别成员" / "药品不良反应"）；不加定义会污染图谱 |
| **A4** | 提示词强化标签纪律："别名必须归 Alias，不得归 Disease""症状/不良反应不是疾病" | 否 | 是（搭 `batch`） | 治 `ALIAS_IS` 那一类，成本最低 |
| C4 | 允许节点多标签（Disease + Complication），折叠时按关系需求重定向 label（`:4610`） | 是 | — | 根治"并发症只能二选一"，但要改数据模型与同步契约 |

**推荐顺序**：A4（先治标签）→ 观察；仍不达 80% 再上 B1（需业务签字）；C4 作为长期项。

---

### 8.4 发现四｜模板三处定义并存，空库退化

**现象**：同一套图谱模型存在三份定义，来源不同、内容不同：

| 位置 | 内容 | 谁在用 |
|---|---|---|
| 业务库 `ZYCDSS.NEO4J_NODE_CLASS/NEO4J_NODE_RELATION` | 权威定义（类 + 属性 + 关系） | 业务系统 |
| 本地库 `knowledge_templates`（`tpl_biz_*` ×13） | 从业务库同步来的副本 | **抽取实际在用** |
| 代码 `build_v3_graph_templates()` | 只剩 2 个依据模板 | 只在**空库**时播种 |

**根因**：`_seed_default_templates:1022` 判空即返回 ⇒ 代码这份在非空库永远不生效；而空库（新机器/新 Docker 卷，`.dockerignore` 排除了 `backend/data`）会退化成 2 个模板，`Disease` 类缺失 ⇒ 疾病模型不存在。

| 档 | 做法 | 改码 | 说明 |
|---|---|---|---|
| **A5** | 把 `backend/data/sqlite/zoe_cdss_knowledge.db` 当**正式产物**纳入备份/恢复流程；新环境先恢复库再启动 | 否 | 最省事；但要改部署纪律（现在 deploy 会用本地库覆盖远端，仅做备份不自动回滚） |
| **A5'** | 用 `GET /knowledge/templates` 导出 15 个图谱模板为 JSON 快照，纳入版本管理；新环境用 `POST /knowledge/templates` 导入 | 否 | 有快照就不怕空库；导入是幂等 upsert 需自己保证 |
| **B3** | 把"以业务库为源"制度化：`sync_graph_templates_from_biz_db.py` 纳入发布流程（或定时），本地库永远由业务库重建 | 否（用现有脚本） | **推荐**：与"图谱单源"方向一致，消除三份定义 |
| C5 | 播种改为**版本化幂等 upsert**（不再只在空库写），并在启动时校验 `kg_node_classes` 数量，低于阈值告警/自动补 | 是 | 根治；但会与业务库同步互相覆盖，需先定权威源 |
| C6 | `build_v3_graph_templates()` 恢复成完整 15 类（或改为从快照文件加载） | 是 | 兜底更完整 |

**推荐**：短期 A5 + A5'（保命）；中期 B3（业务库为源，消除分叉）；长期再谈 C5。

**验收**：`SELECT COUNT(*) FROM kg_node_classes` ≥ 15；`SELECT COUNT(*) FROM knowledge_templates WHERE template_type='graph'` ≥ 15；空库启动后能选到「疾病」并抽出 `Disease` 节点。

---

## 9. 执行路线（按 成本/收益 排序）

| 阶段 | 动作 | 改码 | 击穿缓存 | 耗时 | 累计 R2 |
|---|---|---|---|---|---|
| **P0** | 上 C1（关系门禁修复）→ 点"重新抽取"（命中缓存，0 LLM） | 是（已写好） | 否 | 半天发版 + 秒级重算 | **77.3%**（实测） |
| **P1** | 人工补 4~23 条 `疾病→节点` 边（先补 4 条即可过线） | 否 | 否 | 1~2 小时 | **≥80%** |
| **P2** | A2（batch 2 / context 24000 / max_tokens 8192）+ A3（relmax 400）一次性重抽 | 否 | 是 | 重抽全量（98 页约 6~15 分钟/份） | 预计 85~90%（待实测） |
| **P3** | A4（提示词标签纪律）→ 减少 `direction_mismatch` | 否 | 是 | 随 P2 一起 | — |
| **P4** | B1（补第二合法端点组合，需 CDSS 签字） | 否（模板） | 是 | 评审 1~2 天 | — |
| **P5** | A5 + A5' + B3（模板治理：备份 / 快照 / 业务库为源） | 否 | 否 | 1 周 | 稳定性 |
| **P6** | C3 / C4 / 表格前置 / 覆盖率门禁 / 知识链路 item_key | 是 | — | 排期 | 天花板 |

> 关键取舍：**P0+P1 今天就能过 80%，且不花一分钱 LLM**。P2 是"把这个数变成可复现的常态"，需要一次全量重抽预算。

---

## 10. 验收看板

**每日（任务消息已有）**：`完成：nodes=N(active=A pending=P rejected=R) rels=M`

**三条 SQL**：

```sql
-- 1) 入图率（主 KPI）
SELECT COUNT(*) total, SUM(status='active') active, SUM(status='pending') pending,
       ROUND(1.0*SUM(status='active')/NULLIF(SUM(status IN ('active','pending')),0),3) r2
FROM kg_nodes;

-- 2) 关系死因
SELECT relation_type,
       SUM(status='active') ok,
       SUM(quality_flags LIKE '%direction_mismatch%') direction_bad,
       SUM(quality_flags LIKE '%endpoint_missing%') endpoint_missing,
       SUM(quality_flags LIKE '%no_relation_evidence%') no_evidence
FROM kg_relationships GROUP BY relation_type ORDER BY ok DESC;

-- 3) 零关系节点（补边清单）
SELECT label, name FROM kg_nodes n
WHERE n.status='pending'
  AND NOT EXISTS (SELECT 1 FROM kg_relationships r
                  WHERE r.start_node_name=n.name OR r.end_node_name=n.name)
ORDER BY label;
```

**抽样**：随机 50 条 active 边，人工判"是否成立"，错边率 ≤5% 才允许同步业务库。

---

---

## 附录：关键代码位置

| 主题 | 位置 |
|---|---|
| 抽取总入口 | `knowledge_center_service.py:1379` `extract_document` |
| 图谱链路（闭包+缓存+落库） | `:1644` `_extract_graph_with_llm`（闭包在 `:1652`） |
| 图谱抽取主流程 | `:3418` `_llm_extract_graph` |
| 实体识别 | `:3687` `_identify_graph_entities`（丢段 `:3780`、每段上限 `:3869`） |
| 候选打分 | `:4024` `_score_graph_candidates` |
| 同义归并 | `:3942` `_merge_synonym_entities` |
| 证据覆盖率 | `:4088` `_entity_evidence_coverage` |
| 关系候选生成/验证 | `:4123` / `:4223` |
| 批/单实体抽取 | `:4308` / `:4355`（证据 `top_k` 6 / 10） |
| 关系打分 | `:4494` `_graph_relation_quality` |
| 落库与状态 | `:4539` `_persist_graph`（关系门禁 `:4718`、节点状态 `:4859`、purge `:5068`） |
| 入图资格 | `:3052` `_graph_attached_ids`；根类 `:2921` |
| 节点质量分 | `:2967` `_graph_node_quality` |
| 类型闭包 | `:2763` `_expand_graph_template_closure`；类目录 `:2727` |
| 文档重建（表格前置） | `:5968` `_document_text`（`:5980`） |
| 知识链路 | `:1753` `_llm_extract_knowledge`；落库 `:3232`（门禁 `:3264`） |
| 证据拼装 | `evidence_retrieval_service_v2.py:160` `build_evidence_text`（`:184`） |
| 提示词 | `prompt_service.py:236` / `:287` / `:346` / `:383` |
| 同步只取 active | `business_sync_service.py:782,803` |
| 内置模板（现仅 2 个） | `templating/v3_graph_schema.py:144` `build_v3_graph_templates` |
| 默认配置 | `core/config.py:111-230` |
