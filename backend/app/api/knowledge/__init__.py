"""knowledge 路由包：按资源拆分，组装为单一 /knowledge 前缀路由。

对外保持 `from app.api.knowledge import router, get_knowledge_center_service, ...`
的既有导入路径不变。
"""

from fastapi import APIRouter

from app.api.knowledge.providers import (
    get_ai_review_service,
    get_basis_standard_service,
    get_business_sync_service,
    get_knowledge_center_service,
    get_publish_service,
    get_rule_category_config_service,
    get_rule_source_service,
    get_template_group_service,
)
from app.api.knowledge.hcm_lab import router as hcm_router
from app.api.knowledge.assets import get_disease_knowledge
from app.api.deps import get_rule_generation_service  # noqa: F401  既有调用方从本包导入
from app.api.knowledge.assets import router as assets_router
from app.api.knowledge.business import router as business_router
from app.api.knowledge.extraction import router as extraction_router
from app.api.knowledge.publish import router as publish_router
from app.api.knowledge.review import router as review_router
from app.api.knowledge.rules import router as rules_router
from app.api.knowledge.template_admin import router as template_admin_router

router = APIRouter(prefix="/knowledge", tags=["knowledge"])
router.include_router(hcm_router)
from app.api.knowledge.clinical_lab import router as clinical_router
router.include_router(clinical_router)
from app.api.knowledge.tag_rules import router as tag_router
router.include_router(tag_router)
router.include_router(template_admin_router)
router.include_router(extraction_router)
router.include_router(assets_router)
router.include_router(business_router)
router.include_router(publish_router)
router.include_router(rules_router)
router.include_router(review_router)

__all__ = [
    "router",
    "get_knowledge_center_service",
    "get_rule_source_service",
    "get_business_sync_service",
    "get_publish_service",
    "get_rule_category_config_service",
    "get_basis_standard_service",
    "get_template_group_service",
    "get_ai_review_service",
    "get_disease_knowledge",
]
