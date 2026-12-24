# 检验/检查依据（LabBasis / ExamBasis）图谱改造——knowledge 侧改动清单

> 日期：2026-11-04
> 依据：`zoe-cdss/docs/20261103-图谱单源最终方案.md`、`20261103-知识抽取-检验检查方案.md`、`20261103-患者MT与图谱码域贯通方案.md`，以及其后演进的落地事实（`zoe-cdss/docs/sql/20261103-02~05`、CDSS 侧已合入代码）。
> 性质：**改动清单**（改哪些文件、改成什么、怎么验收），不是方案讨论。
> ⚠️ **上游方案文档已过期**：三份 20261103 方案的 §2 仍写"依据属性在节点上、关系不挂属性"，而最终落地（SQL `20261103-04` + CDSS `recommendBasis` Cypher）是**边属性模型**——节点纯概念（只有 `code/name`），`direction|polarity/evidence_text/source_name/role/strength` 全在依据边 `PROPERTIES` 上。**实现一律以本文契约为准**；三份方案需另行修订，不要照抄。

---

## 0. 不可违背的契约（CDSS 侧已落地，knowledge 必须对齐）

以下均为已核实的事实，改动必须产出一致的数据形态：

### 0.1 图谱查询（`zoe-cdss-assistance/.../neo-mapper/Neo4jRecommendMapper.xml:110-134` `recommendBasis`）

```cypher
MATCH (d:Disease)-[r:DISEASE_HAS_LAB_BASIS]->(b:LabBasis {code: f.code})
WHERE r.direction IS NULL OR r.direction = '' OR r.direction = f.dir
RETURN d.dictId AS dictId, d.name AS diseaseName, 'LAB' AS kind,
       b.code AS code, b.name AS name, r.direction AS dir,
       r.evidence_text AS evidenceText, r.source_name AS sourceName,
       r.role AS role, r.strength AS strength, id(r) AS basisRef
-- EXAM 分支同构：DISEASE_HAS_EXAM_BASIS / ExamBasis，WHERE coalesce(r.polarity,'POS')='POS'（P0 查询侧全 POS）
```

由此固定：

| 契约项 | 值 | 证据 |
|---|---|---|
| 边类型（Neo4j 关系标签） | **`DISEASE_HAS_LAB_BASIS` / `DISEASE_HAS_EXAM_BASIS`**（全大写，与 `HAS_SYMPTOM`/`RECOMMEND_LAB_CHECK` 同风格） | SQL `20261103-03`（改名）、`20261103-04/05`、Cypher |
| 依据节点 | 纯概念：**只有 `code/name`**，不带方向/证据属性 | SQL `20261103-04` §1（"取代 02/03 的节点属性写法"） |
| 边属性（平铺字符串键） | `direction`（LAB：HIGH/LOW/POS/NEG）、`polarity`（EXAM：POS/NEG）、`evidence_text`、`source_name`、`role`（DIAGNOSTIC/SUPPORT/MONITOR，默认 SUPPORT）、`strength`（0–1，默认 1.0） | SQL `20261103-04` §2 |
| `LabBasis.code` | = `K_LAB_SUBITEM_DICT.CODE`（患者 LIS 归一同域） | 方案附录 A.4、`PatientLabExamLoader.java:27,197-201` |
| `ExamBasis.code` | = 归一后的所见名（小写，如 `st段抬高`），自写无外部字典 | 方案已决策"不引入 K_EXAM_OBSERVATION_DICT" |
| `Disease` 的 `DICT_ID` | 非空且为 ICD10 字典 ID（`K_ICD10_DICT` 主键域）；Neo4j 展平为 `dictId`，融合按它合并 | SQL `20261103-04` §3.3、`recommendBasis` 返回 `d.dictId` |
| NLP 检查所见词表 | 从 `NEO4J_NODE(LABEL='ExamBasis')` 的 code/name + `K_DICT_MAPPING_WORDS(DICT_TYPE='EXAM_BASIS', TYPE=SYNONYM_WORDS)` 装配 | `TermCenterRuntimeService.java:699-711`、`ConceptLookupMapper.java:40-66` |

### 0.2 边属性如何进 Neo4j

CDSS 同步器 `Neo4jMapper.xml:95 insertRelationship`：`MERGE (n1)-[r:\`${label}\` {<PROPERTIES 平铺>}]->(n2)`——Oracle `NEO4J_RELATIONSHIP.LABEL` 原样成为 Neo4j 关系标签，`PROPERTIES` JSON 的每个键平铺为关系属性。注意 `source` 键被特殊字符串拼接（`'${attr}'`），**边属性键用 `source_name`，不用 `source`**；也不要传嵌套对象。

---

## 1. 现状与差距总表

| # | 差距 | 位置 | 严重度 |
|---|---|---|---|
| G1 | 模板仍是旧概念节点 `LabSubitem`/`ExamObservation` + 旧关系 `has_lab_subitem`/`has_exam_observation`，且 `ExamObservation` 挂了红线表 `K_EXAM_OBSERVATION_DICT` | `app/templating/v3_graph_schema.py:161-162,480,487-499,516,523-537` | 高 |
| G2 | 同步器把 `relation_type` 原样写进 `NEO4J_RELATIONSHIP.LABEL`；模板小写 ⇒ Neo4j 边标签小写 ⇒ **CDSS 大写 Cypher 永远 join 不上** | `app/services/business_sync_service.py:1097,1117,1129` | 高 |
| G3 | `_insert_neo_node`/`_update_neo_node` 不写 `DICT_ID/DICT_NAME` ⇒ `d.dictId` 为空、融合合并失败 | `app/services/business_sync_service.py:1031-1053` | 高 |
| G4 | `_rel_properties` 只输出嵌套 `source`/`evidence` 对象，不是边属性契约的平铺键 | `app/services/business_sync_service.py:1055-1090` | 高 |
| G5 | `dict_identity.py` 把 `Disease` 映射到 `K_DISEASE_DICT(2)`，与"DICT_ID 必须 ICD10 域"冲突；无 `LabBasis` 身份 | `app/services/dict_identity.py:29-38` | 高 |
| G6 | 抽取链路不产依据边属性：identify/抽取 prompt 的 relationships 只有 `start/type/end`，关系验证 prompt 只 confirm/deny；`kg_relationships.properties_json` 恒空 | `app/services/prompt_service.py:49-50,376-407`、`knowledge_center_service.py:4587-4610` | 高（P0 主体） |
| G7 | 字典镜像无 `K_LAB_SUBITEM_DICT`，`category_to_label` 无 `lab_subitem` ⇒ LabBasis 节点无法 AC 锚定标准码 | `app/api/dict.py:41-49`、`app/services/dict_matcher.py:85-93` | 高 |
| G8 | 术语归一映射（label/关系别名/中文名）三处残留旧模型 | `knowledge_center_service.py:111-120,278-281,301-307,393-399`、`business_sync_service.py:71-77` | 中 |
| G9 | 已播种数据残留：本地 sqlite `kg_node_classes`（46 类，含 `ExamObservation`/`LabSubitem`）、`knowledge_templates`、以及业务库 `NEO4J_NODE_CLASS` 的 `tpl_biz_*` 类定义 | `data/sqlite/zoe_cdss_knowledge.db`、Oracle | 中 |
| G10 | 质量闸无依据专项闸（码域/方向/极性/证据逐字） | `knowledge_center_service.py` `_graph_node_quality` 一带 | 高（P0 主体） |

本地环境事实：`kg_nodes`/`kg_relationships` 当前为 0 行（无存量节点迁移负担）；业务库依据数据只有 SQL-04/05 的 AMI 演示批（`REMARK='DEMO-AMI-20261103*'`，边属性模型，已对齐）。

---

## 2. 改动清单（按文件）

### 2.1 `app/templating/v3_graph_schema.py` —— 模型替换（G1）

1. **疾病模板关系**（`:161-162`）：

   ```python
   # 旧
   make_rel("has_exam_observation", "疾病有检查发现", "Disease", "ExamObservation", 12),
   make_rel("has_lab_subitem", "疾病有检验细项", "Disease", "LabSubitem", 13),
   # 新（relationCode 直接定义为大写终态，见 2.3 G2 说明）
   make_rel("DISEASE_HAS_EXAM_BASIS", "疾病有检查依据", "Disease", "ExamBasis", 12),
   make_rel("DISEASE_HAS_LAB_BASIS", "疾病有检验依据", "Disease", "LabBasis", 13),
   ```

2. **`tpl_v3_exam_observation`（`:486-501`）→ `tpl_v3_exam_basis`**：
   - `classCode: "ExamBasis"`、`className: "检查依据"`；
   - 属性只保留 `get_universal_properties()`（code/name 在其中）；**删掉** `get_standard_dict_properties("K_EXAM_OBSERVATION_DICT", ...)`——该表是方案红线，不得出现；
   - 模板内关系删 `has_alias`→MedicalTermAlias 可保留（别名走 `K_DICT_MAPPING_WORDS` 投影，图谱侧不再建别名节点的话一并删，二选一，建议删）。

3. **`tpl_v3_lab_subitem`（`:522-539`）→ `tpl_v3_lab_basis`**：
   - `classCode: "LabBasis"`、`className: "检验依据"`；
   - 属性：`get_universal_properties()` + `get_standard_dict_properties("K_LAB_SUBITEM_DICT", 11)`（锚定来源表，运行时 PROPERTIES 仍只要求 code/name）；
   - 删 `uses_lab_sample`/`has_alias` 出边（P0 无消费方）。

4. **`ExamItem` 模板（`:480`）**：删 `exam_item_has_observation`（"检查项目产生检查发现"）——依据直接挂 Disease，不经项目；**`LabItem` 模板（`:516`）**：`lab_item_has_subitem` 的 target 改为 `LabBasis`（"检验项目包含检验子项"语义仍成立，供下钻展示，不参与依据评分）。

5. 抽取提示词自动跟随：`schema_compiler.py:116` 从模板 relationCode 生成关系类型约束，`prompt_service.py:53` 本就要求"必须使用括号内英文编码"——模板改大写后，LLM 输出与 `normalize_type` 归一自然落在大写码上。

### 2.2 `app/services/dict_identity.py` —— 字典身份（G5）

```python
   "LabBasis": DictIdentity("KNOWLEDGE_LAB_SUBITEM", "K_LAB_SUBITEM_DICT", "检验项目指标", "14"),
```

- `ExamBasis` **不加**身份（无外部字典，code 自写，不参与锚定查重）；
- `Disease → K_DISEASE_DICT(2)` 的处置见 2.4：DICT_ID 取 ICD10 域，与该映射的冲突在那一步解决（锚定优先用 ICD10 码）。
- `_LABEL_ALIASES` 增加 `"检验依据": "LabBasis"`、`"检查依据": "ExamBasis"`。

### 2.3 `app/services/business_sync_service.py` —— 同步契约（G2/G3/G4）

1. **边 LABEL 对齐（G2）**：`_insert_neo_rel`/`_update_neo_rel`/`_find_neo_rel` 用 `rel["relation_type"]` 原样写/查 `LABEL`。不在同步器做大小写转换（会污染既有小写边语义），**靠模板层定义大写码**（2.1）+ 归一层别名收口（2.5）。同步侧只加一道断言：依据类关系写入前校验 `relation_type in {"DISEASE_HAS_LAB_BASIS","DISEASE_HAS_EXAM_BASIS"}`（由关系端点 label 推断"依据类"），小写形态直接 failed 并提示。
   同时**收紧 `_find_neo_rel` 去重键**：现为 `LABEL + START_ID + END_ID`（`business_sync_service.py:1092-1099`），同一 Disease 与同一 LabBasis 概念节点间存在 HIGH/LOW 两条依据边时会被误判重复、第二条被吞。依据类关系必须把 `direction/polarity` 纳入查重（`AND JSON_VALUE(PROPERTIES,'$.direction') = :dir`，或 LAB/EXAM 分别取对应键）；概念节点本体不变，仍是全图共享一份。
2. **`DICT_ID/DICT_NAME`（G3）**：`_insert_neo_node`（`:1031`）INSERT 列、`_update_neo_node`（`:1043`）SET 列补 `DICT_ID, DICT_NAME`。取值：
   - `Disease`：用节点 `dict_term_code`（ICD10 锚定码）查 `K_ICD10_DICT` 得 `(ID, NAME)` 写入；锚不上的 Disease **不同步**并记 failed（对应方案"锚不上不建节点"）；
   - `LabBasis`：用 `dict_term_code` 查 `K_LAB_SUBITEM_DICT` 得 ID/NAME 写入（码域闸的同步侧兜底）；
   - 其余 label 维持现状（不写或按 dict_identity 可后续推广）。
3. **边属性平铺（G4）**：`_rel_properties`（`:1055`）改造——
   - 依据类关系（type 为 `DISEASE_HAS_LAB/EXAM_BASIS`）输出契约键：从 `rel["properties_json"]` 取 `direction|polarity/evidence_text/source_name/role/strength`；`role` 缺省 `"SUPPORT"`、`strength` 缺省 `1.0`、EXAM `polarity` 缺省 `"POS"`；`evidence_text` 缺省回落本地 `evidence_json.quote`；`source_name` 缺省回落文档标题；
   - **不再输出**嵌套 `source`/`evidence` 对象（0.2 的 `source` 特殊拼接会写坏）；
   - 非依据关系维持现行脱水逻辑（不扩大改动面）。
4. `RELATION_TYPE_CN_MAP`（`:71-77`）：删 `has_exam_observation`/`has_lab_subitem`/`exam_item_has_observation`/`lab_item_has_subitem` 旧键或改为指向新码；新增：

   ```python
   "DISEASE_HAS_LAB_BASIS": "疾病有检验依据",
   "DISEASE_HAS_EXAM_BASIS": "疾病有检查依据",
   ```

### 2.4 `app/services/knowledge_center_service.py` —— 归一映射与抽取（G6/G8）

1. **`GRAPH_LABEL_ALIASES`（`:111-120`）**：删 `ExamObservation`/`LabSubitem`/`ExamIndicator`/`检查发现`/`检验细项` 旧映射，改为（保留旧 key 做 LLM 旧输出的归一收口）：

   ```python
   "检查依据": "ExamBasis", "ExamBasis": "ExamBasis",
   "ExamObservation": "ExamBasis", "ExamIndicator": "ExamBasis", "检查发现": "ExamBasis",
   "检验依据": "LabBasis", "LabBasis": "LabBasis", "LabSubitem": "LabBasis", "检验细项": "LabBasis",
   ```

2. **`GRAPH_RELATION_ALIASES`（`:278-281,301-307`）**：旧关系名全部归一到新码：

   ```python
   "DISEASE_HAS_LAB_BASIS": "DISEASE_HAS_LAB_BASIS", "疾病有检验依据": "DISEASE_HAS_LAB_BASIS",
   "has_lab_basis": "DISEASE_HAS_LAB_BASIS", "has_lab_subitem": "DISEASE_HAS_LAB_BASIS",
   "DISEASE_HAS_EXAM_BASIS": "DISEASE_HAS_EXAM_BASIS", "疾病有检查依据": "DISEASE_HAS_EXAM_BASIS",
   "has_exam_basis": "DISEASE_HAS_EXAM_BASIS", "has_exam_observation": "DISEASE_HAS_EXAM_BASIS",
   ```

   （模板已声明新码时模板优先，别名只兜 LLM 旧写法；`normalize_type` 的混合形态正则不受影响。）

3. **反向中文名映射（`:393-399`）**：同步删旧增新（与 2.3.4 一致）。
4. **关系属性抽取（G6，P0 主体之一）**：
   - `_verify_relation_candidates`（`:3883`）确认项与 `build_graph_relation_verify_prompt`（`prompt_service.py:376`）返回格式扩展：依据类关系确认时必须带回 `properties: {direction|polarity, role, strength}`（`evidence_text/source_name` 由落库侧从证据/文档标题装配，不让 LLM 抄写，防幻觉）；
   - 依据边属性校验：LAB 数值项无 `direction` 不确认；EXAM `polarity=NEG` 只允许出现在诊断标准句（沿用 `ContextResolver`/否定词表判定口径，方案 knowledge §5.8）；
   - 落库路径已就绪：`kg_relationships.properties_json` 有列、`UPDATE/INSERT`（`:4587-4610`）已写 `r.get("properties")`，只需让抽取产物真的带上。

### 2.5 `app/api/dict.py` + `app/services/dict_matcher.py` —— LAB 码域锚定（G7）

1. `ORACLE_DICT_SOURCES`（`dict.py:36`）增加：

   ```python
   "<TableNameEnum枚举名>": ("K_LAB_SUBITEM_DICT", "CODE", "NAME", "lab_subitem"),
   ```

   别名列（`ALIAS`/`ENG_NAME`）如存在一并进 synonyms；不存在则按方案 11.3 走 `K_DICT_MAPPING_WORDS`，方案不变。
2. `dict_matcher.category_to_label`（`dict_matcher.py:85-93`）增加 `"lab_subitem": "LabBasis"`——配合 2.2 的身份，AC 命中即给 LabBasis 节点挂 `dict_term_code`（= 标准码），同步侧据此写 `code` + `DICT_ID` + 码域闸校验。

### 2.6 质量闸（G10，P0 主体之二）

在图谱质量闸（`_graph_node_quality` 一带）增加依据专项（不通过 → `pending`，不阻塞其他类）：

| 闸 | 规则 |
|---|---|
| 端点闸 | LabBasis/ExamBasis 节点 `code`/`name` 非空 |
| 码域闸 | LabBasis `dict_term_code` 在 `K_LAB_SUBITEM_DICT` 有效；ExamBasis `code` 非空且与 `name` 一一对应 |
| 方向闸 | 依据边 LAB 数值项必须有 `direction` |
| 极性闸 | EXAM 必须有 `polarity`；`NEG` 只来自诊断标准句 |
| 证据闸 | `evidence_text` 非空且逐字命中原文（复用 `evidence_aligner`）；`source_name` 非空 |
| 重复闸 | 同 `(Disease, code, direction/polarity)` 只留一条 |

### 2.7 数据重播种与清理（G9）

1. **本地 sqlite**：`kg_node_classes`/`kg_relation_templates`/`knowledge_templates` 由 `build_v3_graph_templates()` 播种（`knowledge_center_service.py:1078-1105`），仅建库时执行。改模板后需对 `tpl_v3_disease`、`tpl_v3_exam_*`、`tpl_v3_lab_*` 相关 template_id 做一次 delete+重播（走 `_store_graph_template` 同款逻辑，补一个小迁移脚本或管理端点）；本地 `kg_nodes` 为 0，无节点数据迁移。
2. **业务库 `tpl_biz_*`**：`scripts/sync_graph_templates_from_biz_db.py` 从 `NEO4J_NODE_CLASS/NEO4J_NODE_RELATION` 拉 `tpl_biz_ExamObservation`/`tpl_biz_LabSubitem`——需在业务库类定义里同步改名（或拉取侧加忽略清单），否则下次 `--write` 会把旧类定义重新带回本地。注意 `test_sync_graph_template_guard.py` 的关系清空守卫：改名操作"旧模板关系归零"是预期，不会被守卫误拦（守卫只拦本地有、业务库读到 0 的覆盖）。
3. **Neo4j**：依据边此前从未由 knowledge 产出，无需清理；演示批（`DEMO-AMI-20261103*`）已是终态。索引一次性脚本已在 SQL-04 §4.3。

### 2.8 测试

- 现有测试无 `ExamObservation`/`LabSubitem` 引用（已核实），不需改；
- 新增回归（遵循现有 `backend/tests` 风格）：
  1. 模板契约：`build_v3_graph_templates()` 含 `LabBasis`/`ExamBasis` 类、`DISEASE_HAS_*` 关系、且全模板无 `K_EXAM_OBSERVATION_DICT` 字符串；
  2. 归一映射：`normalize_graph_output` 把 `has_lab_subitem`/`ExamObservation`/中文旧名归到新码/新类；
  3. 同步契约（扩展 `test_business_sync_service.py`）：依据边写出 LABEL 为大写新码、PROPERTIES 为平铺契约键（无嵌套 source/evidence）、Disease 无 ICD10 锚不同步、`_rel_properties` 缺省值填充（role=SUPPORT/strength=1.0/polarity=POS）；
  4. 质量闸：方向缺失/码域无效/证据不逐字 → pending。

---

## 3. 验收（对照方案 §7/§8 与 CDSS 验收）

结构对齐完成后：

- [ ] `POST` 图谱同步 dry-run：依据边 `LABEL='DISEASE_HAS_LAB_BASIS'/'DISEASE_HAS_EXAM_BASIS'`，节点 `PROPERTIES` 含 `code/name`，边 `PROPERTIES` 含平铺契约键；
- [ ] 正式同步后 Oracle：`Disease.DICT_ID` 非空（ICD10 域）；`LabBasis.code` 命中 `K_LAB_SUBITEM_DICT.CODE`；
- [ ] Neo4j 控制台跑 `recommendBasis` 同款 Cypher 能命中，`PROFILE` 为 `NodeIndexSeek`；
- [ ] `pytest backend/tests` 全绿；
- [ ] NLP 快照刷新（`/knowledge-dict/term-center/refresh-snapshot`）后 `EXAM_FINDING` 词表含新 ExamBasis code/name。

抽取供数（P0 分期验收，方案 knowledge §8/§9）：

- [ ] 金标准 200 条：LAB `code` 命中 ≥70%（P1 后 ≥90%），错挂 ≤1%；
- [ ] 方向/极性准确率 ≥95%；出处（evidence_text/source_name）覆盖 100%。

---

## 4. 分期与工作量

| 阶段 | 内容 | 参考量 |
|---|---|---|
| **S1 结构对齐**（本文 §2.1–2.5、2.7、2.8） | 模板换型、归一映射、同步契约（DICT_ID/边属性/LABEL 断言）、码域镜像、重播种、回归测试 | 1–2 人日 |
| **S2 抽取供数 P0**（§2.4.4、2.6） | 依据边属性抽取 + 依据专项质量闸 + 人审 pending 队列 + 金标准 200 条 | 2–3 周（方案已排期） |
| **S3 EXAM 与闭环**（后置） | ExamBasis 规模抽取、别名回写 `K_DICT_MAPPING_WORDS(DICT_TYPE=EXAM_BASIS)`、未识别词进 pending | 方案 P2/P3 |

S1 先行且独立可验收：即使 S2 未完成，演示数据链路（SQL-04/05）不受影响，S1 只保证 knowledge 正式供数进来时形态正确。

---

## 5. 红线（继承方案 §10，实现时不得违反）

1. 不让 LLM 输出 `code`（码由 AC 锚定/链接器给）；
2. `ExamBasis.code` 不得引入外部所见字典表；
3. 无 `code` 的依据节点不建、不同步；
4. LAB 数值项无 `direction` 不发布；
5. 边属性键不得用 `source`（同步器特殊拼接）或嵌套对象；
6. 别名/机构名只进归一层，不作为运行时 join 键（join 只认 `code`）。
