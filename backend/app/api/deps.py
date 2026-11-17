from app.core.config import get_settings
from app.db.database import get_db
from app.services.document_service import DocumentService
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.task_service import TaskService
from app.clients.llm_client import LLMClient
from app.services.rule_generation_service import RuleGenerationService


_rule_generation_instance: RuleGenerationService | None = None


def get_rule_generation_service() -> RuleGenerationService:
    """Process-wide singleton; injected into TaskService for post-extract hooks."""
    global _rule_generation_instance
    if _rule_generation_instance is None:
        kcs = KnowledgeCenterService(get_db(), get_settings())
        _rule_generation_instance = RuleGenerationService(
            get_db(), LLMClient(get_settings(), kcs.sys_config)
        )
        get_task_service()._rule_generation = _rule_generation_instance
    return _rule_generation_instance


_basis_standard_instance = None


def get_basis_standard_service():
    global _basis_standard_instance
    if _basis_standard_instance is None:
        from app.services.basis_standard_service import BasisStandardService

        _basis_standard_instance = BasisStandardService(get_db())
        get_task_service()._basis_standards = _basis_standard_instance
    return _basis_standard_instance



def get_document_service() -> DocumentService:
    return DocumentService(get_db(), get_settings())


_task_service_instance: TaskService | None = None


def get_task_service() -> TaskService:
    """Process-wide singleton.

    TaskService rescues stale jobs on construction; a per-request instance
    would kill jobs that are still running (see _rescue_stale_jobs).
    """
    global _task_service_instance
    if _task_service_instance is None:
        _task_service_instance = TaskService(
            get_db(),
            get_settings(),
            DocumentService(get_db(), get_settings()),
            KnowledgeCenterService(get_db(), get_settings()),
        )
    return _task_service_instance
