from app.core.config import get_settings
from app.db.database import get_db
from app.services.document_service import DocumentService


def get_document_service() -> DocumentService:
    return DocumentService(get_db(), get_settings())
