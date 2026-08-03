from functools import lru_cache

from app.core.config import get_settings
from app.db.database import get_db
from app.services.document_service import DocumentService
from app.services.vector_service import VectorService


@lru_cache
def get_vector_service() -> VectorService:
    return VectorService(get_settings())


def get_document_service() -> DocumentService:
    return DocumentService(get_db(), get_settings(), get_vector_service())
