from fastapi import APIRouter, Depends

from app.core.config import get_settings
from app.db.database import get_db
from app.services.sys_config_service import SysConfigService

router = APIRouter(prefix="/config", tags=["config"])


@router.get("")
def get_config(db=Depends(get_db)):
    settings = get_settings()
    sys_config = SysConfigService(db)
    
    llm_api_url = sys_config.get_config("llm_api_url", settings.llm_api_url)
    llm_model = sys_config.get_config("llm_model", settings.llm_model)

    return {
        "app_name": settings.app_name,
        "parser_api_configured": bool(settings.parser_api_url),
        "llm_api_configured": bool(llm_api_url),
        "llm_model": llm_model,
        "default_top_k": settings.default_top_k,
        "chunk_size": settings.chunk_size,
    }

