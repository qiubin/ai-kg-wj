# Zoe CDSS Knowledge

一个面向医疗知识生产的工程平台：React + TypeScript 前端，Python FastAPI 后端，云端/本地文档解析适配，SQLite 数据库，知识模板管理，结构化知识抽取，图谱数据生成与人机审核。

---

> 2026-11 图谱单源改造（LabBasis/ExamBasis 依据边属性模型）的 knowledge 侧改动清单：[docs/architecture/lab-exam-basis-migration.md](docs/architecture/lab-exam-basis-migration.md)

## 核心功能与架构

- **文档管理与解析**：支持 TXT / MD / CSV / JSON / PDF / DOCX 文档上传、解析与智能切片。
- **知识模板管理**：内置 8 大预置结构化知识与图谱抽取模板（疾病知识、药品说明书、症状知识、治疗处置、手术知识、检验检查说明书、通用知识及 CDSS 医疗图谱模板）。
- **知识整包（2026-11）**：图谱模板按「疾病 / 中医」整包组织——包绑定默认抽取模板与字典域（疾病 = Oracle 8 字典源；中医 = 业务库 `K_KNOWLEDGE TYPE=24` 方剂知识），抽取入口选包即抽，字典就绪度前置告警，抽取按包字典域挂码（中医文档不挂西医码）。字典镜像收纳进包设置：业务库源只读，本地所见字典可维护。
- **结构化抽取与图谱生成**：利用 LLM 自动提取实体、关系与知识结构，提供人机协同 (Human-in-the-Loop) 审核工作流；图谱待审核数据支持 **AI 预审**（建议通过/拒绝/存疑 + 理由，人工一键采纳，血缘可回滚）与按疾病的规则中心贯通。
- **系统级 AI 助手**：右侧悬浮球，接入系统配置的模型流式对话，全页面可用。
- **轻量化设计**：无额外向量库依赖，全面提升镜像构建与部署速度。
- **一键打包部署**：使用统一入口，FastAPI 内置托管前端静态产物，支持全自动同步部署。

---

```text
zoe-cdss-knowledge/
├── backend/
│   ├── app.py                # 后端统一启动入口 (python app.py)
│   ├── app/
│   │   ├── api/              # FastAPI 路由 (documents, knowledge, dict, chat, stats, sys_config...)
│   │   ├── clients/          # 云解析、LLM 适配层
│   │   ├── core/             # 配置与通知 (config.py, notifier.py)
│   │   ├── db/               # SQLite 数据库管理 + Oracle 连接 (database.py, oracle.py)
│   │   ├── parsing/          # 文档解析管线 (PyMuPDF 快路径 / Docling 重解析 / 表格识别 / 缓存)
│   │   ├── schemas/          # Pydantic 类型 Schema
│   │   ├── services/         # 切片、知识中心、字典、审核、规则、业务同步等服务
│   │   └── templating/       # 图谱模板 schema 编译与校验
│   ├── tests/                # pytest 测试（48 个测试文件）
│   ├── scripts/              # 运维/评测/迁移脚本（对账、清库、基准测试）
│   ├── data/                 # SQLite 数据库与解析数据存储（运行时产物）
│   ├── requirements.txt
│   └── .env.example
├── frontend/
│   ├── src/
│   │   ├── api/              # 后端接口封装
│   │   ├── components/       # 布局、AI 助手、表格详情等公共组件
│   │   ├── pages/            # 页面（documents / knowledge / settings）
│   │   ├── types/            # TS 类型定义
│   │   └── utils/            # 规则求值、模板分组等工具
│   ├── package.json
│   └── .env.example
├── docs/                     # 产品文档 + architecture 决策与链路文档
├── Dockerfile                # 前后端一体化多阶段构建 Dockerfile
├── docker-compose.yml        # 容器编排文件
├── deploy.bat                # Windows 本地一键部署入口
└── deploy.ps1                # 自动化同步部署 PowerShell 脚本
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

推荐在网页端 **「系统配置 → 模型配置」** 维护一份通用接入配置（保存到 `sys_configs`，页面值优先于 env，即时生效），可对接任意 OpenAI / Anthropic / Responses 兼容服务（含 NewAPI、One-API 等网关）：

- **Base URL**：服务地址，例如 `http://192.168.3.77:13000`、`https://api.deepseek.com/v1`，或自带版本段的 `https://ark.cn-beijing.volces.com/api/coding/v3`。客户端按 API 格式自动拼接端点（识别到 `/v3`、`/v4` 等版本段时不再重复插 `/v1`），也兼容直接粘完整端点（旧写法）；保存前点「测试连接」会显示实际请求地址。
- **API 格式**：`Chat Completions (/v1/chat/completions)`、`Anthropic Messages (/v1/messages)`、`Responses (/v1/responses)`。
- **获取模型列表**：按当前 Base URL 探测 `<base>/models`，结果供下方模型选择框使用。
- **测试连接**：用一次最小对话验证连通性（无需先保存）。
- **模型选型**：抽取模型 + 可选的轻量增强模型（标题结构复核 / 查询词扩写 / 图谱实体识别），可直接填模型 ID 或从探测结果中选择。抽取结果 JSON 解析失败时用**同一模型**加自愈提示词重试一次。
- **禁用思考的模型关键字**（默认 `seed-2,deepseek,ark-code,glm,zhipu`）：命中子串的模型会注入 `thinking={"type":"disabled"}`。思考型模型在抽取长提示时会先烧掉数千输出 token 再回答，导致 JSON 被截断（`finish_reason=length`）且单次调用长达上百秒。新增模型直接在这里加关键字即可，无需改代码；**不要**写入 `gpt-`/`o` 系列（OpenAI 官方模型会拒绝该参数）。

后端 `.env` 仅作为没有任何页面配置时的兜底：

```env
# Base URL（推荐）或完整端点（旧版）都支持
LLM_API_URL=http://192.168.3.77:13000
LLM_API_KEY=your-key
# openai | anthropic | responses
LLM_API_FORMAT=openai
LLM_MODEL=deepseek-flash
LLM_MODEL_LIGHT=deepseek-flash
```

模型以配置为准：`LLM_MODEL` 用于抽取，`LLM_MODEL_LIGHT` 用于标题结构复核、查询词扩写与图谱实体识别（可选，留空则跳过这些增强步骤）；代码中不写死任何模型名，模型取不到时任务直接失败而不会降级。

## Drools 对照演示

参见[启动、测试及长病历证据配置方案](integration/README.md)。
