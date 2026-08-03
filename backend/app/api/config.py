from fastapi import APIRouter

from app.core.config import get_settings

router = APIRouter(prefix="/config", tags=["config"])


@router.get("")
def get_config():
    settings = get_settings()
    return {
        "app_name": settings.app_name,
        "parser_api_configured": bool(settings.parser_api_url),
        "embedding_api_configured": bool(settings.embedding_api_url),
        "llm_api_configured": bool(settings.llm_api_url),
        "embedding_model": settings.embedding_model,
        "llm_model": settings.llm_model,
        "default_top_k": settings.default_top_k,
        "chunk_size": settings.chunk_size,
        "vector_backend": "chroma or local-json-vector-index",
    }
