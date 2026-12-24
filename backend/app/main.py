import logging
import os
import threading
import time

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.config import router as config_router
from app.api.crawler import router as crawler_router
from app.api.documents import router as documents_router
from app.api.knowledge import router as knowledge_router
from app.api.prompts import router as prompts_router
from app.api.stats import router as stats_router
from app.api.sys_config import router as sys_config_router
from app.api.db_explorer import router as db_explorer_router
from app.api.ws import router as ws_router
from app.api.dict import router as dict_router
from app.api.dict_candidates import router as dict_candidates_router
from app.api.chat import router as chat_router
from app.core.config import get_settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("zoe-cdss")

settings = get_settings()

# 除控制台外同时落一份滚动日志文件(默认 data/logs/app.log)。
# 后台抽取是长任务,出问题时要能事后查"卡在哪、多少 429、每轮耗时"——
# 只打控制台的话日志随窗口关闭即丢失。
try:
    from logging.handlers import RotatingFileHandler

    _log_dir = settings.data_dir / "logs"
    _log_dir.mkdir(parents=True, exist_ok=True)
    _file_handler = RotatingFileHandler(
        _log_dir / "app.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    _file_handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                          datefmt="%Y-%m-%d %H:%M:%S")
    )
    logging.getLogger().addHandler(_file_handler)
    logger.info("file logging enabled: %s", _log_dir / "app.log")
except Exception as exc:  # noqa: BLE001
    logger.warning("file logging disabled (%s)", exc)

app = FastAPI(title=settings.app_name, version="1.0.0")


@app.on_event("startup")
def _warmup_docling() -> None:
    """Preload the shared Docling layout model so the first PDF parse skips
    the one-off model-load cost. Runs in a background thread; a failure only
    means the first parse pays the cost instead (never fails startup)."""
    if not settings.parser_warmup_enabled:
        return

    def _load() -> None:
        try:
            if settings.parser_subprocess_enabled:
                from app.parsing.worker import get_subprocess_parse_runner

                runner = get_subprocess_parse_runner(
                    max_tasks=settings.parser_worker_max_tasks,
                    concurrency=settings.parser_max_concurrency,
                )
                if runner.warmup(ocr=False):
                    logger.info("docling converter warmed up in parse worker subprocess")
                return

            from app.parsing.docling_engine import warmup_converters

            if warmup_converters(ocr=False):
                logger.info("docling converter warmed up")
        except Exception as exc:
            logger.warning("docling warmup skipped: %s", exc)

    threading.Thread(target=_load, name="docling-warmup", daemon=True).start()


@app.on_event("startup")
def _wire_rule_pipeline() -> None:
    """启动即装配规则管线服务。

    抽取钩子（组合规则/依据标准起草）依赖 TaskService 上的两个服务实例；
    若等 API 首次访问才注入，新进程里第一次抽取会静默跳过起草。
    这里启动时主动装配（幂等：provider 内部单例）。
    """
    try:
        from app.api.deps import get_basis_standard_service, get_rule_generation_service

        get_basis_standard_service()
        get_rule_generation_service()
        logger.info("rule pipeline services wired at startup")
    except Exception as exc:  # noqa: BLE001 - 装配失败不阻断启动（钩子会跳过）
        logger.warning("rule pipeline wiring skipped: %s", exc)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - start) * 1000
    if request.url.path != "/health":
        logger.info("%s %s → %d (%.0fms)", request.method, request.url.path, response.status_code, elapsed_ms)
    return response


@app.get("/health")
def health():
    return {"ok": True, "app": settings.app_name, "version": "1.0.0"}


def _spa_index_response():
    resp = FileResponse(os.path.join(_dist_dir, "index.html"))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@app.get("/")
def index():
    """Root route: serve the SPA when the dist build exists (Docker),
    otherwise return a pointer to the correct entry points for local dev."""
    if os.path.isdir(_dist_dir):
        return _spa_index_response()
    return {
        "app": settings.app_name,
        "message": "后端服务运行中。本地开发请访问前端页面 http://localhost:5185 "
                   "（需先启动 npm run dev），或查看 API 文档 /docs。",
        "health": "/health",
        "docs": "/docs",
    }


app.include_router(config_router, prefix=settings.api_prefix)
app.include_router(documents_router, prefix=settings.api_prefix)
app.include_router(knowledge_router, prefix=settings.api_prefix)
app.include_router(crawler_router, prefix=settings.api_prefix)
app.include_router(prompts_router, prefix=settings.api_prefix)
app.include_router(stats_router, prefix=settings.api_prefix)
app.include_router(sys_config_router, prefix=settings.api_prefix)
app.include_router(db_explorer_router, prefix=settings.api_prefix)
app.include_router(ws_router, prefix=settings.api_prefix)
app.include_router(dict_router, prefix=settings.api_prefix)
app.include_router(dict_candidates_router, prefix=settings.api_prefix)
app.include_router(chat_router, prefix=settings.api_prefix)


# ---------------------------------------------------------------------------
# 上传文档静态托管（/files）
# 规则溯源的 sourceUrl 存为 {file_base_url}/files/<文件名> 完整可访问地址；
# 必须在 SPA fallback 路由之前挂载，否则会被 `/{full_path:path}` 拦截。
# ---------------------------------------------------------------------------
_files_dir = settings.upload_dir
_files_dir.mkdir(parents=True, exist_ok=True)
app.mount("/files", StaticFiles(directory=_files_dir), name="uploaded-files")



# ---------------------------------------------------------------------------
# 前端静态资源托管（无 Nginx 方案）
# Docker 构建时会将前端 dist 产物复制到 /app/dist 目录
# 如果 dist 目录存在，FastAPI 直接托管前端页面并支持 SPA 路由
# ---------------------------------------------------------------------------
_dist_dir = os.path.join(os.path.dirname(__file__), "..", "dist")

if os.path.isdir(_dist_dir):
    logger.info("检测到前端 dist 目录，启用静态资源托管: %s", os.path.abspath(_dist_dir))

    # 挂载 assets 子目录（JS/CSS/图片等编译产物）
    _assets_dir = os.path.join(_dist_dir, "assets")
    if os.path.isdir(_assets_dir):
        app.mount("/assets", StaticFiles(directory=_assets_dir), name="static-assets")

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str):
        """捕获所有非 API 路由，优先返回对应静态文件，否则返回 index.html（SPA fallback）"""
        file_path = os.path.join(_dist_dir, full_path)
        if full_path and os.path.isfile(file_path):
            return FileResponse(file_path)
        return _spa_index_response()
