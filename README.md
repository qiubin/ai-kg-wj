# Zoe CDSS Knowledge

一个面向知识生产的工程平台：React + TypeScript 前端，Python FastAPI 后端，网站爬取适配层，云端文档解析，SQLite 元数据，本地/Chroma 向量索引，知识模板管理，结构化知识抽取，图谱数据生成。

## 已实现范围

- 文档上传
- 云端解析 API 适配层
- 本地解析 fallback，支持 txt/md/csv/json/pdf/docx 的基础解析
- 文档切片
- Embedding 适配层
- 本地 hash embedding fallback，支持中文字符和 bigram，用于无外部 API 时验证闭环
- 向量索引
  - 优先使用 Chroma 持久化向量库
  - 未安装 Chroma 时自动使用本地 JSON 向量索引 fallback
- RAG 检索
- RAG 问答
- 引用来源
- trace_id
- 查询日志
- 检索验证用例
- React 管理端页面

## 暂不包含

- Oracle 自动同步
- Neo4j / GraphRAG
- 复杂权限
- 医疗规则引擎
- 病种解析推荐
- 批量合理性校验
- 业务系统正式替换

这些能力建议在 MVP 验证通过后再逐步接入。

## 项目结构

```text
zoe-cdss-knowledge/
├── backend/
│   ├── app/
│   │   ├── api/          # FastAPI 路由
│   │   ├── clients/      # 云解析、Embedding、LLM 适配层
│   │   ├── core/         # 配置
│   │   ├── db/           # SQLite 初始化
│   │   ├── schemas/      # Pydantic schema
│   │   └── services/     # 文档、切片、向量、RAG、验证服务
│   ├── scripts/          # 自验证脚本
│   ├── requirements.txt
│   └── .env.example
├── frontend/
│   ├── src/
│   │   ├── api/
│   │   ├── components/
│   │   ├── pages/
│   │   └── types/
│   ├── package.json
│   └── .env.example
└── docker-compose.yml
```

## 后端启动

```bash
cd backend
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

访问：

```text
http://localhost:8000/health
http://localhost:8000/docs
```

## 前端启动

```bash
cd frontend
npm install
cp .env.example .env
npm run dev
```

访问：

```text
http://localhost:5173
```

## 云端解析 API 配置

后端复制 `.env.example` 为 `.env`，配置：

```env
PARSER_API_URL=https://your-parser-api/parse
PARSER_API_KEY=your-key
```

云解析 API 适配契约：

请求：multipart form，字段名为 `file`。

返回支持三种格式之一：

```json
{"markdown":"# 标题\n内容"}
```

```json
{"text":"纯文本内容"}
```

```json
{"pages":[{"page_no":1,"text":"第一页文本","tables":[]}]}
```

如果不配置 `PARSER_API_URL`，后端会使用本地 fallback，方便先验证 MVP 闭环。

## Embedding 与 LLM 配置

不配置外部接口也能运行：

- Embedding：使用本地 hash embedding fallback
- LLM：使用抽取式回答 fallback

配置外部 API：

```env
EMBEDDING_API_URL=https://your-embedding-api
EMBEDDING_API_KEY=your-key
EMBEDDING_MODEL=your-embedding-model

LLM_API_URL=https://your-openai-compatible-chat-api
LLM_API_KEY=your-key
LLM_MODEL=your-chat-model
```

LLM 接口按 OpenAI Chat Completions 兼容格式调用。

## API 列表

```text
GET  /health
GET  /api/config

POST /api/documents/upload
GET  /api/documents
GET  /api/documents/{doc_id}
POST /api/documents/{doc_id}/parse
POST /api/documents/{doc_id}/index
GET  /api/documents/{doc_id}/chunks
DELETE /api/documents/{doc_id}

POST /api/rag/search
POST /api/rag/ask

POST /api/eval/cases
GET  /api/eval/cases
POST /api/eval/run
```

## 自验证

后端包含一个端到端自验证脚本，会自动执行：

```text
健康检查 → 上传示例文档 → 解析 → 切片 → 索引 → 检索 → 问答 → 新增验证用例 → 运行验证
```

运行：

```bash
cd backend
python scripts/e2e_smoke.py
```

看到 `E2E_OK_RELEVANCE_OK` 即通过。

## Docker Compose

```bash
docker compose up --build
```

启动后：

- 前端：http://localhost:5173
- 后端：http://localhost:8000

## 后续建议

MVP 跑通后，建议按这个顺序扩展：

1. 接真实云解析 API
2. 接真实 Embedding 和 LLM
3. 把本地向量索引切换为 Chroma / Qdrant
4. 增加 Excel/CSV 结构化知识导入
5. 增加 Oracle 只读同步
6. 增加合理性校验接口
7. 增加病种解析和辅助推荐
8. 最后再接 Neo4j / GraphRAG
