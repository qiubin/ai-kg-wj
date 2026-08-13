# Zoe CDSS Knowledge

一个面向医疗知识生产的工程平台：React + TypeScript 前端，Python FastAPI 后端，云端/本地文档解析适配，SQLite 数据库，知识模板管理，结构化知识抽取，图谱数据生成与人机审核。

---

## 核心功能与架构

- **文档管理与解析**：支持 TXT / MD / CSV / JSON / PDF / DOCX 文档上传、解析与智能切片。
- **知识模板管理**：内置 8 大预置结构化知识与图谱抽取模板（疾病知识、药品说明书、症状知识、治疗处置、手术知识、检验检查说明书、通用知识及 CDSS 医疗图谱模板）。
- **结构化抽取与图谱生成**：利用 LLM 自动提取实体、关系与知识结构，提供人机协同 (Human-in-the-Loop) 审核工作流。
- **轻量化设计**：无额外向量库依赖，全面提升镜像构建与部署速度。
- **一键打包部署**：使用统一入口，FastAPI 内置托管前端静态产物，支持全自动同步部署。

---

## 项目结构

```text
zoe-cdss-knowledge/
├── backend/
│   ├── app.py            # 后端统一启动入口 (python app.py)
│   ├── app/
│   │   ├── api/          # FastAPI 路由 (documents, knowledge, crawler, prompts, stats)
│   │   ├── clients/      # 云解析、LLM 适配层
│   │   ├── core/         # 配置 (config.py)
│   │   ├── db/           # SQLite 数据库管理 (database.py)
│   │   ├── schemas/      # Pydantic 类型 Schema
│   │   └── services/     # 文档解析、切片、知识中心、提示词服务
│   ├── data/             # SQLite 数据库与解析数据存储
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
├── Dockerfile            # 前后端一体化多阶段构建 Dockerfile
├── docker-compose.yml     # 容器编排文件
├── deploy.bat            # Windows 本地一键部署脚本
└── deploy.ps1            # 自动化同步部署 PowerShell 脚本
```

---

## 本地开发启动

### 1. 后端启动

```bash
cd backend
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env

# 直接运行 app.py 启动服务
python app.py
```

服务接口与文档：
* API 健康检查：`http://localhost:5185/health` (或 8000)
* Swagger API 文档：`http://localhost:5185/docs`

---

### 2. 前端启动

```bash
cd frontend
npm install
cp .env.example .env

# 启动开发服务器
npm run dev
```

前端网页访问地址：
* `http://localhost:5185`

---

## 服务器一键部署

项目中已配置自动化打包、SSH 传输与 Docker 容器更新脚本：

直接在项目根目录下**双击运行 `deploy.bat`**：

1. 脚本会自动打包本地代码与 `backend/data` 数据库及解析产物。
2. 自动上传至目标服务器 (`192.168.8.94`) 的 `/zoesoft/zoe-cdss-knowledge` 目录。
3. 在服务器上通过 Docker Compose 一键启动前后端统一应用。

部署完成后访问：
* **`http://192.168.8.94:5185`**

---

## LLM 配置说明

后端复制 `.env.example` 为 `.env`，配置大模型 API 密钥：

```env
# LLM 接口配置（按 OpenAI Chat Completions 兼容格式调用）
LLM_API_URL=https://your-openai-compatible-chat-api
LLM_API_KEY=your-key
LLM_MODEL=doubao-seed-2.0-lite
LLM_REPAIR_MODEL=doubao-seed-2.1-turbo
LLM_MODEL_LIGHT=doubao-seed-2.0-lite
```

所有模型均以配置为准：`LLM_MODEL` 用于主抽取，`LLM_REPAIR_MODEL` 用于 JSON 修复重试（留空回退主模型），`LLM_MODEL_LIGHT` 用于标题结构复核与查询词扩展（可选）；代码中不写死任何模型名。
