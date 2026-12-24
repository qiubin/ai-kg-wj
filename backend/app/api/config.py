from fastapi import APIRouter, Depends

from app.core.config import get_settings
from app.db.database import get_db

router = APIRouter(prefix="/config", tags=["config"])


@router.get("")
def get_config(db=Depends(get_db)):
    settings = get_settings()
    return {
        "app_name": settings.app_name,
        "parser_engine": "云端解析服务 (PARSER_API_URL)" if settings.parser_api_url else "本地解析引擎 (Docling + PyMuPDF)",
        "parser_api_configured": bool(settings.parser_api_url),
        "file_base_url": settings.file_base_url or "未配置（回退为本地文件路径）",
        "chunk_size": settings.chunk_size,
        "chunk_overlap": settings.chunk_overlap,
        "default_top_k": settings.default_top_k,
        "data_dir": str(settings.data_dir),
        "upload_dir": str(settings.upload_dir),
    }

