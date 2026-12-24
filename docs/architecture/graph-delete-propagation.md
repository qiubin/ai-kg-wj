# 图谱删除传播：删文档后 Oracle / Neo4j 为什么会对不上，以及怎么保证一致

## 现象

删掉一篇已同步过图谱的文档后：

- CDSS 界面里看不到这份文档的图（Oracle `ZYCDSS.NEO4J_NODE` /
  `NEO4J_RELATIONSHIP` 的行被置 `VALID_FLAG=0`）；
- 但 Neo4j 里节点、边还在，图谱查询仍能命中。

也就是"Oracle 删了、Neo4j 还在"。

## 契约：谁在写 Neo4j

| 环节 | 行为 |
| --- | --- |
| knowledge 同步（`BusinessSyncService.sync_graph`） | 写 `ZYCDSS.NEO4J_NODE` / `NEO4J_RELATIONSHIP`，`SYNC_STATUS=0`（待推送）、`VALID_FLAG=1` |
| CDSS 同步器（`Neo4jMapper.xml`，本仓库之外） | 消费 `SYNC_STATUS=0` 的行 → `MERGE` 进 Neo4j（节点带 `id` 属性，边把 `PROPERTIES` 平铺成边属性）→ 回写 `SYNC_STATUS=1` |
| knowledge 删除（本文） | 自己连 Neo4j 删边/删孤立节点，再把 Oracle 行置 `VALID_FLAG=0` |

**关键点：CDSS 侧只有"推"，没有"删"。** 把 Oracle 行置失效不会让 Neo4j 掉数据，
所以 knowledge 必须自己完成 Neo4j 侧删除，否则两边必然分叉。

## 删除链路（`KnowledgeCenterService.delete_document_cascade`）

1. 取文档标题（`documents.title`），收集该文档的 `kg_nodes` / `kg_relationships` id。
2. `BusinessSyncService.invalidate_local_entities(ids, doc_title=标题)`：
   1. **按映射**：`business_sync_log` 里这些本地 id 对应的业务 id；
   2. **按文档标题兜底**：业务行属性里的 `source`（节点）/ `source_name`（依据边）/
      `source.doc`（普通边）等于该文档标题的行，**含已失效行**——上一轮没删干净的
      边靠这一步收敛；
   3. **共享保护**：仍被其它存活本地实体引用的业务行跳过（同步按 `LABEL+NAME` /
      字典码去重，同一条"疾病"行可能被多篇文档共用）；
   4. 先删 Neo4j（边 → 无剩余边的节点），再置 `VALID_FLAG=0`；
   5. 回查 Neo4j，把"请求删但仍在"的数量作为 `neo_left_*` 返回。
3. 本地级联：删章节/知识条目/关系/节点/任务/缓存/向量；关系除按 `doc_id` 删，
   还按两端节点删——`doc_id` 为空的历史悬挂关系不会随节点删除消失。

返回给前端的结果带 `graph_*` 字段；任何一步失败或残留，界面弹警告而不是静默成功。

## 为什么之前会漏

1. **`business_sync_log` 只保留最后一次同步的 business_id**。同一文档重抽/重传后
   再同步，旧批次的行不再有映射，按映射删除只清得掉最后一批，旧批次一直
   `VALID_FLAG=1`，CDSS 也就继续把它们推在 Neo4j 里。
2. **节点删除条件是"没有任何剩余边"**。只要节点还被一条没删掉的边挂着（旧批次、
   共享概念），节点就保留——边上没删干净，节点一定留着。
3. **重同步只按 `VALID_FLAG=1` 查重**。删除把行置失效后，再同步会插入一条新 ID，
   同一疾病在 Oracle / Neo4j 里越积越多，旧行再也没人能关联删除。
4. **失败静默**。Neo4j 未配置/不可达只写日志，删除接口照样返回成功。

对应修复：文档标题兜底 + 残留回查（1、2）、查重包含失效行并复用复活（3）、
`graph_*` 统计上抛到界面（4）。

## 残留治理

```bash
cd backend

# 看哪些文档在 Oracle 里还有有效图（按节点数排序）
python scripts/purge_doc_graph.py --list-titles

# 只读预检：会命中多少行、要删什么
python scripts/purge_doc_graph.py --title "<文档标题>"

# 执行：先删 Neo4j 边/孤立节点，再把 Oracle 行置 VALID_FLAG=0
python scripts/purge_doc_graph.py --title "<文档标题>" --apply
```

三方对账（knowledge ↔ Oracle ↔ Neo4j）仍用 `scripts/reconcile_graph_sync.py`
（默认只读，`--apply` 才写）。

### 无主节点（doc_id 为空）

种子脚本直接写库的节点（如 `scripts/import_exam_basis_seeds.py`）没有
`doc_id`，按文档的级联删除（`WHERE doc_id = ?`）永远碰不到它们，表现为
"文档删完了，图谱节点实例里还剩 N 条"。清理：

```bash
cd backend
python scripts/purge_orphan_graph.py            # 只读统计
python scripts/purge_orphan_graph.py --apply    # 执行
```

只删**没有被任何存活关系引用**的无主节点（仍挂在有效边上的概念节点保留），
悬空关系（端点节点已不存在）先删，并同步失效 Oracle 行、删 Neo4j 边/孤立节点。


## 已知边界

- **共享节点会保留**：被其它文档的有效边引用着的节点不删（删了会连带毁掉别的图）。
  这类节点的 `VALID_FLAG` 已置 0，靠"没有有效边就删"逐步收敛。
- **标题被多份文档复用**时文档级扫描会一并命中；命中行数超过
  `DOC_SCOPE_MAX_ROWS=20000` 直接跳过并告警，避免误伤。
- **历史无标题的行**（早期同步产物没有 `source` / `source_name`）只能靠
  `business_sync_log` 映射定位；映射被清掉的只能人工按名称对账。
- knowledge 条目（`k_knowledge`）目前不做删除传播，删文档只清本地行与映射。
