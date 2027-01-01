# ----- 第一阶段：构建前端静态资源 -----
# node:22-slim 钉住 ARM64 digest，避免浮动 tag 静默变化；升级需替换为新 digest
FROM node:22-slim@sha256:253da19867dd03e2f817f433d7782adefd2a2bac8729fcd4ebc6770665167a24 AS frontend-builder
WORKDIR /frontend
COPY frontend/package*.json ./
# 使用国内 NPM 镜像源加速安装（lockfile 暂未与 package.json 完全同步，待整理后再切 npm ci）
RUN npm config set registry https://registry.npmmirror.com && npm install
COPY frontend/ ./
RUN npm run build

# ----- 第二阶段：Python FastAPI 后端（内置前端静态资源） -----
# python:3.12-slim 钉住 digest，与本地开发环境对齐（Python 3.12）：
# 只有 3.12 有 PyMuPDF 1.24.7 / docling 2.119.0 的 ARM64 轮子，能让线上解析输出
# 与本地完全一致；Python 3.13 无 PyMuPDF 1.24.7 轮子，无法复现本地结果。
FROM python:3.12-slim@sha256:2c941e860699f878900b0edc2403613c234d4b32eda3cc9fa7036991a2a63c4a
WORKDIR /app

# Debian 换阿里云源并安装系统依赖（curl 供 docker healthcheck 使用）
RUN (sed -i 's/deb.debian.org/mirrors.aliyun.com/g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || \
     sed -i 's/deb.debian.org/mirrors.aliyun.com/g' /etc/apt/sources.list 2>/dev/null || true) && \
    apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

# 使用清华 PyPI 镜像安装依赖。
# 注意：服务器是 ARM64，PyPI 上的 torch/torchvision 本身就是 CPU 版（无 CUDA 依赖），
# 由 docling 自动引入即可，无需单独安装；不要加 download.pytorch.org，
# 该源从国内服务器实测下载速度只有约 130KB/s，会导致构建卡死/超时。
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt

# 复制后端代码与前端构建产物
COPY backend/ ./
COPY integration/HCM.drl /integration/HCM.drl
COPY integration/hcm/Decision.java /integration/hcm/Decision.java
COPY --from=frontend-builder /frontend/dist ./dist

# Docling 布局模型离线固化：服务器无法访问 huggingface.co（境内直连超时），
# 因此把 ONNX 布局模型随镜像打包进 HF 缓存，运行期以离线模式直接读取本地缓存。
# hf_cache/ 由本地开发机下载好随部署包上传（见 .gitignore，不提交 git）。
COPY hf_cache/ /root/.cache/huggingface/
ENV HF_HOME=/root/.cache/huggingface
ENV HF_HUB_OFFLINE=1
ENV TRANSFORMERS_OFFLINE=1

# 创建持久化数据目录（对应 docker-compose 的 volume 挂载）
RUN mkdir -p /app/data

ENV PORT=5185
EXPOSE 5185

CMD ["python", "app.py"]
