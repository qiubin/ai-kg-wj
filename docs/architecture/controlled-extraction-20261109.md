# 检验/检查依据受控抽取（dictionary-first）——2026-11-09 改造记录

> 性质：交付记录。前置文档：`lab-exam-basis-migration.md`（边属性契约）、`lab-exam-basis-delivery-plan.md`（第一轮"从 0 到可同步"）、`data-correctness-audit-01.md`（52%→81% 语义正确率审计）。
> 本轮解决的是审计后的遗留 P0：**LLM 自由命名 → 运行时匹配域脱节**（LabBasis 撞不上字典码 / ExamBasis 写法分裂成 N 个死节点）。

---

## 0. 一句话结论

抽取从"LLM 自由命名、事后撞字典"改为"**字典先行、LLM 只判方向/极性/引句**"：
检验依据锚 `K_LAB_SUBITEM_DICT` 标准码，检查依据锚本地所见字典 canonical 名单；
锚不上码的依据节点/边一律 `pending`（旗标 `basis_no_dict_code` / `basis_endpoint_no_code`），不再带病 active。

同一份 2024 溶栓共识重抽实测：依据节点 **7 个写法分裂节点 → 4 个全带码 canonical 节点**（旧全角残留由 reconcile 清理），4 条依据边全部 active 且带 direction/polarity + role + 逐字引句。

---

## 1. 改动清单

| 文件 | 变更 |
|---|---|
| `app/services/exam_basis_dict.py`（新增） | ExamBasis 本地所见字典：canonical CSV 解析（`docs/knowledge-production/exam-basis-normalization.csv`，11 canonical/28 别名）→ 幂等播种 `nlp_lexicon_terms(category='exam_basis')`；`ExamBasisDict.lookup` 按 NFKC 归一（全半角/空格/连字符折叠）名/别名→(code, canonical 名)；空字典时闸门自动放行不锁死 |
| `app/services/dict_matcher.py` | `exam_basis` category 接线：`ExamBasis`/`ExamObservation` label → 本地所见字典词条参与 AC 锚定 |
| `app/services/dict_identity.py` | 注释更新：ExamBasis 无业务库物理表，DICT_ID 不写，身份即 canonical code |
| `app/services/knowledge_center_service.py` | ① `_canonicalize_exam_basis_names`（新增）：落库前把 ExamBasis 写法归到 canonical 名，并接 `_reconcile_renamed_graph(doc_id, …)` 就地改名/清理旧写法行（防重抽双份）；② ExamBasis `dict_term_code` 改取 canonical 码（删除"归一所见名"兜底——那种 code 只有节点自己认识，NLP 永远写不出）；③ 依据节点码域闸：LabBasis/ExamBasis 无 `dict_term_code` → `pending` + `basis_no_dict_code`；④ 依据边闸：终点无码 → `pending` + `basis_endpoint_no_code` |
| `app/services/business_sync_service.py` | `_sync_exam_basis_aliases`（新增）：图谱同步 commit 后把 ExamBasis code→aliases（节点别名 + 本地字典权威别名）幂等 upsert 进 `K_DICT_MAPPING_WORDS(TYPE='SYNONYM_WORDS', DICT_TYPE='EXAM_BASIS')`，ID 用本地 snowflake（与 neo4j_node 同源），只增不减；失败非致命 |
| `docs/knowledge-production/exam-basis-normalization.csv` | `r波减低` 补别名 `R波振幅减低`（实测 2024 共识写法） |
| `backend/tests/test_exam_basis_controlled.py`（新增） | CSV 解析/规则行过滤、播种幂等、全半角 lookup、dict_matcher 接线、码域闸、别名回写 upsert 语义 |

## 2. 运行时闭环（与 CDSS 的接缝）

```
抽取：CSV/人工 canonical ──播种──▶ nlp_lexicon_terms(exam_basis)
      LLM 写法 ──lookup──▶ canonical 名 + code（节点 dict_term_code）
同步：code→aliases ──upsert──▶ K_DICT_MAPPING_WORDS(EXAM_BASIS)
NLP： ExamBasis 节点名 + 别名 → 词表（TermCenterRuntimeService.loadFindingConcepts 原样读取）
推荐：患者检验 LIS→org_mapping→标准码 = LabBasis.code；
      患者检查报告文本→NLP 词表命中→ExamBasis.code
```

## 3. 实测记录（2026-11-09，2024 溶栓共识 · tpl_biz_Disease）

| 项 | 第一轮重抽（修复前） | 第二轮重抽（修复后） |
|---|---|---|
| 依据节点 | 7（含 3 个旧全角/带空格残留，code 是自归一名） | **4，全部 canonical + 带码** |
| 依据边 | 7（含旧节点重复边） | **4：3 EXAM(POS) + 1 LAB(HIGH)，全 DIAGNOSTIC + 逐字引句** |
| LabBasis 码 | S100423（AC 锚定生效） | S100423 ✅ |
| 同步 dry-run | — | 100 节点/127 关系，failed=[] |
| 别名回写 | — | INSERT 语义验证通过（snowflake ID、WORD_KEY=code） |

回归：`pytest backend/tests` 355 passed（含新增 4 项）。

## 4. 已知边界（下一步）

1. canonical 名单当前仅 11 条心电图所见——呼吸/消化等文档的新所见会整批落 `basis_no_dict_code` pending，需人工入库（预期行为：宁缺毋错）；
2. 别名回写在**正式同步**时才写 Oracle（dry-run 不写）；首次正式同步后需刷 CDSS 术语中心快照 `/knowledge-dict/term-center/refresh-snapshot`；
3. `_reconcile_renamed_graph` 只处理本 doc 的旧写法行；跨文档同名旧节点（如有）需走人工 merge；
4. LabBasis 召回依赖字典缩写同义词（cTn→肌钙蛋白 依赖 `K_DICT_MAPPING_WORDS` 或本地 synonyms），未命中缩写会 pending——补同义词即恢复。
