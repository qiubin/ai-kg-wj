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
