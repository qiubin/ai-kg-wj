# Zoe CDSS Knowledge (Zoe CDSS Knowledge) 业务模块架构指南 (NotebookLM 规范文档)

> **文档说明**：本指南专为 NotebookLM / 大模型知识库分析与播�?研讨生成而设计。全文按**业务模块**进行深度解耦拆解，详细说明了各模块的职责、核心组件、代码链路、数据流转、数据模型及容灾 fallback 机制�?
---

## 目录
1. [模块一：文档管理与智能解析模块 (Document Management & Ingestion)](#1-模块一文档管理与智能解析模�?
2. [模块二：向量索引�?RAG 检索问答模�?(Vector Indexing & RAG QA)](#2-模块二向量索引与-rag-检索问答模�?
3. [模块三：网络爬虫与数据采集模�?(Web Crawler & Data Harvesting)](#3-模块三网络爬虫与数据采集模块)
4. [模块四：结构化知识抽取与图谱人机审核模块 (Knowledge Extraction & Human-in-the-Loop KG)](#4-模块四结构化知识抽取与图谱人机审核模�?
5. [模块五：系统配置与自动化端到端评测模�?(System Config & E2E Evaluation)](#5-模块五系统配置与自动化端到端评测模块)

---

## 1. 模块一：文档管理与智能解析模块

### 1.1 模块职责与业务场�?负责知识库源文档的接收、存储、多格式文本解析（PDF, DOCX, Markdown, TXT, CSV, JSON 等）以及智能切片（Text Chunking）。为后续的向量化与结构化知识抽取提供标准化的文本块输入�?
### 1.2 核心组件与代码映�?- **API 路由�?*：[documents.py](file:///e:/work/zoe-cdss-knowledge/backend/app/api/documents.py)
  - `POST /api/documents/upload`：源文件上传
  - `POST /api/documents/{doc_id}/parse`：触发文档解析与切片
  - `GET /api/documents/{doc_id}/chunks`：获取文档切片列�?- **业务服务�?*�?  - [document_service.py](file:///e:/work/zoe-cdss-knowledge/backend/app/services/document_service.py)：文档生命周期管理与解析调度
  - [chunk_service.py](file:///e:/work/zoe-cdss-knowledge/backend/app/services/chunk_service.py)：按字符�?重叠�?语义段落进行文本分块
- **客户端适配�?*�?  - [parser_client.py](file:///e:/work/zoe-cdss-knowledge/backend/app/clients/parser_client.py)：多格式文档解析适配�?
### 1.3 容灾 Fallback 设计
```text
[文档解析请求]
     �?     �?是否有外�?PARSER_API_URL�? ├── �?──> 调用云端解析服务 (支持 Markdown/Pages/Tables 格式)
 └── �?──> 本地 Fallback 解析�?(基于 python-docx / pypdf / utf-8 文本提取)
```

### 1.4 数据结构与存�?- **SQLite �?`documents`**：记�?`id`, `filename`, `content_type`, `file_path`, `status` (`uploaded`/`parsed`/`indexed`), `chunk_count`�?- **SQLite �?`chunks`**：记�?`id`, `document_id`, `chunk_index`, `content`, `token_count`, `metadata`�?
---

## 2. 模块二：向量索引�?RAG 检索问答模�?
### 2.1 模块职责与业务场�?提供知识库的向量检索与大模型问答能力。用户发起提问时，基于语义相似度从向量库中匹�?Top-K 上下文切片，组装 Prompt 提交�?LLM 生成精准回答，并附带溯源信息（Citations）与追踪 ID（`trace_id`）�?
### 2.2 核心组件与代码映�?- **业务服务�?*�?  - [vector_service.py](file:///e:/work/zoe-cdss-knowledge/backend/app/services/vector_service.py)：向量索引构建、持久化与余弦相似度检�?- **客户端适配�?*�?  - [embedding_client.py](file:///e:/work/zoe-cdss-knowledge/backend/app/clients/embedding_client.py)：文本向量化适配�?  - [llm_client.py](file:///e:/work/zoe-cdss-knowledge/backend/app/clients/llm_client.py)：OpenAI 兼容格式的大语言模型适配�?
### 2.3 容灾 Fallback 设计
1. **Embedding 双轨设计**�?   - 配置 `EMBEDDING_API_URL` 时调用通用模型 API�?   - 未配置时使用**本地字符 Bigram 离散 Hash 向量算法**，生成定长离散向量，实现 0 外网依赖下的闭环测试�?2. **Vector DB 双轨设计**�?   - 优先使用持久化向量数据库 `ChromaDB`�?   - 环境缺失 Chroma 时自动降级为**本地 JSON 文件向量存储引擎**（支持内存中相似度计算与 JSON 文件持久化）�?3. **LLM 回答双轨设计**�?   - 优先调用外部 LLM API�?   - 未配�?API 时自动降级为**抽取式回答引�?*（直接提取相关度最高的内容作为回答）�?
---

## 3. 模块三：网络爬虫与数据采集模�?
### 3.1 模块职责与业务场�?针对外部网站、医疗指南库或公开知识库网站进行网页抓取，抽取正文文本，并自动转换为系统标准的 Document 实体，实现外部知识的批量自动入库�?
### 3.2 核心组件与代码映�?- **API 路由�?*：[crawler.py](file:///e:/work/zoe-cdss-knowledge/backend/app/api/crawler.py)
  - `POST /api/crawler/tasks`：创建爬虫任�?  - `POST /api/crawler/tasks/{task_id}/run`：异�?同步执行抓取任务
  - `GET /api/crawler/tasks/{task_id}/results`：查看抓取到的网页数据列�?- **业务服务�?*�?  - [crawler_service.py](file:///e:/work/zoe-cdss-knowledge/backend/app/services/crawler_service.py)：网络请求发送、HTML 标签清洗、正文提取与任务状态更�?
### 3.3 数据流向
`外部 URL 列表` ──> `HTML 抓取` ──> `正文提取` ──> `生成 Document` ──> `管道自动调度（解�?-> 切片 -> 向量化）`

---

## 4. 模块四：结构化知识抽取与图谱人机审核模块

### 4.1 模块职责与业务场�?基于可配置的领域知识模板（Knowledge Template）和图谱模板（Graph Template），利用 LLM 从非结构化切片中提取结构化知识条目（实体、属性、规则）与知识图谱三元组（实�?关系-实体）。提�?*人机协同（Human-in-the-Loop�?*的审核工作流，审核通过后再正式入库�?
### 4.2 核心组件与代码映�?- **API 路由�?*：[knowledge.py](file:///e:/work/zoe-cdss-knowledge/backend/app/api/knowledge.py)
  - `POST /api/knowledge/templates`：管理知�?图谱抽取 Schema 模板
  - `POST /api/knowledge/extract`：发起结构化抽取任务
  - `POST /api/knowledge/graph/approve`：人工审核通过图谱节点与关�?  - `POST /api/knowledge/graph/reject`：人工驳回图谱节点与关系
  - `GET /api/knowledge/generated`：查询已生成/暂存的数据列�?- **业务服务�?*�?  - [knowledge_center_service.py](file:///e:/work/zoe-cdss-knowledge/backend/app/services/knowledge_center_service.py)：模板引擎、结构化提取逻辑、图谱暂存区（Staging）管理及人机审核级联更新
  - [knowledge_sync_service.py](file:///e:/work/zoe-cdss-knowledge/backend/app/services/knowledge_sync_service.py)：结构化数据与向量库/图数据库同步

### 4.3 状态机与审核工作流
```text
[文档切片] + [图谱/知识模板]
         �?         �?(LLM 结构化抽�?
 ┌───────────────�? �?状�? pending �?(暂存�?Staging Data)
 └───────┬───────�?         �?    [人工审核]
   ├── Approve ──> 状态更新为 approved ──> 写入 SQLite 节点/关系�?& 同步向量索引
   └── Reject  ──> 状态更新为 rejected ──> 移出暂存�?```

---

## 5. 模块五：系统配置与自动化端到端评测模�?
### 5.1 模块职责与业务场�?管理系统环境参数（如 API Keys、模型名称、CORS 配置等），并内置自验证评测用例集（Eval Cases）与自动�?Smoke Test 脚本，确保系统在更新或离线部署后功能闭环与检索准确率达到要求�?
### 5.2 核心组件与代码映�?- **配置服务**：[config.py](file:///e:/work/zoe-cdss-knowledge/backend/app/api/config.py)、[config.py](file:///e:/work/zoe-cdss-knowledge/backend/app/core/config.py)
- **数据库基础设施**：[database.py](file:///e:/work/zoe-cdss-knowledge/backend/app/db/database.py)
- **自验证冒烟脚�?*：[e2e_smoke.py](file:///e:/work/zoe-cdss-knowledge/backend/scripts/e2e_smoke.py)
  - 自动运行全流程：`健康检�?-> 上传 -> 解析 -> 切片 -> 向量�?-> 检�?-> 问答 -> 评测用例执行`�?
---

## 总结：NotebookLM 核心导览要点 (Audio / Summary Prompts)

- **核心主题**：医疗与通用知识生产工程平台 (Zoe CDSS Knowledge)�?- **架构特点**：FastAPI 后端 + React 前端，采�?*防腐�?(Adapter Pattern)** 实现外部 API（解�?Embedding/LLM）与本地算法 (Fallback) 的无缝切换�?- **关键数据�?*：`源文�?-> �?本地解析 -> 智能切片 -> 多模态向量索�?-> RAG 检�?-> 带溯�?LLM 问答 -> 人机协同图谱审核`�?
