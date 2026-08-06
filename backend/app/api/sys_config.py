from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.db.database import get_db
from app.services.sys_config_service import SysConfigService

router = APIRouter(prefix="/sys_configs", tags=["sys_configs"])

def get_sys_config_service() -> SysConfigService:
    return SysConfigService(get_db())

class SysConfigSave(BaseModel):
    configs: dict[str, str]

from app.core.config import get_settings

@router.get("/llm")
def get_llm_configs(service: SysConfigService = Depends(get_sys_config_service)):
    """Get LLM configurations."""
    all_configs = service.get_all_configs()
    settings = get_settings()
    
    keys = ["llm_api_url", "llm_api_key", "llm_model", "llm_model_qa", "llm_model_code", "llm_model_light", "llm_model_extract"]
    
    configs = {k: all_configs.get(k, "") for k in keys}
    effective = {k: all_configs.get(k, "") or getattr(settings, k, "") or "" for k in keys}
    
    return {"configs": configs, "effective": effective}

@router.put("/llm")
def save_llm_configs(payload: SysConfigSave, service: SysConfigService = Depends(get_sys_config_service)):
    """Save/update LLM configurations."""
    service.save_configs_batch(payload.configs)
    return {"success": True, "saved_keys": list(payload.configs.keys())}
