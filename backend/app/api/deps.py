from app.core.config import get_settings
from app.db.database import get_db
from app.services.document_service import DocumentService
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.task_service import TaskService


_task_service_instance: TaskService | None = None


def get_document_service() -> DocumentService:
    return DocumentService(get_db(), get_settings())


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
