"""knowledge 路由的服务装配（依赖注入 provider + 进程级单例）。"""

from app.core.config import get_settings
from app.db.database import get_db
from app.services.ai_review_service import AiReviewService
from app.services.basis_standard_service import BasisStandardService
from app.services.business_sync_service import BusinessSyncService
from app.services.document_service import DocumentService
from app.services.graph_template_group_service import GraphTemplateGroupService
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.publish_service import PublishService
from app.services.rule_category_config_service import RuleCategoryConfigService
from app.services.rule_source_service import RuleSourceService
from app.services.sys_config_service import SysConfigService


def get_knowledge_center_service() -> KnowledgeCenterService:
    return KnowledgeCenterService(get_db(), get_settings())


def get_rule_source_service() -> RuleSourceService:
    return RuleSourceService(get_db(), get_settings(), DocumentService(get_db(), get_settings()))


def get_business_sync_service() -> BusinessSyncService:
    return BusinessSyncService(get_db(), get_settings())


def get_publish_service() -> PublishService:
    return PublishService(get_db(), get_settings(), get_business_sync_service())


def get_rule_category_config_service() -> RuleCategoryConfigService:
    return RuleCategoryConfigService(get_db())

_basis_standard_instance: BasisStandardService | None = None


def get_basis_standard_service() -> BasisStandardService:
    global _basis_standard_instance
    if _basis_standard_instance is None:
        _basis_standard_instance = BasisStandardService(get_db())
    return _basis_standard_instance

def get_template_group_service():
    return GraphTemplateGroupService(get_db())


_ai_review_instance: AiReviewService | None = None


def get_ai_review_service() -> AiReviewService:
    global _ai_review_instance
    if _ai_review_instance is None:
        from app.clients.llm_client import LLMClient

        _ai_review_instance = AiReviewService(
            get_db(), LLMClient(get_settings(), SysConfigService(get_db()))
        )
    return _ai_review_instance

