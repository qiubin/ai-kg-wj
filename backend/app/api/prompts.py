from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.db.database import get_db
from app.services.prompt_service import PromptService

router = APIRouter(prefix="/prompts", tags=["prompts"])


def get_prompt_service() -> PromptService:
    return PromptService(get_db())


class PromptConfigSave(BaseModel):
    configs: dict[str, str]  # key -> value


@router.get("")
def get_prompt_configs(service: PromptService = Depends(get_prompt_service)):
    """Get all global prompt configs + the code defaults (for prefill / restore)."""
    return {"configs": service.get_all_configs(), "defaults": PromptService.DEFAULTS}


@router.put("")
def save_prompt_configs(payload: PromptConfigSave, service: PromptService = Depends(get_prompt_service)):
    """Save/update global prompt configs in batch."""
    try:
        service.save_configs_batch(payload.configs)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "saved_keys": list(payload.configs.keys())}


@router.delete("/{key}")
def delete_prompt_config(key: str, service: PromptService = Depends(get_prompt_service)):
    """删除某个全局覆盖，恢复代码默认值（回归：旧值不再回弹）。"""
    try:
        removed = service.delete_config(key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "key": key, "removed": removed}
