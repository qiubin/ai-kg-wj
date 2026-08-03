# Validation Report

验证时间：2026-07-02

## Backend

命令：

```bash
cd backend
rm -rf data
python -m compileall app scripts
python scripts/e2e_smoke.py
```

结果：通过。

覆盖流程：

- FastAPI 应用导入
- `/health` 健康检查
- 上传 Markdown 示例文档
- 本地 fallback 解析
- 切片生成
- 向量索引写入
- RAG 检索
- RAG 问答
- 引用来源返回
- 新增检索验证用例
- 运行 TopK 验证

关键断言：

- 检索结果非空
- Top1 命中 `二甲双胍禁忌` 切片
- 问答结果包含 citation
- 验证用例命中文档
- 验证用例命中关键词

输出：

```text
E2E_OK_RELEVANCE_OK
```

## Frontend

命令：

```bash
cd frontend
npm ci
npm run build
```

结果：通过。

说明：Vite 构建成功。存在一个常规 chunk 体积提示，主要来自 Ant Design 依赖，不影响 MVP 运行。
