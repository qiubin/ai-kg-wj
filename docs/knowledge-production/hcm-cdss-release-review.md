# HCM 专病知识生产与 CDSS 发布接口评审

**建议先在隔离环境联调。** 保留图谱、规则两个工作入口，统一生成可审核、可复现的发布清单。CDSS 分别回报图谱可查询、标准已加载、规则可执行和目标版本已启用。任一必需项缺少回执，平台不得显示“临床已生效”。

## 1. 边界和证据

- 生产端为 zoe-cdss-knowledge 的 cd503c0。消费端参考本机 git-files-zoesoft/zoe-cdss-pro/zoe-cdss 的 1c4a3c764（2026-03-06），与当前部署版本是否一致待核实。下文将已见实现、离线结果和拟增接口分开描述。
- 使用 backend/data/sqlite/zoe_cdss_knowledge.db 的只读连接做 SQLite backup，在临时副本实例化 PublishService，禁止该实例连接 Oracle。执行 precheck(include_dry_run=True)，比较 scope_ids 与 BusinessSyncService._load_graph_data 的 ID 集合。没有调用外部 CDSS、写入 Oracle 或变更线上状态。
- 本地 business_sync_log 有 6499 条映射，publish_batches 为 0，未检测到 CDSS 验证地址。映射保留历史记录，既不能当作发布批次数，也不能证明对方仍在使用对应版本。

### HCM 离线复核

| 按编码选择 | 批次节点 → 图谱预演节点 | 批次关系 → 图谱预演关系 | 标准 / 规则预演 | 现行预检 |
|---|---:|---:|---:|---|
| I42.200 | 222 → 203 | 198 → 213 | 22 / 5 | 通过，有待审项被排除 |
| I42.200x002 | 121 → 93 | 86 → 105 | 0 / 0 | 通过，有待审项被排除 |
| 同选两个编码 | 248 → 234 | 284 → 310 | 22 / 5 | 通过，有待审项被排除 |

I42.200 的 23 个节点只在清单中，4 个节点只在图谱预演中。预演多出 6 条方案依据指南、5 条方案适用人群、3 条给药方案适用人群、1 条药品关联给药方案。批次按病种直接出边收集，图谱同步会递归展开下游依赖。差异本身可能有合理业务解释，但审核人必须看到完整范围，每个依赖应注明新增、修改或只读引用。预演不查询远端，不能由预演推断实际新增或更新数量。

I42.200 的 22 条生效标准和 5 条生效规则均有本地业务映射。I42.200x002 没有命中这批规则。先由字典负责人确认两码语义及版本，确定等价、上下位或不可替代关系，再确定病种发布范围。不得直接合码或把两个编码强制套用同一规则。

### 模拟消费端的失败场景

在独立临时副本中使用真实批次编排和模拟同步服务，替换外部 HTTP 请求。以下结果反映本地编排行为，不代表实际 CDSS 返回过这些数据。

| 输入或操作 | 观察到的行为 | 修复后的验收要求 |
|---|---|---|
| 模拟规则响应中 failed 为空、skipped_locked 为 1，明确给出被跳过的规则 ID | 该项被记作 synced，批次进入 synced_pending_verify | 记录为业务接管跳过，未核对目标版本前不得计入成功 |
| 模拟 HTTP 200，正文仅为 `{"echo":"I42.200","hits":[]}` | 验证返回 verified=true | 此正例验证必须失败，禁止用回显的病种编码证明规则命中 |
| 对上述含标准和规则的批次执行默认撤回 | 图谱失效调用 1 次，标准与规则失效调用 0 次，本地状态为 rolled_back | 逐类撤回并取得远端回执，缺少任一必要回执均不得宣告完成 |

## 2. 现有接口能力与缺口

下表生产端路径统一省略 /api/knowledge。方法均为 POST，另注明的查询除外。

| 入口 | 已实现能力 | 关键限制 |
|---|---|---|
| /sync-business/graph | 按节点、文档或全部选取，校验证据、挂码、查重，写 ZYCDSS.NEO4J_NODE 和 NEO4J_RELATIONSHIP，记录业务 ID，可联动依据标准和规则 | 页面显式 include_pending=false、include_rules=true。选中疾病可触发病种标准刷新及规则写入。接口另允许 include_pending=true 并可自动确认，应与正式发布分开 |
| /sync-business/standards | 按标准 ID 或病种写 KG_STANDARDS，携带指标、判断类型、阈值、单位、证据和人群 | 按范围同步可能失效平台来源的缺失项。业务接管项会跳过。单纯按 ID 增量无法表达全部撤销 |
| /sync-business/rules | 按规则 ID、文档、病种、类别写 KG_RULES 和 KG_RULE_LEAVES，支持分组、最少命中、角色、鉴别目标、人群、单条规则保存点 | 页面只传病种或空对象，标准与规则并发提交，确认文字仅显示当前页签。两个事务可能部分成功。引擎是否解析这些字段待验证 |
| GET /sync-business/reconcile-summary | 按本地映射检查待同步、变更、孤立映射和挂码 | 缺少按运行版本的查询、装载及命中证明 |
| /publish/precheck、/publish/batches | 专病预检、分阶段提交、逐项记录，支持 GET 批次列表及详情 | 两个页面未使用此路径。预检与写入范围不一致，子任务独立生成批号 |
| /publish/batches/{id}/retry、verify、rollback | 局部重试、调用可配地址验证、撤回时保护共享图谱节点 | 需要修复下方回执和撤回问题，不能直接切换成生产发布入口 |

**CDSS 图谱端。** 本地 Java 的 EntityNodeController 暴露相对路径 POST /neo4j/sync-node、/neo4j/sync-relationship、/neo4j/sync-all。前两者按 ID，后者面向全局待同步范围。Neo4jDataSync 可调度 syncAll。EntityNodeServiceImpl 按 SYNC_STATUS=0 选取并写图，成功后标记 1。生产端 SQL 将记录置为 0。未确认目标环境路由前缀、任务是否启用、属性保留、失败重试及删除传播。专病发布不宜直接触发全局同步。

**CDSS 规则端。** 本地 zoe-cdss-rule 的 RRulesMapper.xml 可见 R_RULES、R_RULES_DETAIL。所查 Java 和 XML 未定位到三个 KG_* 表的直接加载实现。需由目标版本负责人提供消费模块、表或视图映射、刷新机制及运行时回执。如果已有独立服务，优先对接该服务。若仅支持旧规则体系，需要语义转换和一致性测试，不能只复制表字段。不得自行向 R_RULES 写入。

### 优先修复的发布缺陷

1. **批准范围。** 图谱和规则入口都先生成清单。只有用户明确选中跨模块发布时才捆绑。标准变更列出依赖规则，影响旧版本时阻止单独启用。空 ID 列表应返回空或拒绝，不能退化成全量。全量须显式选择目标机构与范围。展示新增、变更、复用、失效、跳过和阻断项。
2. **精确回执。** 同步日志使用 kg_standard、kg_rule，批次回填用 basis_standard、generated_rule，当前按同名键取值可能得到空业务 ID。批次还会将未列入 failed 的项记作 synced。统一类型映射，按本次操作 ID 核对每项回执，区分已写、已存在且版本一致、业务接管、被过滤、失败和未知。旧映射不能代替本次回执。
3. **依赖与版本。** 图谱失败后仍可能继续提交标准、规则。将图谱、标准、规则子批号与唯一 releaseId 持久关联。预检与执行共用冻结清单，按依赖排序，缺少必要依赖时阻断该分支，重试严格限定原清单。将运行期建表和补列转为受控迁移。
4. **多指南表达。** 普通关系查重主要依赖类型及两端，依据边额外看方向或极性。同一三元组有多个人群、场景或版本时，增加独立 statementId，支持一条关系挂多条陈述或独立推荐实体。消费端若只支持单条，保留全部原文，只下发专家采纳的条件化意见，其余标为未发布，禁止拼接或覆盖。
5. **验证。** 当前以 HTTP 2xx 且响应前 4000 字符含任一病种名称或编码判通过，默认样例为 STEMI。改用按病种选定的合成病例及结构化断言。仅返回原请求、旧版本命中、只命中一个病种均不通过。复验失败时撤销已验证标识。
6. **撤回。** rollback_batch 将规则和标准也传给只查图谱映射的 invalidate_local_entities，未在该路径调用 invalidate_standards_and_rules。force 模式跳过远端失效。应按对象分流，先停用新规则，再恢复旧版本并核对标准、图谱及缓存；保护共享及业务接管对象。仅本地标记须显示“远端未确认”，不可作为已撤回。

## 3. 向 CDSS 团队提出的接口要求

下列为建议契约，路径可协商。如果仍通过 Oracle 交换数据，可由 CDSS 提供相同语义的任务表、回执视图和服务适配器。优先复用现有能力，避免两个系统同时写同一对象。

| 优先级 | 建议接口 | CDSS 侧须提供的结果 |
|---|---|---|
| P0 | GET /capabilities | 实例、机构、引擎版本、支持的实体与关系、属性类型、字典版本、规则类别、操作符、人群与时间语义、撤回能力 |
| P0 | POST /releases/validate | 校验病种编码、依赖、标准、表达式及预期变更，逐项返回拒绝原因和受影响旧版本，禁止写入运行环境 |
| P0 | POST /releases/{id}/graph/import | 按清单导入指定节点、关系及陈述，返回任务 ID、业务 ID、图数据库标识、版本和拒绝项，不得扩大到全库 |
| P0 | POST /releases/{id}/rules/load | 先校验标准版本，再装载规则头和条件项，返回各实例装载版本、编译结果、缺失指标与不支持的语义 |
| P0 | GET /releases/{id}/status | 按对象和消费实例查询已接收、已入库、已装载、已验证、已生效、失败、已撤回状态，提供分页差异清单 |
| P0 | POST /releases/{id}/graph/query | 从目标图服务回读指定概念及路径，返回实际关系、条件、适用范围、陈述 ID 和证据引用 |
| P0 | POST /releases/{id}/rules/simulate | 隔离试算合成病例，返回命中及未命中规则、版本、每个条件判断、缺失原因、最终建议、证据引用，无真实提醒或医嘱副作用 |
| P0 | POST /releases/{id}/activate 和 /rollback | 按目标机构和预期基线版本切换，返回实际生效版本、旧版本、缓存刷新情况及撤回后核验结果 |
| P1 | GET /releases/{id}/feedback | 汇总调用、命中、采纳、忽略及原因，按规则版本回传，供专家复核，不自动改变线上规则 |

**共同字段**包括 releaseId、targetEnv、orgId、diseaseConceptId、codeSystem、codeVersion、schemaVersion、manifestHash、baseVersion、idempotencyKey、approvedBy、approvedAt。每项提供 entityType、localId、objectVersion、operation、dependencyIds、sourceRefs。回执至少包含 releaseId、localId、businessId、runtimeVersion、status、reasonCode、retryable、traceId。目标机构、环境、版本必须匹配。相同幂等键与内容返回同一任务，内容不同则拒绝。未声明的语义不进入自动执行。

**规则功能协商。** 首批用疑似与鉴别验证最少命中数、必需组、支持与排除方向、缺失值、单位、人群及优先级。后续十二类规则按消费端能力逐类开放，风险计算、时间窗、治疗顺序、例外和随访事件需要独立测试。无法表达时可以作为审核后的参考知识展示，并明确标记不可执行。

## 4. HCM 联调验收

| 用例 | 期望与阻断条件 |
|---|---|
| 病种编码和范围 | 各跑两个编码及联合范围。不默认合并。正式写入集合与审核清单逐 ID、版本、操作一致，零未声明写入 |
| 多指南和场景 | 同端点保留不同适用人群及证据。负荷检查应急场景的处置不得作为常规治疗返回，待审内容不可见 |
| 规则试算 | 对每条拟发布规则准备经审核的正例、反例、边界、缺失值和不适用人群。分别核对平台和 CDSS 的规则 ID、条件组、结果、解释、版本。缺失数据不得默认当作反证 |
| 幂等与故障 | 重复提交不重复创建。模拟一条标准失效、业务锁定、消息超时、旧版本回执。依赖未满足的规则不可启用，已确认项不重复覆盖 |
| 撤回与恢复 | 先发布 A，再将修改后的 B 发布至隔离环境。撤回 B 后 A 可查询可试算，B 的新增项不再命中，共享节点和其他病种无变化 |
| 临床启用 | 发布审批、目标机构、版本、关键用例、运行实例回执全部通过后方可启用。留存审核人、变更明细、试算结果与回退记录 |

## 5. 对知识生产其余六项的约束

1. **模板。** 通用医学 → 心血管/心肌病 → HCM。为每个字段标注用途和目标端能力，区分仅存档、可检索、可展示、可执行。
2. **来源。** 用户提供资料优先登记。根据临床问题缺口，允许大模型调用联网检索工具，优先学会、监管机构、期刊原文及权威数据库。检索词只含公共医学概念。记录来源 URL、版本、日期、定位、检索时间和可用权限。搜索摘要及模型生成文本只作线索，全文不可核验时保留缺口。
3. **融合。** 按来源独立抽取，按临床问题、人群、场景、干预、结局和时间比较。分别记录一致、互补、冲突、替代及本地采纳决定，并追踪指南更新影响的规则和已发布批次。
4. **流程。** 问题清单 → 文献检索与登记 → 分源抽取 → 术语映射 → 融合与审查 → 固定版本 → 预检与隔离试算 → 审批启用 → 反馈更新。
5. **规则。** 先完成现有两类规则的跨端一致性验证，再扩展检查推荐、分型、风险、随访等类别。每类绑定输入字典、执行语义和测试集。
6. **完整性。** 分开统计问题有据率、专家审核覆盖率、CDSS 可表达率、运行回执覆盖率、关键病例验证通过率。每项展示分子、分母、阻断原因和未覆盖清单，空分母显示未评估。不得用总分抵消临床启用阻断项。

## 6. 实现依据

- [图谱入口](../../frontend/src/pages/knowledge/GraphData.tsx#L841) · [规则入口](../../frontend/src/pages/knowledge/RuleWorkbench.tsx#L230) · [同步路由](../../backend/app/api/knowledge/business.py#L65) · [批次路由](../../backend/app/api/knowledge/publish.py#L38)
- [图谱范围](../../backend/app/services/business_sync_service.py#L1703) · [关系查重](../../backend/app/services/business_sync_service.py#L2325) · [规则表结构](../../backend/app/services/business_sync_service.py#L2410) · [缺失项失效](../../backend/app/services/business_sync_service.py#L2670)
- [批次清单](../../backend/app/services/publish_service.py#L112) · [分阶段写入](../../backend/app/services/publish_service.py#L666) · [消费验证](../../backend/app/services/publish_service.py#L825) · [撤回](../../backend/app/services/publish_service.py#L919)
- CDSS 侧按上述本地快照定位。zoe-cdss-assistance 下 EntityNodeController.java 第 90、96、160 行，EntityNodeServiceImpl.java 第 816、885 行，SyncStatusEnum.java 第 12–14 行，schedule/Neo4jDataSync.java。zoe-cdss-rule 下 RRulesMapper.xml 第 82–85 行。
