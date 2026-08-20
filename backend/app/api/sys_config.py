from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.db.database import get_db
from app.db.oracle import ORACLE_KEYS, config_from_mapping, connect as oracle_connect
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
    
    keys = [
        "llm_api_url",
        "llm_api_key",
        "llm_model",
        "llm_repair_model",
        "llm_model_light",
        "llm_min_evidence_coverage",
        "llm_min_quality_score",
        "llm_entity_identify_mode",
        "llm_extract_max_tokens",
        "llm_retrieval_group_fields",
        # Graph recall & quality gates (graph pipeline only)
        "graph_section_candidate_limit",
        "graph_candidate_budget",
        "graph_min_evidence_coverage",
        "graph_min_node_quality",
        "graph_reject_node_quality",
        "graph_min_relation_quality",
        "graph_allow_orphan_nodes",
        "graph_purge_low_score",
        "graph_relation_candidates_enabled",
        "graph_relation_candidate_max",
        "graph_relation_verify_batch",
    ]
    
    configs = {k: str(all_configs.get(k, "")) for k in keys}
    effective = {
        k: str(all_configs.get(k, "")) if all_configs.get(k, "") != "" else str(getattr(settings, k, "") or "")
        for k in keys
    }
    
    return {"configs": configs, "effective": effective}

@router.put("/llm")
def save_llm_configs(payload: SysConfigSave, service: SysConfigService = Depends(get_sys_config_service)):
    """Save/update LLM configurations."""
    service.save_configs_batch(payload.configs)
    return {"success": True, "saved_keys": list(payload.configs.keys())}


@router.get("/database")
def get_database_config(service: SysConfigService = Depends(get_sys_config_service)):
    """Get the page-configured database (Oracle) connection settings."""
    all_configs = service.get_all_configs()
    configs = {key: all_configs.get(key, "") for key in ORACLE_KEYS}
    return {"configs": configs}


@router.put("/database")
def save_database_config(payload: SysConfigSave, service: SysConfigService = Depends(get_sys_config_service)):
    """Save/update the database (Oracle) connection settings from the UI page."""
    configs = {key: value for key, value in payload.configs.items() if key in ORACLE_KEYS}
    service.save_configs_batch(configs)
    return {"success": True, "saved_keys": list(configs.keys())}


@router.post("/database/test")
def test_database_config(payload: SysConfigSave, service: SysConfigService = Depends(get_sys_config_service)):
    """Test the Oracle connection.

    Merges the form values (payload) over the currently saved settings, so the
    page can verify an in-progress edit without saving it first.
    """
    merged = {**service.get_all_configs(), **payload.configs}
    config = config_from_mapping(merged)
    if not config.is_complete:
        return {"success": False, "message": "连接参数不完整：需要 主机 / 端口 / 服务名 / 用户名"}
    try:
        with oracle_connect(config) as conn:
            cur = conn.cursor()
            cur.execute("SELECT 1 FROM DUAL")
            cur.fetchone()
        return {"success": True, "message": f"连接成功（{config.dsn}）"}
    except Exception as exc:
        return {"success": False, "message": f"连接失败: {exc}"}
