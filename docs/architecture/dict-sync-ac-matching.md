# 字典身份同步 + AC 实体链接 实施记录（2026-10-20）

> 需求：① 同步时带上字典编号/名称（TableNameEnum 口径）；② 字典做关键词匹配 vs 审核期赋值的取舍 → 三层漏斗（自动匹配为主，人工审核兜底）。

## 交付清单

### P1 字典身份同步
- `backend/app/services/dict_identity.py`（新增）：label → TableNameEnum 映射。
  - `Disease/疾病 → K_DISEASE_DICT(2)`，`StandardDiagnosis/诊断ICD-10 → K_ICD10_DICT(7)`，`Drug → K_DRUG_DICT(3)`，`LabCheck → K_LAB_ITEM_DICT(4)`，`Check → K_EXAM_ITEM_DICT(5)`，`Symptom → K_SYMPTOM_DICT(6)`，`Operation → K_OPERATION_HANDLE_DICT(11)`，`Treatment → K_TREATMENT_DICT(12)`
- `kg_nodes` 新列 `dict_code/dict_name/dict_term_code`（幂等迁移）
- `_node_properties` 两级策略：AC 匹配列优先 → label 推断兜底，写入 `dictCode/dictTable/dictName/dictNo/dictTermCode`

### P2 AC 字典匹配
- `backend/app/services/dict_matcher.py`（新增）：pyahocorasick 自动机，词条=标准名+别名（≥2字），匹配分级 exact（名称=标准名/别名）/ variant（名称是文档高频标准词子串），doc_frequency 记录证据频次
- 抽取挂接：`_persist_graph` 调 DictMatcher，结果**只写 kg_nodes 专用列**（dict_code/dict_term_code）；properties_json 严格保持模板属性——ICD10 命中时空置的模板 `icd10` 属性自动回填标准编码（如 G47.301）。系统属性（dictCode/dictTermCode/dictMatchExact/standardTerm）已加入 `GRAPH_NODE_SYSTEM_PROPS` 排除名单，不进属性视图。
- 镜像数据：`nlp_lexicon_terms` 从 **Oracle 业务库全量导入 111,429 词条**（ICD10 42,007 + 药品 23,770 + 手术 17,463 + 检验 7,994 + 治疗 11,212 + 检查 4,873 + 症状 5,427 + 种子 9）

### API（`backend/app/api/dict.py`，前缀 /api/dict）
- `GET /dict/terms?category=&q=&limit=&offset=` 词条查询
- `GET /dict/status` 镜像规模 + 匹配器状态
- `POST /dict/import-oracle?dict_code=&limit=` 业务库拉取（批量幂等，4 万行秒级）
- `POST/PUT/DELETE /dict/terms` 词条维护

### P3 同步简化
- `_find_neo_node_by_dict`：dictTermCode 命中的节点按字典身份查重（`JSON_VALUE(PROPERTIES,'$.dictTermCode')`），名称变体（CKD/慢性肾脏病）归并到同一业务节点；未命中才走 LABEL+NAME 兜底

## 实测数据（98 页指南 + 111k 词条全量字典）

| 项 | 结果 |
|---|---|
| 自动机构建 | 0.9s / 111,429 词条（进程内一次性） |
| 12.3 万字全文匹配 | <0.1s |
| 30 个典型抽取节点命中率 | **26/30（87%）**，精确 21 |
| 未命中原因 | 药典收录剂型全名（培哚普利→"培哚普利片"），需别名补充或子串策略 |
| 回归 | 全套 269 passed |

## 已知边界

1. **药名剂型变体**：K_DRUG_DICT 存的是"注射用酒石酸美托洛尔"级全名，"美托洛尔"裸名匹配不到 → 后续在导入时生成去剂型后缀别名（片/胶囊/注射液/缓释片…），或匹配层加"药品名前缀包含"策略
2. **多候选歧义**：目前取最长标准词；审核界面候选列表（多候选人工选择）是下一步
3. `dict_name` 列暂未填（dict_code 已含身份，名称在 properties 里），需要展示时再回填
4. Oracle `JSON_VALUE` 查重依赖 PROPERTIES 为标准 JSON CLOB；生产索引建议对 `JSON_VALUE(PROPERTIES,'$.dictTermCode')` 建函数索引

## 数据流（实现后）

```
抽取(_persist_graph) ──AC 111k词条──> kg_nodes(dict_code/dict_term_code)
审核(候选=AC匹配结果) ──确认/纠正──> status=active
同步(sync_graph) ──dictTermCode 查重──> neo4j_node(PROPERTIES 带 dictCode/dictNo/dictTermCode)
                                          （未命中节点才回退 LABEL+NAME 查重）
```
