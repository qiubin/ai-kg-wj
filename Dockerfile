# ----- 第一阶段：编译打包前端 -----
FROM node:22-slim AS frontend-builder
WORKDIR /frontend
COPY frontend/package*.json ./
# 使用国内 NPM 镜像源加速安装
RUN npm config set registry https://registry.npmmirror.com && npm install
COPY frontend/ ./
RUN npm run build

# ----- 第二阶段：Python FastAPI 后端（内含前端静态产物） -----
FROM python:3.13-slim
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

# 使用国内清华 PyPI 镜像源加速安装 Python 依赖（避免下载大包超时）
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt

# 复制后端代码
COPY backend/ ./

# 将前端编译产物复制到后端 dist 目录
COPY --from=frontend-builder /frontend/dist ./dist

# 创建持久化数据目录
RUN mkdir -p /app/data

EXPOSE 5183

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "5183"]
