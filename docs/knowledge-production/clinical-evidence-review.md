# 治疗关系证据复核

## 审核页面

在图谱节点的关联关系中，使用「证据待核」查看部分支持、证据不足、存在冲突和未验证的关系。展开后，对照原文核实方案、对象、适用人群、限定条件、推荐方向及等级。若有备选陈述，分别检查每条的条件与出处。

- 「已入图」表示图谱状态为 active。「证据可用」还要求两端已入图，并且证据检查通过或经逐条人工确认。
- 「直引初筛」是独立的引文检索视图，便于查找两端名称同时出现的原句。它不决定同步资格。
- 普通编辑、批量审核和 AI 采纳不会消除证据隔离。修改已验证陈述的属性后需要重新核对。
- 「确认当前陈述」和「确认备选陈述」会将所选的一条作为此关系的业务陈述。只在原文支持所有字段时确认。记录已变化时需刷新页面。其他陈述和确认前的内容保存在本地审核历史中。

当前业务关系按两端实体和关系类型识别。同一治疗三元组在同一文档或多篇指南中有不同条件、引文或等级时，系统保留各自的陈述并暂停自动放行。人工选择其中一条不会把其他条件拼入该条。若业务需要同时执行多组条件，应先扩展业务端的关系标识与消费逻辑。

## 数据与处理范围

- 字典仍用于术语归一和挂码。语义抽取只在当前片段中按名关联方案。同码重定向、同义合并和持久化归名阶段保留不同陈述。
- 关系的 `evidence_json.support_status` 存储证据判定。`scope` 保留条件、人群及识别到的分层、比较符、数值和单位。`scope_heading` 记录用到的就近标题。`unreviewed_claims` 存储其他陈述，含独立的属性和可定位的引文位置。人工确认写入 `review_history`。
- `SUPPORTED` 表示通过当前检查或已人工核对。`PARTIALLY_SUPPORTED`、`INSUFFICIENT`、`CONFLICTED`、`UNVERIFIED` 均不进入自动同步。规则检查只能发现部分异常，无法证明医学结论正确，也不从自由文本自动推导完整的逻辑表达式。
- 原有治疗方案、用药、相关剂量、操作推荐等关系缺少新版判定时按未验证处理。其他历史关系沿用已有审核策略，查询时标为 `LEGACY`，不列入「证据可用」。不批量改写历史审核记录，也不撤回已同步的业务数据。
- 新版图谱缓存键为 g-v12，切片版本为 22。刷新页面不会重新执行抽取。需要重抽时，先在副本对照历史数据和人工审核记录，确认范围和召回情况。

## 治疗关系复核

1. `scope.constraints` 保存指标与比较符、区间、时间窗、例外以及显式的且或关系和括号层次。混合且或又没有明确分组时转人工。数值和单位只做有限的文本归一，不做单位换算或自由文本逻辑推理。
2. 同层治疗小节分开抽取。长推荐表尽量按行拆分并重复表头，超过单次预算的整行保留在原切片中供查验。四列表格只允许同一行的首列限定和末两列等级相互关联。引文有多种上下文、遗漏前后条件或位于流程图中时转人工。流程图只列出已确认的直接连线，不能自动推断多跳路径。
3. 在模型设置中填写「治疗关系复核模型」可增加独立的第二次核对。配置键为 `graph_claim_review_model`，默认空值关闭。复核通过现有模型服务发送引文、邻近原文、关系两端和属性，启用前应确认服务适用于这批文档。每批最多 6 条，最多同时处理 2 批。抽取缓存命中时也会重新复核，调用会增加用量。复核结果只会收紧自动放行条件，任何缺失、重复、格式错误、超时或不确定结论均需人工核对。
4. `verification` 保留模型、结论和理由。备选陈述带有自己的属性、定位信息、复核结果和疑点。人工确认后其他陈述留在 `other_statements` 中，可再次核对并切换。切换会替换当前业务陈述，历史写入 `review_history`。修改属性将清除过期的模型结论。
5. 旧数据需要另行在副本上重抽才会有新的证据判定。只读初筛或重新打开页面不会改变原记录。

## 人工标注和离线评测

在 backend 目录使用以下命令。第一条运行合成回归集，第二条只读导出当前已入图的治疗关系，文件已存在时拒绝覆盖。最后一条读取人工裁定后的文件。

```powershell
.venv/Scripts/python.exe scripts/evaluate_clinical_scope.py
.venv/Scripts/python.exe scripts/evaluate_clinical_scope.py --database data/sqlite/zoe_cdss_knowledge.db --export review.csv
.venv/Scripts/python.exe scripts/evaluate_clinical_scope.py --cases adjudicated.csv
```

- 标注表为 UTF-8 CSV。保留 case、document、page、heading、type、start、end、quote、condition、population、recommendation_class、evidence_level 原值。建议两名审阅者独立判断后裁决分歧。仅当原文和章节完整支持关系方向、对象、方案归属、人群、条件及所列等级时填 expected 为 1。缺失重要限制、仅部分支持、矛盾或证据不足均填 0。notes 记录理由。未完成裁决的行保持空白，评分程序会拒绝缺失标签。
- 评测范围为对已抽出的陈述执行 `relation_support_flags`。阳性表示该项检查未发现疑点。precision 衡量通过初筛的陈述中完整支持的比例，recall 衡量标注为完整支持的陈述中通过初筛的比例。它不能评估原文中漏抽的条目，也没有运行字典挂码、完整来源定位、独立模型、节点状态或最终同步检查。
- 合成集用于防止已知问题回归。正式验收需要按文档留出未参与调参的样本，另外逐页标注应抽关系并核对缺失情况。建议分别统计正文、表格和流程图，单列方案归属、适用人群、限定条件及等级错误。

## 上线前盘点

在 backend 目录运行只读脚本。传入业务环境对应的知识库 SQLite 一致性副本。脚本不连接 Oracle，不触发建表、回填、发布或同步。

```powershell
.venv/Scripts/python.exe scripts/audit_therapy_rollout.py --database data/sqlite/zoe_cdss_knowledge.db
```

- `active_therapy` 为已入图治疗关系总数，`evidence_blocked` 包含全部证据隔离的已入图治疗关系。`legacy` 只统计缺少判定的存量记录。`legacy_human` 和 `legacy_published` 可能重叠，`legacy_locked` 是二者并集。发布范围采用已同步且未撤回的批次明细。
- `legacy_with_sync_mapping` 是仍有本地同步映射的历史关系数。它不能证明业务库中该关系当前生效。上线前应由审核团队核实这批记录及已发布批次，确认重抽范围、人工复核量及已同步内容处理方式。升级不会撤回已同步记录。
- 在副本上重抽并对比盘点结果。锁定的旧治疗关系只有在新旧均为 active、同一文档且只有一个来源、属性与引文一致、已有位置字段一致、重新精确定位成功、没有质量标记或其他备选，且新证据通过检查时才补记证据支持。原证据保留在 `legacy_recheck.previous`。已有显式未验证、冲突或部分支持判定不会由这条兼容逻辑转正。
- 不同来源的条件、等级或引文不同会触发人工核对。重复聚合只保留现有来源的备选陈述。确认时随陈述切换文档、章节、位置及属性，旧令牌失效。已确认后新增不同陈述会再次隔离。
- 同步对账使用与默认关系同步相同的证据检查。已入图但被隔离的数量单列为 `relationships.evidence_blocked`，其中仍有映射的条数记入 `blocked_synced`，不会进入待推送或孤立映射统计。按文档对账时包含共享来源，所以各文档统计可能重叠。
- 发布预检将未被引用的隔离关系记入 `unsupported_relationships_excluded` 并排除。启用的标准或规则引用已入图但证据不通过的关系时，分别返回 `unsupported_standard_edge`、`unsupported_rule_edge`，附关系 ID 和判定。缺失或未审核的关系仍按原有断链检查处理。
- 常规关系视图仅对当前页做直引核对和确认令牌计算。按引文分组、直引初筛及全文搜索需要检查全量候选。未计算全量直引数量时省略 `literal_total`，前端隐藏该数量。

## 回归验证

在 backend 目录运行以下命令。测试使用临时数据和模拟模型输出。

```powershell
.venv/Scripts/python.exe -m pytest -q tests/test_therapy_rollout.py tests/test_semantic_verification.py tests/test_clinical_support.py tests/test_recommendation_spans.py tests/test_publish_pipeline.py tests/test_counter_evidence_gates.py
```

重点覆盖同码不同人群、跨章节同名方案、条件丢失、上下限变化、疗效不确定、正反向冲突、旧数据兼容、审核后再编辑、过期确认以及发布和同步选取。
