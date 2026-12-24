# 全链路质量修复批次 —— 2026-11-21

> 性质：交付记录。当日五链路质量评审（解析/抽取/审核+AI/模板/规则+同步）发现的缺陷集中修复，共 27 项。回归基线：pytest 434 → **471 passed**（新增 6 个测试文件 37 条用例），`tsc --noEmit` + `vite build` 通过。

## 修复清单

### 运行时实证的三个主链路 500/崩溃
1. `POST /knowledge/extract` 500：`b6d3119` 起 API 丢失必填参数 `knowledge_type`（`ExtractRequest` 亦无该字段，前端发送被 Pydantic 丢弃）。修复：schema 补字段 + 端点透传（缺省 `"9999"`）。
2. `POST /knowledge/extract/jobs/{id}/retry` 500：同步 `def` 在线程池裸调 `asyncio.create_task`。修复：`retry_job` 转 async，端点 await；顺带加状态守卫——仅 failed 可重试（防对 running 任务并发重跑双份心跳）。
3. 依据码域闸 `NameError`/状态串档：`graph_persist` 无码 LabBasis/ExamBasis 分支从不赋 `status`。修复：补 `status = "pending"`。

### 依据闸链路被"未挂接=删除"政策误杀（产品语义冲突）
`_graph_attached_ids` 只沿 active 边挂靠，无码依据节点（pending）永远挂不上 → 被 detached purge 清掉，"落 pending 等人工补字典"闭环实际是死的。修复：`basis_no_dict_code` 是字典语义而非拓扑语义，豁免出清算；依据边（终点存活）保持 pending 可见。README 承诺的"字典未导入 → 节点整批 pending"自此真实成立。

### 解析链（8 项）
上传扩展名白名单（`.txt/.md/.csv/.json/.pdf/.docx`，不再有任意文件被 `/files` 公开托管）；heavy/light 并发闸模块级单例（原每 ParserClient 一把形同虚设）；docling 共享 converter 的 `convert()` 全部持 `_converter_lock` 串行；质量闸乱码权重 0.1→0.3 且 `is_garbled` 硬拒（原死代码）；`documents.status='parsing'` 重启救援（每进程一次）；GBK 解码链 utf-8 strict → gbk strict → replace（原回退分支不可达）；upload 端点重活 `run_in_threadpool`（不再阻塞事件循环）；表格本地恢复并入 heavy 闸；手动 parse 与在跑解析并发 409。

### 抽取链（5 项）
内存缓存对象 `pop` 污染修复（二次重抽丢识别证据）；`reference_range` 加入验证产物透传白名单（原提示词要求提取、消费端 100% 丢弃）；`direction/polarity` 枚举校验（非法值丢弃，防中文方向值同步业务库后 recommendBasis 失效）；字典写路径调用 `ExamBasisDict.invalidate()`（补 canonical 即时生效，不用重启）；`_merge_small_fragments` 邻居索引改 `enumerate`（原 `len(merged)+1` 估算可并错对象）。

### 审核链 + AI 预审（7 项）
陈旧 AI 建议双保险：重抽时 `graph_persist` 重置 `ai_*` 列 + 采纳时校验 `ai_reviewed_at >= updated_at`；**「回滚 AI 采纳」落地**（`POST /knowledge/kg/ai-adopt-rollback` + 前端按钮，退 pending + 清血缘 + 业务失效，此前文档承诺但无实现）；`update_kg_node/relationship` status 枚举校验 + pending→active 记 `reviewed_by='human'` 血缘（关死无审计绕闸）；批量预审默认提示词加防注入声明；`merge_graph_nodes` 去重删除边纳入业务失效；confidence=0 不再吞成 0.5；显式空 ids no-op。

### 模板/整包链（6 项）
`default_template_id` 存在性+图谱类型校验，删模板清引用（原悬空 → 抽取 404 误导）；包 `dict_sources` 非空则 `categories` 不得为空（空白名单 = 中医挂西医码错配复活）+ 未知源编码拒绝；readiness 未知源改为 `warnings` 透传（原静默 continue）；节点属性编码三重校验（重复/格式/保留字，对齐关系属性标准）；`modelUtils.ts` 兜底分支 `relation_name` 笔误；删除死代码 `PackSettings.tsx`。

### 业务同步（1 项）
`sync_rules` 每条规则 SAVEPOINT（原逐条 catch + 末尾统一 commit，任一叶失败 → Oracle 残留缺叶规则）。`sync_standards`/`sync_graph` 每实体单条 DML，无部分落库风险，未加。

## 基础设施
`kg_nodes`/`kg_relationships` 的 `ai_*`/`reviewed_by` 列迁入 `store._ensure_tables`（原等 AiReviewService 首次构造才迁移，纯抽取部署会在重抽 UPDATE 上炸）。

## 遗留（第一批未修；其中 1、3、4 已在下方第二批解决）
1. 前端判定求值与后端 `judgment.py` 双实现分叉（refUpper 缺省语义、direction+lab 数值化仅前端有）——需先定单一实现口径再收敛。
2. 解析超时后的僵尸线程（外层 `wait_for` 300s 到点线程无法取消，继续持闸）——需改执行模型（进程池/取消语义），非一行修复。
3. 解析缓存无容量上限；`_rescue_stale_jobs` 多 worker 误杀（单进程部署下无碍）。
4. 全局提示词管理半成品（保存 API 无 UI、`rule_source_system` 缺 key）。
5. 61% active 节点无 dict_code——字典导入专项，数据工作非代码缺陷。

---

## 第二批（同日追加）——遗留清理 + 实跑发现

> 回归基线：pytest **492 passed**（较第一批 +21），前端 vitest **38 passed**（新增测试框架），`tsc` + `vite build` 通过。

### 判定求值收敛（口径：缺参考上限=待查，不得默认数值）
- `judgment.evaluate_judgment` 补 direction+lab 数值化分支（HIGH: value>上限 / LOW: value<下限，缺区间回落方向比对）——后端为权威实现。
- 新增 `POST /knowledge/generated-rules/simulate`：逐叶走后端求值，k_of_n / all_groups（组间 AND 组内 OR）与待查语义。
- 前端 `ruleEvaluator.evaluateLeaf` 对齐：refUpper 缺失 → `matched=null + 缺少参考上限`，删除 `Number(x||1)` 兜底。
- `rule_generation` 改调 `LLMClient.chat_json` 公开方法；`_cascade_to_rules` 加 LIKE 预过滤。

### 其余清理
- 并发门 on_success 补齐轻调用计量；图谱落库收尾并入主事务；`_rescue_stale_jobs` 改心跳 15 分钟阈值（多 worker 不误杀）。
- schema_compiler strict 模式嵌套对象补 `required`；`list_pending` 返回 total/has_more。
- 解析：docling 缺失时 fitz 失败页降级丢弃（dropped_pages 记录）不再整档硬失败；同页框表+无框表增量恢复；docling 内层超时钳制 < 外层-30s。
- 提示词：DEFAULTS 补 `rule_source_system`；保存接口 key 白名单校验（未知 key 400）。
- 前端：vitest 框架 + 38 例（ruleEvaluator/saveHelpers/graphTemplateGroups）；待审面板补行级 通过/拒绝、回滚失败提示、截断提示；系统设置新增「提示词」Tab（编辑/恢复默认/仅提交改动项）。

### 实跑（真实数据端到端，发现并修复 2 个新问题）
1. **`presence` 解析行被误删**（第一批 agent 编辑事故）：多类模板预筛 NameError 被 gather 吞成「识别结果为空」——样例文档 e2e 首跑失败暴露，已修复并复跑通过。
2. **本地 dist 不含新前端**：`backend/dist` 需从 `frontend/dist` 拷贝（Dockerfile :34 的约定），本地直跑服务会拿到旧包——已拷贝并在浏览器验证。

**实跑记录**（uvicorn 127.0.0.1:5285，共享开发库）：
- `e2e_smoke.py`：上传→解析→切片→FTS→抽取（18 节点/17 关系全 active）→资产库→同步 dry-run，12s 全绿。
- 真实 PDF（中国高血压防治指南）：**514 节点（244 active）/405 关系（301 active）**，45s 完成。
- 审核闭环：AI 预审（14 approve/6 uncertain）→ 采纳 14 节点+4 关系 → **回滚 14+4 精确恢复** → pending 回到 50/11。
- 规则链（STEMI 溶栓共识）：标准幂等（8 skipped）；LLM 新起草 4 条组合规则；`simulate` 全命中 triggered=true / 缺参考上限=「缺少参考上限」待查语义正确。
- UI 浏览器验证：图谱资产/待审核面板（回滚按钮+行级操作+批量处理）、系统设置 5 Tab（新增提示词）、无报错。
- 端点抽检：simulate/prompts(400 on bad key)/rollback/readiness/pending(total/has_more) 全部 200 且语义正确。

### 仍不到 10 分的原因（非代码缺陷）
1. 61% active 节点无 dict_code——需要导入字典数据（运维专项，闸门与告警已就绪）。
2. percentile≈ULN 的临床口径、判定求值是否全部走后端——产品决策。
3. 解析超时后线程仍持闸至内层超时（已钳制窗口 ≤270s）——根治需进程池隔离，风险大于收益。

---

## 第三批（同日晚）——用户复查复现问题修复

> 回归基线：pytest **503 passed**、前端 vitest **41 passed**；四个复现场景在活服务上重演验证通过。

| # | 复现问题 | 根因 | 修复 |
|---|---|---|---|
| 1 | AI 撤回一个节点把另一篇文档的关系也退回待审；业务库失效失败仍显示成功 | `rollback_ai_adopted` 里 `node_ids=[X]` 时关系表落到**无过滤分支**（跨全库撤）；失效异常被吞 | 范围纪律重写（对侧显式指定→本侧不动）；失效未确认时响应 `invalidation_failed + invalidation_detail`，前端 `message.warning` |
| 2 | 10 页 PDF 只读到 1 页质量检查仍通过，缺页不阻止抽取 | 丢弃页被计入 effective_coverage 补到 1.0 豁免一票否决 | 丢弃占比 >30% 硬失败；`submit_extraction` 拦截非 parsed 文档（failed/parsing 状态 400） |
| 3 | 规则写入失败撤销也失败时仍继续提交，业务库留半条规则 | `ROLLBACK TO SAVEPOINT` 失败被 `except: log` 吞掉后照常走末尾 commit | 回滚失败→事务毒化：停止处理、整体回滚、`status=error` + 原因 |
| 4 | 重启后中断任务显示运行中被复用；B、A 顺序提交查不到原任务 | 心跳阈值 15min vs 20s 心跳（滞留窗口内被当活任务复用）；幂等键只排查询侧未排写入侧，且按字符串精确比较 | 阈值 90s；复用只认心跳新鲜任务；写入与比较都按集合（排序）口径，兼容存量行 |
| 5 | 新库直接删模板报错 | `graph_template_groups` 未建表时 UPDATE 报 no such table | sqlite_master 存在性守卫 |
| 6 | 恢复默认提示词后旧值回弹 | 「恢复默认」只重置本地文本框，DB 覆盖行还在 | `DELETE /api/prompts/{key}` + 前端恢复默认调删除 |
| 7 | 待审超上限无提示 | 前端读 `total` 字段，后端给的是 `total_nodes/total_rels` | 字段对齐（求和显示） |
| 8 | 页面与后端同输入试算结果不同 | 前端 evaluateRule 纯 k_of_n，后端 all_groups=组间 AND 组内 OR | 前端补全分组语义（与后端 simulate 同口径），vitest 钉住 |

**活服务重演验证**（127.0.0.1:5285）：单节点撤回 nodes=1/rels=0 且其他 ai 关系原封不动；提示词覆盖→删除→默认不回弹；pending 返回 total_nodes/total_rels/has_more；all_groups 语义前后端测试双向钉住（库中暂无该类规则，无线上样例）。

---

## 第四批（同日）——用户二次复查复现问题修复

> 回归基线：pytest **509 passed**、前端 vitest **41 passed** + tsc + build；撤回/交集/包隔离在活服务重演通过，规则详情抽屉（后端试算接线）浏览器验证无回归。

| # | 复现问题 | 根因 | 修复 |
|---|---|---|---|
| 1 | 失效调用指向不存在的模块；再点撤回不会重试已退回的数据；同时传文档+节点可撤到文档外 | ①`assets.py` 相对导入 `.business_sync_service` 解析到不存在的模块，ImportError 被吞——**业务失效从未真正执行过**；②本地先翻状态，失效失败后二次撤回匹配不到那批行；③ids 分支不受 doc_id 约束 | ①导入改绝对路径（Oracle 失效首次真正跑通）；②**失效优先**：已映射实体先确认失效成功再翻本地状态，失败时行保持 active+ai（整批可重试），新增 `force` 运维出口；③ids ∩ doc_id 交集 |
| 2 | 整批撤销后仍记录「已写入」数量与同步日志 | 毒化路径只回滚不纠计数 | 计数归零 + 清空 sync_log 条目（提交未发生不得留痕） |
| 3 | 10 页读到 7 页（30% 缺页）仍可继续；页面不告知缺了哪几页 | 阈值 30% 边界放行；缺页明细未透出 | 阈值收紧到 **>20% 硬失败**；`get_document` 从解析元数据透出 `dropped_pages`/`source_page_count`，文档列表黄标「已解析·缺页 N」+ tooltip 列明页码 |
| 4 | 两包共用模板时选包 B 复用包 A 任务；过期任务不再复用但一直显示运行中 | 匹配器不含 pack_id；rescue 只在启动跑一次 | 匹配加 `pack_id IS ?`（严格包归属）；读路径（get_job/list_jobs/list_history）30s 节流清扫，90s 心跳过期即结算 failed |
| 5 | 页面仍用本地试算，缺参考区间时与后端结果不同 | 抽屉仅调本地 evaluateRule | 抽屉改为**防抖调后端 `/generated-rules/simulate`**（后端 judgment.py 权威），本地预览仅作后端不可用兜底 |

**活服务重演**：带同步映射节点撤回——Oracle 失效真实执行成功后本地翻 pending（导入修复前该路径从未跑通）；force 跳过失效标记 `invalidation_skipped`；doc+节点交集只撤文档内 1 个节点、文档外节点原封不动；同模板下 disease/tcm 两包各起独立任务、同包第二次提交 `reused=true`。

---

## 第五批（2026-11-27）——规则与标准质量闸、口径归属、未入图节点落字典

> 背景：真实数据审计发现，同步时的自动确认把没审过的规则草稿直接推到业务库（11-26 14:31 起草 3 条 pending，14:38 同步即生效），15 条草稿约 4 成应拒绝；判定口径按整句首个数字误判；未入图节点被物理清除后名称无从追溯。本批保留「同步即确认」，改为**过得了质量闸才自动通过**。

| # | 问题 | 根因 | 修复 |
|---|---|---|---|
| 1 | 未审规则随同步直接生效 | `_sync_bundled_standards_and_rules` 对范围内 pending / stale 一律 `SET status='active'` | 自动确认改走质量闸（`RuleGenerationService.auto_confirm` / `BasisStandardService.auto_confirm`）。规则看三处：自身（说明写「任一」结构却是全部满足）、上游依据边（存在、已入图、`role=DIAGNOSTIC`）、引用的单项标准；标准看口径类型、引句是否标题行、归属是否存疑。被拦的留待审、不推送；通过的记 `reviewed_by='auto'`。人工通过 / 修改 / 驳回记 `human` 并加锁，模型重跑与自动确认都不再改动 |
| 2 | 系统自动通过的条目后来出了问题仍在生效 | 只在确认那一下过闸 | 每次同步前，已生效且不是人工锁定的条目重新过闸，过不了的退回待审（返回 `auto_revoked`）；标准退回时引用它的规则一并退回 |
| 3 | 检查项「病理性Q波」被判成「99 百分位」，CK-MB「至少 2 倍上限」被判成「升高」 | `judge_from_quote` 取整句首个数字；倍数正则只认「超过 / 大于…倍」 | 阈值只认含指标名（或别名）的分句及紧随其后的延续分句；排除统计 P 值和年龄；检查所见不识别百分位 / 倍数，人工也不能设；倍数补「至少应是…上限的 N 倍」「达正常上限 N 倍」 |
| 4 | 规则要求肌钙蛋白、肌钙蛋白I、肌钙蛋白T 三项同时升高，模型说明却写「任一即可」 | 互替指标分散在不同组，分组只靠模型输出 | 同族替代指标（同干、尾部不是方向词）自动归入同一组（组内 OR）；只有互替指标的组合不生成规则；其余意图与结构不符的草稿打 `or_intent_mismatch`，拦住自动确认 |
| 5 | 多篇文档共享一条依据边时，标准每轮被改写引句并置 stale | 重起草一律覆盖引句 | 口径没变不改写引句；人工锁定的口径不被重起草覆盖（原文变且识别出不同口径时，只把已生效的退回待审，锁保留） |
| 6 | 标准改口径后规则叶子变了，引句和试算基线还是旧的 | `_cascade_to_rules` 只改叶子 | 级联时一并重算 `evidence_texts`、`test_case_json`、`content_hash`；叶子真的变了，已生效的规则一律退回待审 |
| 7 | 归属判断误报（「LVEF≤40% 或心力衰竭的 STEMI 患者」被当成别的病种） | 只看「X 患者」里有没有当前病种名 | 改查疾病词典：片段（按 或 / 和 / 的 拆开）是当前病种的名字、节点别名或词典同码别名才算说自己；只有认得出是词典里的另一种病才标记；没有词典时不做这项判断 |
| 8 | 未入图节点被清除后名称丢失；删文档后候选变成无出处的僵尸 | 落库 Pass 3 与挂靠重算直接删除；删文档只级联出处 | 清除前把名称落成字典候选（`collect_document(..., conn=, include_persisted=False)`），字典里有的词不会重复成候选；删文档时清理无出处、未审、未发布的候选 |
| 9 | 每次规则同步每条规则报 `ORA-00900` | oracledb thin 模式下 `RELEASE SAVEPOINT` 必报错（日志 24 次） | 不再显式 RELEASE（同名 SAVEPOINT 在下一条规则前重建、提交时自动释放）；失败时的回滚路径不变 |

**页面**：规则中心和图谱页内嵌的规则 / 标准表，状态列显示「系统自动通过 / 人工通过」和未自动通过的原因；试算抽屉对化验项偏高 / 偏低只发真实的参考上限，前端本地预览与后端同口径（缺区间看化验单的方向标记，标记也没有才待查）。

**验证**：pytest **668 passed**；前端 vitest 46 passed + tsc + build。真实库副本重演：e2e 快照 12 条规则里 4 条被拦在待审（含「病理性Q波 99 百分位」和两条「肌钙蛋白I 或 T → 心绞痛」），8 条自动通过；主库副本里 CK-MB 改判「≥2 倍上限」、病理性Q波改判「阳性」，「三项肌钙蛋白同时升高」那条规则退回待审。

**残留**：归属判断只覆盖引句里出现「X 患者」的写法；`ROLLBACK TO SAVEPOINT` 在真实 Oracle 上的行为未实测；规则页的每病 3 条上限、10 条候选截断、页码溯源尚未处理。


---

## 第六批（2026-11-27）——字典候选闭环、同义词校验、实例批量审核

| # | 问题 | 根因 | 修复 |
|---|---|---|---|
| 1 | 候选发布后已有的无码节点挂不上码 | `_rematch_sources` 只回写「无码且 pending」的节点，而无码节点几乎都是 active | 回写所有无码的来源节点；原先只因为缺码卡在待审的节点和依据边一并放行（`release_basis_gate`：去掉 `basis_no_dict_code` / `basis_endpoint_no_code`，挂得上主病种的转 active） |
| 2 | 「绑定已有词条」只在同一份文档里复用 | 复用查询要求出处属于当前文档 | 改为全局复用：任何文档里同类别、同写法、同标本作用域的无码节点直接挂上人定的编码 |
| 3 | 「心电图」被挂成「动态心电图」、「脑出血」被挂成「间脑出血」 | 匹配器第二档「名称是文档中出现的更长标准词的一部分」直接挂码，真实数据约四成是错挂 | 不再自动挂码：相近词条存进节点证据（`dictionary_suggestions`，标记 `dict_suggested`），作为可绑定的选项进入字典补充审核 |
| 4 | 同义词可以把字典里另一个编码的标准名改指别处（「血钾 → 钾」） | 新增时只查本地同义词表 | 同时查镜像字典：写法是别的编码的标准名或别名时报冲突、不写入 |
| 5 | 同义词页给检查所见补的别名 CDSS 认不到 | 同步只发布镜像里的别名 | 一并发布启用的本地 `exam_basis` 同义词 |
| 6 | 实例列表没有通过 / 驳回，驳回后无处恢复 | 只有 AI 采纳和同步两条确认路径 | 「有问题」视图里勾选后可批量「确认已选 / 驳回已选」；新增「已驳回」视图和「撤销驳回」（`POST /knowledge/kg/review-restore`），撤销后挂得上主病种的直接恢复已入图；待确认的节点状态列显示「待确认」；已驳回的条目不能审核或同步 |

**验证**：pytest **676 passed**；前端 vitest 46 passed + tsc + build。用数据库副本起临时后端，在浏览器里走了一遍：驳回 3 个待确认节点后进入「已驳回」视图（只剩「删除」操作、同步按钮禁用），撤销驳回后 3 个节点回到「有问题」；规则中心里「病理性Q波 99 百分位」显示「待审核 · 待人工确认：口径与指标类型不符」。

**残留**：AI 建议的新词仍会直接进镜像；同一概念挂两套编码没有提示；候选页没有批量操作。

---

## 第七批（2026-11-27）——AI 审核血缘与可撤销、候选批量操作、同义词卫生

| # | 问题 | 根因 | 修复 |
|---|---|---|---|
| 1 | 单节点 AI 核对的建议采纳后不留 AI 血缘，「回滚 AI 批量采纳」撤不到 | 「采纳并保存」和「回填后保存」走通用的节点更新接口，记 human | 保存时带上仍是 AI 建议原值的字段（`ai_adopted_fields`，人工改过的不算），后端记 `reviewed_by='ai'`、`ai_verdict='approve'`，可用回滚整批撤回 |
| 2 | 关系 AI 审核点「删除」是物理删除，撤不回，还可能连带删掉正在审核的节点 | 走通用删除接口并触发「未挂接即删除」 | 新端点 `POST /knowledge/kg/nodes/{node_id}/ai-review-apply-relations`：建议删除改为驳回（`reviewed_by='ai'`，可在「已驳回」撤销），端点节点失去挂靠时退回待审并标「未挂接」，正在审核的节点受保护；确认和修订记 AI 血缘。节点重新挂上主病种时自动去掉「未挂接」标记 |
| 3 | 批量预审里模型失败的批次被静默跳过 | `_review_items` 吞掉异常只打日志 | 响应带 `failed_batches`，页面提示失败的批数；关系预审的输入补上原文引句 |
| 4 | AI 判为「存疑」的条目没有筛选和批量出口 | 列表不能按 AI 结论筛选，下拉只有确认和拒绝 | 「有问题」视图新增「只看 AI 存疑」；下拉新增「AI 存疑的批量确认 / 批量驳回」 |
| 5 | 两个 AI 审核提示词硬编码 | 直接写在服务里 | 接进提示词配置：`ai_review_node_system`、`ai_review_relation_system`，设置页可改 |
| 6 | 字典补充审核只能逐条点 | 没有批量接口 | `POST /dict/candidates/review-batch`、`/publish-batch`；页面加行选择和批量操作条（交业务维护、驳回、发布为本地同义词、新增本地检查所见、批量发布），逐条显示成功与失败原因 |
| 7 | AI 按病种建议的新词直接进镜像字典 | 采纳时 `is_new_term` 直接写镜像 | 改为生成一条检查所见的待审候选，审核通过并发布后才进镜像；该词想一起加的同义词这次跳过，响应里用 `deferred_synonyms` 列出（原 `new_terms` 字段取消）；删文档的候选清理不误删这类候选 |
| 8 | 同一标准名在字典里有多个编码时，同义词会分散到两套码上 | 新增和列表都不提示 | 新增和列表返回 `alt_codes`，页面提示并列出另有的编码 |

**验证**：pytest **691 passed**；前端 vitest 50 passed + tsc + build。用数据库副本起临时后端，在浏览器里走了一遍：候选页勾选 3 条、批量「交由业务维护」执行后从待审列表消失；实例页「有问题」视图出现「只看 AI 存疑」，勾选后只剩存疑节点；AI 批量预审下拉出现两项存疑操作；设置页的提示词页签列出两个新提示词并预填默认值。关系 AI 审核的采纳界面没有在浏览器里点过，只有后端测试覆盖。

**残留**：`alt_codes` 只能识别标准名完全相同的多码（镜像里 33 组，当前 98 条同义词没有一条命中）；「钾 / 血钾」这类同概念不同名的，字典里没有联系字段，程序判断不了，需要在业务字典里定一个主码。AI 建议删除的关系如果已经同步过业务库，要到下次同步才失效。页面测试仍然只有纯函数（新增 `adoptedAiPatchKeys` 的 4 个用例）。


---

## 第八批（2026-11-27）——实例列表 SQL 分页

| # | 问题 | 根因 | 修复 |
|---|---|---|---|
| 1 | 实例主列表每次请求 `SELECT *` 拉全表，节点上万后列表打开明显变慢 | 筛选、排序、分页全部在 Python 内存里做 | `list_kg_nodes_page` 把状态 / 标签 / AI 结论 / 关键词（名称与编码列）/ 排序 / LIMIT OFFSET 全部下推到 SQL；已同步视图的 id 集合用 `TEMP TABLE ... WITHOUT ROWID` 连接，避开 IN 列表的参数上限 |
| 2 | 顶部统计靠遍历全表节点计数 | 计数在筛选循环里顺带累加 | 统计改为 `COUNT(*)` 加一次轻量扫描（synced/unsynced/存疑计数需要逐行判断同步映射，保留一次 `SELECT status, label, ai_verdict, id`） |
| 3 | 关键词搜索按属性里的 code 字段模糊匹配会误伤 | 旧实现把 `properties_json` 里的 code 值算进编码 hay | 关键词只搜 name、`dict_term_code`、`code` 三列；`_extract_node_code` 兜底的 `icd10` 等 props 键不再参与搜索（页面搜索框提示词是「搜索实体名称或编码」，语义不变） |
| 4 | 排序依赖 Python 多级稳定排序 | — | SQL `ORDER BY` 等价改写：有码优先（`dict_term_code`，空则 `code`）→ 质量分降序 → 字典码优先 → 疾病优先 → 时间倒序 → `_rowid_` 稳定并列序 |
| 5 | 无 `(status, label)` / `(status, quality_score)` 组合索引 | — | `store.py` 幂等补建两个索引 |

**来源文档语义说明**：按 `source_doc_ids_json` 过滤来源文档时，旧实现解析 JSON 后逐个比对；新实现用 `LIKE '%"doc_id"%'` 粗筛，对格式异常的存量数据不再强制解析（页面行为一致）。已驳回视图的顶部统计仍按在库 active/pending 计数。

**验证**：对拍脚本在种子数据上跑 17 个场景（分页、各状态视图、标签、关键词、排除、来源、AI 结论、include_summary=false），新旧行为逐项一致；万节点（1 万节点 + 2 万关系）基准：默认页 171ms → 39ms（4.4×），第 500 页 182ms → 56ms（3.3×），各场景 2.4×–4.4×，输出与旧实现一致。后端全量测试通过。


