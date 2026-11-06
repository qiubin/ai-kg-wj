# 图谱模板库与 5.200 全量对齐（2026-11-06）

业务库 `192.168.5.200:1521/hiscdss`（schema `ZYCDSS`）是图谱数据的唯一来源：
本地模板按 `NEO4J_NODE_CLASS`（类/属性）和 `NEO4J_NODE_RELATION`（属性/关系）**逐条重建**，
抽取产出的节点/关系再写回 `NEO4J_NODE` / `NEO4J_RELATIONSHIP`。因此模板里的
`classCode` / `relationCode` 必须和图库里的 `LABEL` 完全一致。

## 1. 结论

| 项 | 5.200（有效） | 本地模板 | 差异 |
|---|---:|---:|---:|
| 类 | 28 | 28 | **0** |
| 属性 | 245 | 245 | **0** |
| 关系 | 70 | 70 | **0** |

- 类名、排序（`SORT_NO`）、备注（`REMARK`）、上级类别（`PID`）、属性集合、关系集合逐项比对，
  **无任何差异**（`.tmp/strict_check.py` 全量核对通过）。
- `tpl_biz_Disease` 闭包：**26 类 / 70 关系**（`TREATMENT_PALN` 13/32、`Drug` 5/8）。
- `kg_node_classes=28`、`kg_relation_templates=70`，与模板 JSON 一致。
- 备份：`backend/data/sqlite/zoe_cdss_knowledge.backup_20261106_1627.db`（改造前快照）。

## 2. 本次修正的 5.200 数据问题：评估表单类编码

**问题**：类表登记的是 `EVALUATION_FORM`，但两条关系指向 `AssessmentScale`，
图库 `NEO4J_NODE` 里实际也只有 `AssessmentScale` 标签的 2 个节点（Braden / Morse），
没有 `EVALUATION_FORM` 节点——三者对不上，导致「疾病→评估表单」「治疗项目→治疗前评估表」
两条边在同步时被丢弃。

**修法**（已执行）：把类编码统一为图库标签 `AssessmentScale`，类名仍是「评估表单」：

```sql
UPDATE zycdss.neo4j_node_class
   SET class_code = 'AssessmentScale',
       remark = remark || ' 2026-11-06 类编码由 EVALUATION_FORM 改为 AssessmentScale，与图库标签/关系目标统一'
 WHERE class_code = 'EVALUATION_FORM';
```

- 原行备份：`.tmp/evaluation_form_row_backup.json`；改前确认 `EVALUATION_FORM` 在
  `NEO4J_NODE` / `NEO4J_RELATIONSHIP` / `NEO4J_NODE_RELATION` 里均无引用（只有类表 1 行）。
- 同步后模板为 `tpl_biz_AssessmentScale`（8 属性 / 2 出边→`LabCheck`、`PopulationStratum`），
  `Disease` 的 `DISEASE_HAS_EVALUATION_FORM`、`Treatment` 的 `TREATMENT_PRE_ASSESSMENT_SCALE`
  两条边都进来了。
- 代码里的标签别名同步改成 `评估/评估表单/量表 → AssessmentScale`
  （`knowledge_center_service.GRAPH_LABEL_ALIASES`、`scripts/fix_graph_template_targets.py`），
  否则抽取结果会被归一到一个不存在的类。

## 3. 同步口径

- **不做任何业务侧排除**：`VALID_FLAG=1` 的类全部建模板（含 `NODE` 根标签）。
  已置 `VALID_FLAG=-1` 的类随业务状态跳过：`PROCESS`、`DIAGNOSIS_RULES`、
  `QUALITY_CONTROL_RULES`、`ICD9`（17:20 前后下线）。
- **属性一条不删**：5.200 的属性全进模板。只做两件事保护抽取：
  1. 拼音码 / 机构归属 / 审核状态 / 排序等字典治理字段（`spell`、`spellShort`、
     `registerOrgCode`、`ownerDictCodes`、`auditStatus`、`sortNo`、`validFlag`、`status`）
     排到属性列表**最后**，不占提示词里前 15 个「可填属性」；
  2. 这些字段标 `required=False`，不进节点质量分的分母。
- **不再补 `name`**：`VITAL_SIGNS`、`NODE` 在业务库里没有属性，模板就是 0 属性（之前会补一个
  名称，导致属性数比业务库多 2）。
- **关系一条不删**：目标类只要在有效类里就保留；现在 70 条全部落地。
- 类级 `SORT_NO` / `REMARK` / `PID` → `node_classes[0].order` / `remark` /
  `parentClassCode+parentClassName`，页面按 `order` 排序、按上级类别展示。

## 4. 模板清单（28 个）

| 模板 | 类 | order | 属性 | 出边 |
|---|---|---:|---:|---:|
| `tpl_biz_NODE` | NODE | 0 | 0 | 0 |
| `tpl_biz_ExamBasis` | ExamBasis | 1 | 5 | 0 |
| `tpl_biz_LabBasis` | LabBasis | 10 | 5 | 0 |
| `tpl_biz_ICD10` | ICD10 | 13 | 2 | 0 |
| `tpl_biz_Drug` | Drug | 100 | 22 | 6 |
| `tpl_biz_CLINICAL_GUIDELINES` | CLINICAL_GUIDELINES | 103 | 18 | 1 |
| `tpl_biz_TREATMENT_MANAGEMENT` | TREATMENT_MANAGEMENT | 105 | 4 | 2 |
| `tpl_biz_EXAM_PLAN` | EXAM_PLAN | 106 | 4 | 5 |
| `tpl_biz_TREATMENT_PALN` | TREATMENT_PALN | 107 | 16 | 10 |
| `tpl_biz_FILL_INDICATORS` | FILL_INDICATORS | 110 | 6 | 0 |
| `tpl_biz_Symptom` | Symptom | 200 | 10 | 0 |
| `tpl_biz_Alias` | Alias | 300 | 5 | 0 |
| `tpl_biz_LabCheck` | LabCheck | 600 | 17 | 1 |
| `tpl_biz_Check` | Check | 700 | 17 | 2 |
| `tpl_biz_Operation` | Operation | 800 | 16 | 5 |
| `tpl_biz_Complication` | Complication | 900 | 6 | 2 |
| `tpl_biz_Disease` | Disease | 1000 | 17 | 28 |
| `tpl_biz_Imageology` | Imageology | 1000 | 3 | 0 |
| `tpl_biz_VITAL_SIGNS` | VITAL_SIGNS | 1000 | 0 | 0 |
| `tpl_biz_Treatment` | Treatment | 1100 | 13 | 2 |
| `tpl_biz_DosageRegimen` | DosageRegimen | 1200 | 15 | 1 |
| `tpl_biz_PopulationStratum` | PopulationStratum | 1210 | 3 | 0 |
| `tpl_biz_RehabPrescription` | RehabPrescription | 1250 | 6 | 1 |
| `tpl_biz_AssessmentScale` | AssessmentScale | 1320 | 8 | 2 |
| `tpl_biz_NursingIntervention` | NursingIntervention | 1330 | 10 | 1 |
| `tpl_biz_AdverseReaction` | AdverseReaction | 1360 | 13 | 0 |
| `tpl_biz_TcmPrescription` | TcmPrescription | 1800 | 2 | 1 |
| `tpl_biz_Component` | Component | 1810 | 2 | 0 |

「疾病」下的 6 个有效子类（`PID=疾病`）：诊断 ICD-10、临床指南、疗程管理、检查方案、
治疗方案、填报指标。手术 ICD-9 原也在树下，业务库 17:20 前后置为无效后同步撤掉。

## 5. 业务库侧仍建议确认的点

1. **成对/近义属性疑似重复**：`icdChapter`/`icdChapter2`、`atcClass`/`atcClass2`、
   `indication`/`indication2`、`opClass`/`opClassSite`、`versionSource`/
   `versionSourceAuditStatus`/`versionAuditStatus`/`versionAuditOnlineStatus`、
   `evidenceLevel`/`evidenceLevelSourceGuideline`、`singleDoseRange` 与
   `singleDoseMin`/`Default`/`Max`、`applicableDisease`/`applicableDiseaseSubtype`。
2. **命名不一致**：`TREATMENT_PALN`（应为 `PLAN`）、`EXAM_PLAN`/`VITAL_SIGNS` 全大写，
   与其它驼峰类名混用。
3. **`Drug` 有两条语义重叠的边**：`DRUG_HAS_ALLERGEN` 与 `DRUG_HAS_ADVERSE_REACTION`
   都指向 `AdverseReaction`。
4. **`NODE`、`VITAL_SIGNS` 没有任何属性**，建出来的模板是空壳；如果这两个类需要抽取，
   得在业务库补属性。
5. **`ExamBasis`/`LabBasis` 没有出边**，单独选这两个模板抽取只会得到节点、没有边
   （疾病→依据的边由 `tpl_biz_Disease` 提供）。

## 6. 本次改动

- **5.200 数据**：`zycdss.neo4j_node_class` 里 `EVALUATION_FORM` → `AssessmentScale`
  （1 行，已留痕/已备份）。
- `backend/scripts/sync_graph_templates_from_biz_db.py`
  - 默认连接读 `sys_configs.oracle_*`（系统设置 → 数据库配置），可命令行覆盖。
  - `EXCLUDE_CLASSES` 清空：只按业务库 `VALID_FLAG` 过滤。
  - 属性全量保留，治理字段排最后 + `required=False`；不再补 `name`。
  - 类级 `SORT_NO` / `REMARK` / `PID` 写进模板；`--replace` 在同一事务内先删后建。
- `backend/app/services/knowledge_center_service.py`：标签别名 `评估/评估表单/量表`
  → `AssessmentScale`（原 `EVALUATION_FORM`）。
- `backend/scripts/fix_graph_template_targets.py`：`DISEASE_HAS_EVALUATION_FORM`
  的目标改为 `AssessmentScale`。
- `backend/tests/test_sync_graph_template_guard.py`：更新属性断言，新增「属性全量保留、
  治理字段排最后且 required=False」用例。
- **知识模板一并下线**：8 个 `template_type='knowledge'` 的模板已导出到
  `docs/architecture/legacy-knowledge-templates-20261106.json` 后删除。

## 7. 复跑与验证

```powershell
cd backend
python scripts\sync_graph_templates_from_biz_db.py             # 预演（只打印）
python scripts\sync_graph_templates_from_biz_db.py --write --replace  # 全量重建
```

- **关系清空守卫**：本地模板已有关系、业务库本次读到 0 条时会跳过覆盖并打印提示；
  确认业务库确实清空后可加 `--force-empty-relations`。
- **抽取缓存不会自动失效**：缓存键 `g:<doc_id>:<模板>:<模型>:<内容哈希>` 不含模板内容。
  当前有 **37 行图谱抽取缓存**；换模板后重抽同一文档会命中旧结果。需要重抽时：

  ```sql
  DELETE FROM extraction_cache WHERE cache_key LIKE 'g:%';
  ```

- **改了代码别名要重启后端**：`GRAPH_LABEL_ALIASES` 是模块常量，进程启动时加载。
- 当前库校验：`knowledge_templates` 28 个（全是 graph）、`kg_node_classes` 28、
  `kg_relation_templates` 70。
