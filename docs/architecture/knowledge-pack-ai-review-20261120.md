# 知识整包 + AI 审核 + 全局 AI 助手 —— 2026-11-20 交付记录

> 性质：交付记录。三个特性一次落地：①图谱模板升级为「知识整包」（包 = 分组 + 字典域 + 默认模板）；②图谱数据 AI 预审（无医学专员场景的人机分工）；③系统级 AI 助手悬浮球。

---

## 1. 知识整包（Knowledge Pack）

**模型**：`graph_template_groups` 升级为包实体（加列 `categories_json` / `dict_sources_json` / `default_template_id` / `description`，幂等迁移）。「公共」组保持纯编辑分组。

| 环节 | 行为 |
|---|---|
| 抽取入口 | 文档页弹窗从「选模板」改为「选包」（`pack_id`）；后端解析包默认模板（`task_service.submit_extraction`），显式传模板可覆盖。旧版硬编码 `isDiseaseTemplate`（只放行 root=Disease）删除——**中医模板从此可抽取** |
| 字典域 | 包 `categories` 作为 `DictMatcher.match_nodes(category_whitelist=...)` 白名单贯穿 `extract_document → _extract_graph_with_llm → _persist_graph`：中医文档抽出的 Drug 不挂西医药品码 |
| 就绪度 | `GET /knowledge/template-groups/{id}/readiness`：包内每 category 镜像行数 + 源导入状态。抽取弹窗前置告警「字典未导入 → 节点整批 pending」 |
| 字典源注册 | 单一权威 `app/services/dict_sources.py`：8 个 Oracle 字典码表源 + 知识表源 `TCM_KNOWLEDGE`（`K_KNOWLEDGE TYPE=24`，2026-11 实测 28,820 条方剂/中成药；code=业务库 ID，别名从 CONTENT「别名」属性解析 + 名称剥《出处》派生） |
| 字典入口收纳 | `DictManager` 从设置页迁入包设置的「字典数据」Tab（按包源过滤）；业务库源词条**只读**（CRUD 403，权威在 CDSS），本地 category（exam_basis）保持可编辑 |
| 同步兼容 | `sync_graph_templates_from_biz_db.py` 回填 `management_group`（与前端推断同口径），模板归属不再漂移 |

## 2. AI 预审（ai_review_service）

- **纪律**：LLM 只建议不拍板。对 pending 节点/关系批量输出 `verdict(approve/reject/uncertain) + reason + confidence`，落 `ai_*` 列（kg 两表幂等加列），**不改 status**；幻觉防护：id 不在本批集合/verdict 枚举外一律丢弃；提示词可编辑（`ai_review_system`）。
- **采纳**：`POST /knowledge/kg/review-batch` 统一批量审核——人审传 ids / doc；AI 采纳传 `only_ai_verdict`（血缘记 `reviewed_by='ai'`，可整批回滚）。只改 pending，已定状态不复写。**范围语义**：单边 `node_ids` 不被 `doc_id` 裸扩散到关系表。
- **前端**：GraphData 加「待审核」视图（`PendingReviewPanel`）：AI 预审按钮、建议 badge + 理由 tooltip、存疑筛选（无专员时人只抽查 uncertain）、一键采纳/拒绝（二次确认）。
- **疾病贯通**：图谱页 Disease 行「规则」按钮 → `/rules?disease=<名>` 深链锚定规则台对应 bucket。

## 3. 系统级 AI 助手

- `POST /api/chat`：SSE 流式代理，复用系统模型配置（`LLMClient.stream_chat`，openai/anthropic 流式、responses 降级单次），固定助手系统提示词，只读问答。实测真实网关流式 OK。
- `AiAssistant` 悬浮球挂 `AppLayout`（全页面），历史存 localStorage。

## 4. 回归

- `pytest backend/tests`：408 passed（含新增 `test_ai_review.py` 7 项、`test_graph_template_groups.py` 包配置/就绪度用例）。
- `tsc --noEmit` + `npm run build` 通过。
- 端到端冒烟：包配置 → readiness → pending 视图 → 单边/批量/AI 采纳审核 → 非法 verdict 拒绝。

## 5. 已知边界

1. AI 预审逐批 20 条单次调用；大批量 pending 分多次点「AI 预审」。
2. `ai_auto_approve`（高置信自动 active）未实现，按需再加——当前默认全部走人工采纳。
3. 中医包默认模板需在模板页包设置里选一次（种子不含运行时模板 ID）。
4. 字典词条级编辑 UI 暂只有查询浏览；本地 category 的增改走 API（与改造前一致）。
