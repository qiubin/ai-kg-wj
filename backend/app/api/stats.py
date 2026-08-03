from fastapi import APIRouter

from app.db.database import get_db

router = APIRouter(prefix="/stats", tags=["stats"])


@router.get("")
def get_stats():
    """Return real-time statistics for the dashboard."""
    db = get_db()
    with db.connect() as conn:
        doc_total = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        doc_indexed = conn.execute("SELECT COUNT(*) FROM documents WHERE status = 'indexed'").fetchone()[0]
        chunk_total = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        knowledge_total = conn.execute("SELECT COUNT(*) FROM knowledge_items").fetchone()[0]
        node_active = conn.execute("SELECT COUNT(*) FROM kg_nodes WHERE status = 'active'").fetchone()[0]
        node_pending = conn.execute("SELECT COUNT(*) FROM kg_nodes WHERE status = 'pending'").fetchone()[0]
        rel_active = conn.execute("SELECT COUNT(*) FROM kg_relationships WHERE status = 'active'").fetchone()[0]
        rel_pending = conn.execute("SELECT COUNT(*) FROM kg_relationships WHERE status = 'pending'").fetchone()[0]
        template_total = conn.execute("SELECT COUNT(*) FROM knowledge_templates").fetchone()[0]
        crawler_total = conn.execute("SELECT COUNT(*) FROM crawler_tasks").fetchone()[0]
        crawler_results = conn.execute("SELECT COUNT(*) FROM crawler_results WHERE status = 'success'").fetchone()[0]

        # Node label distribution (top 8)
        node_labels = [
            dict(row) for row in conn.execute(
                "SELECT label, COUNT(*) as cnt FROM kg_nodes WHERE status = 'active' GROUP BY label ORDER BY cnt DESC LIMIT 8"
            ).fetchall()
        ]

        # Recent documents (last 7)
        recent_docs = [
            dict(row) for row in conn.execute(
                "SELECT id, filename, title, status, created_at FROM documents ORDER BY created_at DESC LIMIT 7"
            ).fetchall()
        ]

        # Recent extraction jobs
        recent_jobs = [
            dict(row) for row in conn.execute(
                "SELECT id, doc_id, status, message, created_at FROM knowledge_extraction_jobs ORDER BY created_at DESC LIMIT 7"
            ).fetchall()
        ]

    return {
        "documents": {"total": doc_total, "indexed": doc_indexed},
        "chunks": {"total": chunk_total},
        "knowledge": {"total": knowledge_total},
        "graph": {
            "nodes_active": node_active,
            "nodes_pending": node_pending,
            "relationships_active": rel_active,
            "relationships_pending": rel_pending,
        },
        "templates": {"total": template_total},
        "crawler": {"tasks": crawler_total, "results": crawler_results},
        "node_label_distribution": node_labels,
        "recent_documents": recent_docs,
        "recent_jobs": recent_jobs,
    }
