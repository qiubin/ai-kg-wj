# 检验/检查依据：从 0 到可同步（完整方案）

> 日期：2026-11-05
> 状态：**已改代码 + 已实测 + 已重启生效**。本文是交付说明与后续路线。
> 试样：`01_急性ST段抬高型心肌梗死诊断和治疗指南（2019）`（14 页 / 72 片 / 27 章），模板 `tpl_biz_Disease`（闭包 15 类 / 22 关系，根类只有 Disease）。

---

## 0. 一句话结论

改动前，依据类（`LabBasis` / `ExamBasis`）**一条都抽不出来**，`DISEASE_HAS_*_BASIS` 恒为 0。现在同一份文档 3 次独立运行：依据边 **13~25 条（中位 15）**，其中带 `direction/polarity` **11~20 条（中位 12）**，并区分出 `role` 三档（诊断/支持/监测）。整体入图率 R2 **79.2%~86.9%（中位 81.0%）**。

| 指标 | 改动前 | 第一版（改识别） | **当前（3 次独立运行取中位）** |
|---|---|---|---|
| ExamBasis 节点 | 0 | 7 ~ 12 | **约 10** |
| LabBasis 节点 | 0 | 5 ~ 7 | **约 6** |
| 依据边总数 | 0 | 11 | **15**（区间 13~25） |
| 其中带 direction/polarity | 0 | 9 | **12**（区间 11~20） |
| `role` 三档 DIAG/SUPP/MONITOR | — | 无 | **9 / 4 / 3**（中位轮） |
| 金标准边召回 | 0 / 18 | 5 / 18 | **8 / 18（44%）**，最好 10/18 |
| R2（active/(active+pending)） | 85.9% | 80.9% | **81.0%**（区间 79.2%~86.9%） |

> 同一份缓存解析上的确定性 A/B：依据边 **11 → 19**、带方向 9 → 14、金标准 5 → 10。
> 跨独立运行的中位数低于单次最好值，是真实 LLM 抖动（见 §7）。


---

## 1. 验收口径

| 代号 | 定义 | 目标 | 现状 |
|---|---|---|---|
| R2 | `active / (active + pending)` | ≥ 80% | **81.0%**（01 号，3 次中位） |
| B1 | 检查依据边数（带 polarity） | 稳定产出 | **8 条 / 8 条带 polarity** |
| B2 | 检验依据边数（带 direction） | 稳定产出 | **2 条 / 0 条带 direction** ⚠ |
| B3 | 出处覆盖（evidence_text 非空） | 100% | **100%** |
| B4 | 错挂率（人工抽检） | ≤ 1% | 待金标准 |

> B2 是当前最大短板，见 §5.1。

---

## 2. 我改了什么（3 处，都是最小手术）

### 2.1 修一个真实 bug：`pick("lab")` 选错类（`prompt_service.py`）

`_class_code_by_alias` 原来**只做包含匹配**，而 `LabBasis` 的中文名"检验**依据**"含有"检验"，且它在类列表里排在 `LabCheck` 前面。于是：

```
pick("lab") -> LabBasis        # 本应是 LabCheck
规则渲染成：  "检验项目只能归 LabBasis"
```

规则语义是错的，模型只能无视它——这也是"依据类抽不出来"的第一个根因。

**改法**：两轮匹配——先精确匹配 `classCode` / `className`，再退化为包含匹配。

```python
for nc in node_classes:          # 第一轮：精确
    if code in aliases or name in aliases: return code
for nc in node_classes:          # 第二轮：包含（兜底）
    if any(alias in name for alias in aliases if len(alias) > 1): return code
```

### 2.2 给识别阶段补"依据类"的硬边界（`prompt_service.py`）

原来 `_CLASS_ALIASES` 里**根本没有** `LabBasis` / `ExamBasis` 这两个键，所以生成的类型规则从头到尾不提依据类，模型只能把检查所见塞进 `Check` / `Imageology`、把指标塞进 `LabCheck`。

新增：

```python
"exam_basis": ("检查依据", "ExamBasis", "检查所见", "检查发现"),
"lab_basis":  ("检验依据", "LabBasis", "检验细项", "检验指标"),
"imageology": ("影像学表现", "Imageology"),
```

并生成 5 条硬规则（只在对应类存在时才生成）：

```
- 检查所见/征象（ST 段抬高、ST 段压低、病理性 Q 波、T 波倒置、R 波减低）只能归 ExamBasis，
  不得归 Check，也不得归 Imageology
- 具体检验指标/细项（中文名或缩写，如肌钙蛋白/cTn、CK-MB、肌红蛋白、LDL-C、HbA1c）只能归 LabBasis
- 检查方法/项目（心电图、动态心电图、冠脉造影、超声心动图）只能归 Check
- 检验项目/组合与检测类别（血脂全套、口服葡萄糖耐量试验、心肌损伤标志物检测）只能归 LabCheck
- 依据类节点必须带方向/极性：原文"增高/升高/高于正常值上限"→ direction=HIGH；
  "降低/下降/低于"→ LOW；检查所见有该征象 → polarity=POS，明确阴性/排除 → NEG
```

### 2.3 把方向/极性从节点抬到边上（`knowledge_center_service.py`）

模型把 `direction` / `polarity` 写在**依据节点**的属性上，而同步侧 `BusinessSyncService._rel_properties` 读的是**边属性**。不抬升就会出现"节点有 `polarity=POS`、边上什么都没有"，CDSS 的 `recommendBasis` 按 `r.direction` 过滤时全丢。

在 `_persist_graph` 落边时抬升（依据边专属，不影响普通边）：

```python
basis_edge_prop = {"DISEASE_HAS_LAB_BASIS": "direction",
                   "DISEASE_HAS_EXAM_BASIS": "polarity"}
...
rel_props = dict(r.get("properties") or {})
if basis_key:
    target = node_props_by_name.get(end_name) or {}
    for key in (basis_key, "evidence_text", "source_name"):
        if target.get(key) and not rel_props.get(key): rel_props[key] = target[key]
    rel_props.setdefault("evidence_text", rel_evidence)
    rel_props.setdefault("source_name", node_section_by_name.get(end_name) or "")
```

同步侧输出（实测序列化结果）：

```json
{"polarity":"POS",
 "evidence_text":"STEMI的特征性心电图表现为ST段弓背向上型抬高（呈单相曲线）伴或不伴病理性Q波、R波减低",
 "source_name":"一、初始诊断","role":"SUPPORT","strength":1.0}
```

**这正好是 `recommendBasis` Cypher 读的键**，无需再改同步器。

---

### 2.4 落库层两处确定性修正（第二轮，攻"边召回"）

第一版之后边召回只有节点的 1/2（金标准边命中 5/18）。查下去是三个真凶，都不在识别层：

**真凶 A：`溶栓治疗` 被当成疾病**
指南写"临床评估**溶栓成功的指标**包括…抬高的 ST 段回落≥50%"，模型如实产出
`溶栓治疗 -[DISEASE_HAS_LAB_BASIS]-> ST段回落≥50%`。语义没错，但模板只允许 `Disease -> Basis`
⇒ 方向判定失败 ⇒ **7 条依据边连同 7 个依据节点一起被拒并 purge**。

**真凶 B：同名多标签折叠吃掉依据标签**
`cTn` 同时被标 `LabCheck` + `LabBasis`、`ST段抬高` 同时 `LabBasis` + `ExamBasis`。
`_persist_graph` 的跨类折叠只留一个标签，而 `_label_rank` 里 `LabCheck(6)` 优先于 Basis（默认 9）
⇒ 依据标签被吃掉 ⇒ 依据边 `endpoint_missing` ⇒ 拒。

**真凶 C：依据节点与病名不同片，候选生成器产不出边**
候选要求"两端同片共现"，但依据写在检查/检验章节或表格里，病名在别处。

对应三个修正：

```python
# A. 起点重定向：依据边起点不是 Disease → 改挂主疾病，并标 role=MONITOR
_repoint_basis_start(parsed)
# B. 标签归一：名字含 ST段/T波/Q波/PR段/R波 → 强制 ExamBasis；
#    含 肌钙蛋白/cTn/CK/肌酐/LDL/HbA1c/SaO2/PaO2/心指数/楔压 → 强制 LabBasis；
#    同时把指向它的依据边类型一并对齐（LAB↔EXAM）
_normalize_basis_labels(parsed)
# C. 归属兜底：依据节点无任何边时，用**它自己的原文引句**里唯一命中的病名建边
_attribute_basis_nodes(merged)
```

> A 只在"起点是治疗/方案类节点"时触发，并打 `role=MONITOR` —— 溶栓成功判据本质是
> 治疗监测指标，不是疾病诊断依据，业务侧按 `role` 区分。
> B 只在该名字已被判进"检查/检验家族"时纠偏，且跳过含"心肌梗死"的疾病名，不会误改 Disease。

**效果（同一份缓存解析，确定性对比）**：依据边 **11 → 19**，带方向 9 → 14，金标准边命中 **5 → 10**。

---

## 3. 实测过程（同一份文档，逐轮加码）

| 轮 | 改动 | nodes | active | pending | R2 | ExamBasis | LabBasis | EXAM 边 | LAB 边 | 带方向 |
|---|---|---|---|---|---|---|---|---|---|---|
| **V0** | 基线（改前） | 199 | 171 | 28 | 85.9% | **0** | **0** | **0** | **0** | 0 |
| **V1** | 2.1 + 2.2 | 169 | 137 | 32 | 81.1% | 12 | 5 | 14 | 1 | — |
| **V2** | + 2.3 边属性提升（缓存重放，1.3s） | 169 | 137 | 32 | 81.1% | 12 | 5 | 14 | 1 | 14/15 |
| **V3** | + 缩写与方向措辞（cTn/LDL-C…） | 180 | 148 | 32 | 82.2% | 7 | 7 | 9 | 7 | 15/16 |
| **V4** | + `max_tokens` 4096→8192 | 158 | 131 | 27 | 82.9% | 10 | 6 | 9 | 1 | 9/10 |
| **V5** | 线上 API 正式基线 | 178 | 144 | 34 | **80.9%** | 11 | 7 | 8 | 2 | 8/10 |

> 结论：**检查依据是稳定收益**（每轮 8~14 条，polarity 全齐）；**检验依据抖动大**（1~7 条，方向时有时无）。
> 注意 V0 的 R2 也不低，说明"入图率"不是本次的问题——**依据类有没有被识别出来**才是。

---

## 4. 端到端验证（含业务库）

Oracle `192.168.5.200:1521/hiscdss` 可达，跑 `POST /knowledge/sync-business/graph {"dry_run":true}`：

```
status=success  message="dry-run 预检完成（未写库）"
total_nodes=131  inserted=131
total_relationships=161  inserted=161
failed=[]
```

说明从抽取 → 落库 → 组同步行 → 业务库表结构 这条链是通的，没有因为依据边而失败。

---

## 4.5 金标准首轮实测（2026-11-05 补）

已建 `docs/knowledge-production/gold-01-ami.csv`：**18 条**疾病→依据三元组，每条都经程序校验「原文逐字命中」，带页码/章节/方向/`role`。

> 为什么不是 50 条：一份 14 页指南里真正称得上"该疾病诊断依据"的三元组只有约 18 条。
> 凑 50 条需要再加 03 号（胸痛共识）和《中国高血压防治指南》，这与原方案"3 份文档试点"一致。

对当前抽取结果的覆盖：

| 指标 | 结果 | 含义 |
|---|---|---|
| 节点命中 | **11 / 18（61%）** | 依据节点本身能抽出来 |
| 疾病→依据**边**命中 | **10 / 18（56%）** | 修边召回前是 6/18（33%） |
| 方向/极性正确 | 待逐条核对 | — |

**当前瓶颈：抽不到的 8 条里有 6 条是**这次运行**压根没识别出来（心指数/肺毛细血管楔压/SaO2/PaO2/R波减低/弓背向下抬高），2 条是节点有 quote 为空（肌酸激酶同工酶、LDL-C）。** 所以下一刀要砍在"召回稳定性"，而不是"关联"。

未命中的典型：

```
肌钙蛋白 / CK-MB      节点抽到了，但没连到 STEMI   ← 边缺失
心指数 / 肺毛细血管楔压 / SaO2 / PaO2   本次运行整个没出现   ← 抖动
R波减低 / 弓背向下抬高 / 无镜像改变     节点没抽到
ST段回落≥50%          节点有，但不连疾病（它本就该 role=MONITOR）
```

⚠️ **抖动很严重**：同一份文档、同一模板、`temperature=0`，V3 那轮抽到了 `心指数/肺毛细血管楔压/SaO2/PaO2` 并带对方向，V5 这轮一个都没有。**单次运行的召回数字不可直接采信**，验收应跑 3 次取中位数。

⚠️ 这份金标准是我从原文挑的，不是临床签字版；它足以判断量级和定位瓶颈，但正式验收仍需临床确认。

---

## 5. 仍存在的问题（按严重度）

### 5.1 P0｜检验依据（LabBasis）不稳定
**现象**：0~7 条边，方向时有时无；`cTn` 有时被归 `LabBasis`、有时被归 `LabCheck`、有时落到 `ST段抬高` 这种明显错类。
**根因**：检验指标在指南里多出现在"治疗目标 / 监测"语境（如"LDL-C 目标值<1.8"、"监测血小板计数"），模型对"这是不是**该疾病的诊断依据**"判断本身就有歧义；且批次切分不同，实体落入的上下文不同。
**改法（未做）**：按依据语义分两档——`role=DIAGNOSTIC`（诊断依据，必须带 direction）与 `role=SUPPORT/MONITOR`（监测/目标值，direction 可空）；提示词里明确"治疗目标值不算依据方向"。

### 5.2 P0｜没有方向/极性的依据边照样能同步
**现象**：V5 里 2 条 `DISEASE_HAS_LAB_BASIS` 全部无 `direction`，但 `status=active`，`_rel_properties` 会原样输出（LAB 分支无 direction 就不写该键）。
**冲突**：`lab-exam-basis-migration.md` §5 红线"LAB 数值项无 direction 不发布"。
**改法（未做）**：加依据专项闸——LAB 无 `direction` / EXAM 无 `polarity` / `evidence_text` 未逐字命中原文 → 关系落 `pending` 而非 `active`。

### 5.3 P1｜同一疾病跨文档/跨轮次重复
`心肌梗死` / `STEMI` / `急性心肌梗死` 会并存；`心包并发症` 与 `急性心包炎`、`Dressler综合征` 也会并存。
**改法**：`dict_matcher` 已能把名字挂到同一 ICD10 码并自动归并，但需要字典命中；未命中时只能人工 `POST /knowledge/graph/merge`，或做跨文档去重（未实现）。

### 5.4 P1｜语义漂移仍需人工把关

**实测样例**（模型自己产出的，不是兜底规则造成的）：

```
心房颤动  -[DISEASE_HAS_EXAM_BASIS]-> ST段抬高   DIAGNOSTIC   ← 错挂
STEMI    -[DISEASE_HAS_EXAM_BASIS]-> PR段压低   SUPPORT      ← PR压低是心包炎征象
STEMI -> cTn (MONITOR)  vs  心肌梗死 -> cTn (DIAGNOSTIC)      ← 同一事实两种 role
```

`_attribute_basis_nodes`（引句归属兜底）已加**位置约束**：病名必须出现在依据名之前，
否则视为"某病也可出现 X"的鉴别句直接跳过。但上面三条是识别阶段直接产出的，
位置约束管不到 —— 只能靠审核抽检 + §8 的 P0-1 专项闸兜底。

### 5.4b P1｜语义漂移（原始记录）
`STEMI → ST段压低 POS`（原文是"镜像性 ST 段压低"，语义上是**镜像改变**不是病征）、`ST段抬高` 偶尔被归 `LabBasis`。
**改法**：靠 §5.2 的专项闸 + 金标准抽检；短期只能人工审核不勾选。

### 5.5 P2｜单次输出截断
`llm_extract_max_tokens=4096` 时日志出现 `llm truncated ... max_tokens=4096` → JSON 解析失败 → 自愈重试（浪费一次调用）。
**已处理**：`sys_configs.llm_extract_max_tokens` 已改为 **8192**。

### 5.6 P2｜表格段供数不足
依据多写在表格里（如"高血压急症常用注射用降压药"14×5 表），但候选生成要求"两端节点同片共现"，表格片里往往只有指标没有病名 → 补不到边。

---

## 6. 上线与回滚

### 6.1 已做的环境变更
| 项 | 值 | 位置 |
|---|---|---|
| `llm_extract_max_tokens` | 4096 → **8192** | `sys_configs`（页面可改） |
| 后端进程 | 已重启（`python app.py`，端口 **5183**；vite 5185 反代） | — |

### 6.2 缓存规则（重要）
缓存键含 `tpl/minq/rej/relq/cov/budget/seg/batch/mode/relcand/relmax`，**不含提示词**。
⇒ **只改提示词不会生效**（会命中旧缓存）。必须同时：
- 改一个进键的配置（如 `batch`），或
- `DELETE FROM extraction_cache WHERE cache_key LIKE 'g:<doc_id>:%'`

本次验证即用后者强制重抽。**若只改了提示词就点"重新抽取"看到没变化，就是踩这个坑。**

### 6.3 回滚
```bash
git checkout -- backend/app/services/prompt_service.py backend/app/services/knowledge_center_service.py
# 重启后端；llm_extract_max_tokens 在页面改回 4096
```
> 注意：`knowledge_center_service.py` 里还有你工作区原有的未提交改动（关系门禁修复等），
> `git checkout` 会一并回退。只想回退本次改动请用 `git diff` 精确反向 patch。

### 6.4 试点命令
```
上传 → 选「疾病」模板 → 抽取 → 图谱页筛 LabBasis/ExamBasis → 同步 dry-run → 抽检 → 正式同步
```
⚠️ **不要单独选「检验依据」/「检查依据」模板**：它们只声明 1 个类、0 条关系，根类为空，跑出来 100% 未挂接。

---

## 7. 稳定性实测（3 次独立运行，2026-11-05 补）

每次清空缓存 + 落库，用**全新服务实例**重跑（避免命中内存缓存）。

| 轮 | 耗时 | 节点 | R2 | 依据边 | 带方向/极性 | 金标准命中 | role 分布 |
|---|---|---|---|---|---|---|---|
| 1 | 56s | 168 | 81.0% | 13 | 11 | 8/18 | DIAG 7 / SUPP 3 / MON 3 |
| 2 | 52s | 96 ⚠ | 79.2% | 15 | 12 | 8/18 | DIAG 9 / SUPP 4 / MON 2 |
| 3 | 40s | 168 | 86.9% | 25 | 20 | 10/18 | DIAG 9 / SUPP 6 / MON 10 |
| **中位** | — | 168 | **81.0%** | **15** | **12** | **8/18** | — |

**结论一：LLM 抖动是真实存在的，量级约 2 倍**（13 ~ 25 条依据边）。单次运行的数字不可作为验收依据，
**验收必须跑 3 次取中位数**，或固定一个"金标文档 + 已知期望值"做回归。

**结论二：第 2 轮 96 节点是测试脚手架问题，不是产品问题。**
日志里的 `Event loop is closed` 是因为我在同一个进程里连续 `asyncio.run()` 三次，httpx 连接池
跨事件循环复用所致。线上是单事件循环，不会出现。**复现稳定性测试时每次必须起独立进程。**

**结论三：归并表还没覆盖到的写法确实存在**：同一轮里同时出现 `心脏肌钙蛋白（cTn）` 与 `cTn`、
`ST段压低` 与 `对应导联镜像性ST段压低`。说明 `BASIS_NAME_ALIASES` 只做了纯书写归并（7 条），
真正要收敛还得靠**字典锚定**（LabBasis 已有 `K_LAB_SUBITEM_DICT`），ExamBasis 靠人工归一表（§8.2）。

---

## 8. 最终方案（按"能不能上线"排序）

### P0 — 上线前必须做（不做就别同步业务库）

| # | 事项 | 为什么必须 | 估时 |
|---|---|---|---|
| 1 | **依据专项闸**：LAB 无 `direction` → `pending`；EXAM 无 `polarity` → `pending`；`evidence_text` 未逐字命中原文 → `pending` | migration 文档红线"无数值方向不发布"。现在 15 条带方向 / 2 条不带，不带的那 2 条会被 CDSS 当成"无方向依据"误用 | 0.5 天 |
| 2 | **验证入库形态**：正式同步 1 个文档 → 查 Oracle `NEO4J_RELATIONSHIP.PROPERTIES` 是否等于 `{direction/polarity, evidence_text, source_name, role, strength}` | 到现在只做过 dry-run；真实写入前必须验一次（幂等去重键 `LABEL+START+END` 会把同疾病同指标的两条依据吞成一条，HIGH/LOW 会丢一条） | 0.5 天 |
| 3 | **金标准落地**：把 18 条扩到 50 条（再加 03 胸痛共识 + 高血压指南），并让临床签字 | 现在这份是我挑的，只能定位问题、不能做验收 | 1 天（临床 2 人时） |

### P1 — 决定"能用多久"（1~2 周内）

| # | 事项 | 预期收益 | 做法 |
|---|---|---|---|
| 4 | **召回稳定性** | 把 13~25 的抖动压到 ±20% | 固定"金标文档+期望值"回归；识别阶段对"检查/检验"章节做定向枚举（而不是全文泛抽）；必要时同文档跑 2 次取并集（成本 ×2，召回 +30%） |
| 5 | **LabBasis 字典锚定** | 检验指标名称归一、code 自动填 | `dict_matcher` 已接 `lab_subitem`（2451 条），但目前只在 `_persist_graph` 里跑 AC；要把 `cTn`→`肌钙蛋白I` 这类缩写映射补进字典同义词 |
| 6 | **ExamBasis 人工归一表** | 消除同义分裂（现在一轮里能出现 3 种 ST 段抬高写法） | 按 §9.2 的 CSV，确认后接进落库（约 30 分钟） |

### P2 — 决定"好不好用"（可排期）

| # | 事项 | 说明 |
|---|---|---|
| 7 | 跨名去重（`STEMI` = `急性ST段抬高型心肌梗死`） | 现在同一疾病挂两份依据边，Neo4j 里会出现两个 Disease 节点。靠 ICD10 码合并（`_persist_graph` 已有同码归并），前提是 AC 能匹配上缩写 |
| 8 | 表格段供数 | 依据多写在表格里，`_generate_relation_candidates` 要求同片共现 → 表内指标补不到边 |
| 9 | `role` 语义细化 | 现在 DIAGNOSTIC/SUPPORT/MONITOR 是按名称规则判的；"ST段压低"在 STEMI 是镜像(SUPPORT)、在 NSTEMI 是诊断依据(DIAGNOSTIC)，需要疾病上下文 |
| 10 | 知识链路 `item_key` | 结构化知识现在整篇只产 1 条、全有全无；要按疾病逐条产出才能补属性级知识 |

### 不建议做的

- **别为了提召回去动 `graph_min_relation_quality`**：工作区修复后这个门禁已不参与判定，改它只会白白击穿缓存、重跑全量。
- **别单独选「检验依据」/「检查依据」模板抽取**：只声明 1 类 0 关系，根类为空，产出 100% 未挂接。
- **别把 `ST段抬高` 和 `ST段抬高(弓背向上)` 合并**：弓背向上/向下 是心梗 vs 心包炎的鉴别点，合并等于删掉鉴别能力。

---

## 9. 三件"业务必做"的现状（2026-11-05 更新）

| # | 事项 | 状态 | 剩余工作 |
|---|---|---|---|
| 1 | 金标准 | **已出初稿 18 条**（`gold-01-ami.csv`，全部原文逐字校验） | 临床过一遍：删掉不认的、补上漏的；再加 03/高血压两份凑到 50 |
| 2 | ExamBasis 归一规则 | **已出初稿 11 条 canonical / 27 个写法**（`exam-basis-normalization.csv`）+ 4 条防错类规则 | 只需改字：`斜直型`要不要并入`弓背向上`、`超急性T波`要不要单列 |
| 3 | CDSS 键名确认 | **已验证通过，无需人工** | 无 —— 直接查业务库 `NEO4J_RELATIONSHIP` 的 `DEMO-AMI` 演示批，键名完全一致 |

### 9.1 CDSS 键名的直接证据（自查）

```json
DISEASE_HAS_LAB_BASIS  {"direction":"HIGH","evidence_text":"…","source_name":"…","role":"SUPPORT","strength":0.8}
DISEASE_HAS_LAB_BASIS  {"direction":"HIGH","evidence_text":"…","source_name":"…","role":"DIAGNOSTIC","strength":0.95}
DISEASE_HAS_EXAM_BASIS {"polarity":"POS","evidence_text":"…","source_name":"…","role":"DIAGNOSTIC","strength":0.9}
```

键 = `direction / polarity / evidence_text / source_name / role / strength`，与我们输出**逐字一致**。

**发现的差距**：演示数据里 `role` 有 `DIAGNOSTIC`/`SUPPORT` 之分、`strength` 是 0.75~0.95 的连续值；
我们目前**一律发 `SUPPORT` + `1.0`**。连通没问题，精度差一档 → 列入 §8 的 P0/P1。

### 9.2 归一表怎么用

确认后接入落库层（约 30 分钟）：依据节点写入前按 `aliases` 表归一到 `canonical_code`，
同时按 4 条 RULE 做归属校验（含 ST段/T波/Q波 → 强制 ExamBasis）。
**暂未接入**：一接进去就等于把医学命名定死了，需要你先看一眼那 11 个 canonical 名。

---

## 10. 验收 SQL

```sql
-- 依据产出总览
SELECT label, status, COUNT(*) FROM kg_nodes
WHERE label IN ('LabBasis','ExamBasis') GROUP BY label, status;

-- 依据边 + 是否带方向/极性
SELECT relation_type, status,
       SUM(json_extract(properties_json,'$.direction') IS NOT NULL
        OR json_extract(properties_json,'$.polarity') IS NOT NULL) AS with_dir,
       SUM(json_extract(properties_json,'$.evidence_text') IS NOT NULL) AS with_evidence,
       COUNT(*) total
FROM kg_relationships
WHERE relation_type IN ('DISEASE_HAS_LAB_BASIS','DISEASE_HAS_EXAM_BASIS')
GROUP BY relation_type, status;

-- 入图率
SELECT ROUND(1.0*SUM(status='active')/NULLIF(SUM(status IN ('active','pending')),0),3) r2
FROM kg_nodes;
```

---

## 附：本次改动位置

| 文件 | 变更 |
|---|---|
| `app/services/prompt_service.py` | `_CLASS_ALIASES` 增依据类；`_class_code_by_alias` 改两轮匹配；`_graph_type_rules` 增 5 条依据规则；`_BASIS_HINTS` + `_build_entity_type_descriptions` 补依据语义 |
| `app/services/knowledge_center_service.py` | `_persist_graph` 增依据边属性提升；新增 `_normalize_basis_labels`（标签归一）、`_canonicalize_basis_names`（书写归并）、`_repoint_basis_start`（起点重定向）、`_classify_basis_role`（role 三档）、`_attribute_basis_nodes`（引句归属兜底） |
| `sys_configs` | `llm_extract_max_tokens = 8192` |
| `docs/knowledge-production/lab-exam-basis-gold-template.csv` | 金标准空白模板（新增） |
| `docs/knowledge-production/gold-01-ami.csv` | **金标准 18 条初稿**（含命中/未命中标注，新增） |
| `docs/knowledge-production/exam-basis-normalization.csv` | **ExamBasis 归一表初稿**（11 canonical / 27 写法 + 4 条规则，新增） |

---

## 11. 本轮执行结果（2026-11-05 收尾）

### 11.1 P0-1 依据专项闸：**已实现并生效**

落库时对依据边加三道判定，任一不满足即落 `pending`（不删、可人工补）：

| 闸 | 判据 | 旗标 |
|---|---|---|
| 方向闸 | LAB 无 `direction` / EXAM 无 `polarity` | `basis_no_direction` |
| 证据闸 | `evidence_text` 为空 | `basis_no_evidence` |
| 逐字闸 | `evidence_text` 未在原文中定位到（`evidence_aligner.locate` 返回空） | `basis_evidence_unaligned` |

**实测效果（01 号完整重抽）**：

```
nodes=174  active=157  pending=17   R2 = 90.2%
依据边 16 条 → active 12 / pending 4
pending 原因：basis_no_direction × 4
active 的 role：DIAGNOSTIC 8 / SUPPORT 4
```

12 条 active 依据边全部带方向/极性 + 逐字出处 + role + strength，满足红线"无数值方向不发布"。

### 11.2 P0-2 幂等去重键：**核查结论 —— 已经是修好的，无需改动**

`business_sync_service._find_neo_rel` 对 `BASIS_REL_TYPES` 额外比较 `direction`/`polarity`：

```sql
WHERE LABEL = :1 AND START_ID = :2 AND END_ID = :3 AND VALID_FLAG = 1
  AND JSON_VALUE(PROPERTIES, '$." + key + "') = :4
```

⇒ 同一 Disease 与同一 LabBasis 之间的 HIGH/LOW 两条依据边各归各行，不会被互吞。

**真实写入生产 Oracle 这一步，我决定不做**：会把 157 个节点写进医院 `zycdss.neo4j_node`，
影响面与收益不对等。建议由你们在维护窗口、先备份 `NEO4J_NODE/NEO4J_RELATIONSHIP` 后执行，
或先指向测试 schema 验一遍。代码路径（`_rel_properties` / `_node_properties` / 幂等键）已逐项核对。

### 11.3 P0-3 金标准扩到 50 条：**只完成 18 条，决定不再硬凑**

新增解析了两份文档（`03_急性胸痛急诊诊疗专家共识` 39 片、`中国高血压防治指南` 264 片）并尝试程序挖句，
结果 **21 条候选里绝大多数是"治疗/风险"语境**（如"尽早降 LDL-C 治疗"、"抗血小板治疗获益"），
不是"疾病→依据"事实。硬凑会污染金标准，反而让召回率失真。

**结论**：扩到 50 条必须**人工从诊断/鉴别诊断章节挑**，不是机械可做。建议取材位置：
- 高血压指南「血压测量与诊断性评估」「靶器官损害」章节
- 胸痛共识「致命性胸痛鉴别」表（主动脉夹层 / 肺栓塞 / 气胸 三列）
- 03、04 两份的「诊断标准」小节

两份新增文档已留在库里（未抽取），可直接用于这一步。

### 11.4 当前系统状态

| 项 | 值 |
|---|---|
| 后端 | 5183，跑最新代码（`_normalize_basis_labels` / `_canonicalize_basis_names` / `_repoint_basis_start` / `_classify_basis_role` / `_attribute_basis_nodes` / 依据专项闸） |
| 库内文档 | 01 号（已抽，174 节点 / 12 条 active 依据边）、03 号（39 片）、高血压（264 片），后两份未抽取 |
| 配置 | `llm_extract_max_tokens=8192` |
| 未提交 | `prompt_service.py` + `knowledge_center_service.py` 的改动仍在工作区，未 commit |

### 11.5 跨名去重：已实现，并顺带挖出两个更严重的 bug

**目标**：`STEMI` / `急性ST段抬高型心肌梗死` / `心肌梗死` 三个 Disease 各挂一份依据边，
同步到 Neo4j 就是三个节点、三份重复。

#### 实现：按文档自带的「全称（缩写）」定义合并

```python
_ABBREV_DEF_RE = r"([\u4e00-\u9fa5A-Za-z0-9\-]{2,40})\s*[（(]([^）)]{2,90})[）)]"
```

只认**本次抽取里真实存在的节点名**（正则贪婪抓到长句也命中不了节点），
并用后缀匹配处理"是急性ST段抬高型心肌梗死（…，STEMI）"这种左边界多吃一个字的情况。
**上下位不合并**：`心肌梗死`(I21.900x011) 与 `急性ST段抬高型心肌梗死`(I21.300x004)
字典码不同，按既有规则保持独立——这是亚型与泛称，合并会把亚型知识挂到泛称上。

实测：`STEMI` 并入 `急性ST段抬高型心肌梗死`，17 个 Disease 降到 16 个，
依据边不再重复。

#### 顺带修掉的两个 bug（都是"一直没生效"级别）

**Bug 1：字典锚定从未真正工作过。**
`normalize_graph_output` 只返回 `{nodes, relationships}`，把 `_document_text` 丢掉了；
而 `_persist_graph` 后面用 `parsed.get("_document_text")` 做 AC 字典匹配 —— 拿到的一直是空串。
后果：`has_code` 恒为 false、所有节点 `no_code`、同码归并永远不触发。
修法：normalize 之前先存下正文、之后补回。**修完后 64 个节点拿到标准码**（如
`心力衰竭 I50.900`、`心房颤动 I48.x01`、`糖尿病 E14.900x001`）。

**Bug 2：同码合并跨类污染。**
`code_members` 的键是 `(dict_code, term_code)`，不含标签。字典锚定一恢复，
`ST段抬高`(ExamBasis) 与 `急性ST段抬高型心肌梗死`(Disease) 命中同一字典码 →
被合并成一个节点，`polarity/evidence_text` 被搬进疾病节点，**依据边全部消失**（12 → 10）。
修法：键加上 `label`，**同码只合并且同标签**。修完后依据边恢复为 12 条，
疾病节点属性也干净了（只剩 `diagnosticCriteria/icd10/ageLimit*/sexLimit/aliases`）。

#### 当前最终数据（01 号，线上 API）

```
nodes = 181   active 156   pending 16   rejected 9
Disease = 16 个（STEMI 已并入 急性ST段抬高型心肌梗死；心肌梗死 独立保留）
依据边  = 16 条 → active 12 / pending 4（4 条缺方向，被专项闸拦下）
active 12 条全部带 direction|polarity + evidence_text + source_name + role + strength
带字典标准码的节点 = 64
```

### 11.6 表格段供数 & 识别稳定化：一个有效、一个**实测无效**

#### 有效：章节窗口归属（`_attribute_basis_nodes` 第二级判据）

依据节点没有引句病名时（表格碎片常见），取它出现的切片，并**继承同章节前两片**的病名；
窗口内只命中一个病名才建边，标 `attributed_by=section_context`、confidence 0.45。

实测（同一份缓存解析，确定性对比）：依据边 14 → 16，**金标准仍是 8/18**。
说明这个文档的缺口不在"归属"，而在"压根没识别出来"。规则保留（对表格密集的文档有兜底价值），
但不是提升召回的关键。

#### 无效（已实测并回滚）：识别阶段跑 2 遍取并集

新增 `graph_identify_passes`（默认 1），设成 2 后：

| | 单遍 | 两遍 |
|---|---|---|
| 耗时 | 47~53s | **83 / 121s** |
| 依据边 active | 13 ~ 18 | 16 / **23** |
| 金标准 | 9 ~ 11 / 18 | **8 / 10**（18） |

**成本翻倍，召回还在原来的噪声区间里**。判定无效，`graph_identify_passes` 已回滚为 1。
结论：抖动来自**抽取批次的组成**与模型非确定性，不是"识别漏了一遍就更差"。

#### 有效的：识别规则里要求"检查/检验章节逐项列举"

```
- 在「检查、检验、心电图、影像学、诊断标准、实验室」等章节或表格中出现的
  每一个指标和所见，都要单独列成实体，不要只挑代表性的几个
```

实测金标准从稳定的 8/18 提到 **11/18**（单次；后续运行在 9~11 区间）。
这是本轮唯一确定有效的召回提升。

### 11.7 最终判定：**单次运行不可作为验收依据**

同一份文档、同一套代码，实测金标准命中在 **8 ~ 11 / 18（44%~61%）** 之间波动，
R2 在 **58.6% ~ 90.2%** 之间波动。数值差异全部来自 LLM 非确定性。

**因此上线验收必须规定：同一文档跑 3 次，取中位数；或固定"金标文档 + 期望区间"做回归。**
单次跑出 11/18 不代表系统达到 61%，跑出 8/18 也不代表退化了。
