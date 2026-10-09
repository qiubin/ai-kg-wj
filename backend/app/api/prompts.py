from fastapi import APIRouter, Depends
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
    service.save_configs_batch(payload.configs)
    return {"success": True, "saved_keys": list(payload.configs.keys())}
