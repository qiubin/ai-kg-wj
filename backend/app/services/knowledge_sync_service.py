from typing import Any

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.knowledge_center_service import KnowledgeCenterService


class KnowledgeSyncService:
    """Small sampled sync service for validation runs."""

    TABLES = {
        "graph_template": ["zycdss.neo4j_node_class", "zycdss.neo4j_node_relation"],
        "graph_data": ["zycdss.neo4j_node", "zycdss.neo4j_relationship"],
        "knowledge": ["zycdss.k_knowledge"],
    }

    def __init__(self, db: Database, settings: Settings, oracle_client: Any):
        self.db = db
        self.settings = settings
        self.oracle_client = oracle_client
        KnowledgeCenterService(db, settings).ensure_tables()

    async def sync(self, scope: str = "all", sample_limit: int = 200) -> dict[str, Any]:
        scopes = ["graph_template", "graph_data", "knowledge"] if scope == "all" else [scope]
        rows_by_table = {}
        for item in scopes:
            for table in self.TABLES[item]:
                limit = None if item == "graph_template" else sample_limit
                rows_by_table[table] = self.oracle_client.fetch_table(table, limit=limit)

        counts = {}
        if "zycdss.neo4j_node_class" in rows_by_table:
            counts["kg_node_classes"] = self._store_node_classes(rows_by_table["zycdss.neo4j_node_class"])
        if "zycdss.neo4j_node_relation" in rows_by_table:
            counts["kg_relation_templates"] = self._store_relation_templates(rows_by_table["zycdss.neo4j_node_relation"])
        if "zycdss.neo4j_node" in rows_by_table:
            counts["kg_nodes"] = self._store_nodes(rows_by_table["zycdss.neo4j_node"])
        if "zycdss.neo4j_relationship" in rows_by_table:
            counts["kg_relationships"] = self._store_relationships(rows_by_table["zycdss.neo4j_relationship"])
        if "zycdss.k_knowledge" in rows_by_table:
            counts["knowledge_items"] = self._store_knowledge(rows_by_table["zycdss.k_knowledge"])
        return {"status": "success", "counts": counts}

    def _store_node_classes(self, rows: list[dict[str, Any]]) -> int:
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute("DELETE FROM kg_node_classes")
            for row in rows:
                conn.execute(
                    """
                    INSERT INTO kg_node_classes(id, template_id, class_code, class_name, payload_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        self._value(row, "ID") or self._value(row, "id"),
                        "oracle",
                        self._value(row, "CLASS_CODE", "classCode", "CODE") or "",
                        self._value(row, "CLASS_NAME", "className", "NAME") or "",
                        self.db.json_dumps(row),
                        now,
                    ),
                )
        return len(rows)

    def _store_relation_templates(self, rows: list[dict[str, Any]]) -> int:
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute("DELETE FROM kg_relation_templates")
            for row in rows:
                conn.execute(
                    """
                    INSERT INTO kg_relation_templates(id, template_id, source_class_code, target_class_code, relation_code, relation_name, payload_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        self._value(row, "ID") or self._value(row, "id"),
                        "oracle",
                        self._value(row, "SOURCE_CLASS_CODE", "sourceClassCode") or "",
                        self._value(row, "TARGET_CLASS_CODE", "targetClassCode") or "",
                        self._value(row, "RELATION_CODE", "relationCode", "CODE") or self._value(row, "NAME") or "",
                        self._value(row, "RELATION_NAME", "relationName", "NAME") or "",
                        self.db.json_dumps(row),
                        now,
                    ),
                )
        return len(rows)

    def _store_nodes(self, rows: list[dict[str, Any]]) -> int:
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute("DELETE FROM kg_nodes")
            for row in rows:
                node_id = self._value(row, "ID", "id")
                conn.execute(
                    """
                    INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        node_id,
                        "oracle",
                        self._value(row, "LABEL", "label", "CLASS_CODE") or "Node",
                        self._value(row, "NAME", "name") or node_id,
                        self._value(row, "CODE", "code") or "",
                        self.db.json_dumps(row),
                        now,
                        now,
                    ),
                )
        return len(rows)

    def _store_relationships(self, rows: list[dict[str, Any]]) -> int:
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute("DELETE FROM kg_relationships")
            for row in rows:
                rel_id = self._value(row, "ID", "id")
                start_id = self._value(row, "START_NODE_ID", "startNodeId") or ""
                end_id = self._value(row, "END_NODE_ID", "endNodeId") or ""
                conn.execute(
                    """
                    INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, relation_type, relation_name, properties_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rel_id,
                        "oracle",
                        start_id,
                        self._value(row, "START_NODE_NAME", "startNodeName") or start_id,
                        end_id,
                        self._value(row, "END_NODE_NAME", "endNodeName") or end_id,
                        self._value(row, "TYPE", "type", "RELATION_CODE") or "RELATED_TO",
                        self._value(row, "NAME", "name", "RELATION_NAME") or "",
                        self.db.json_dumps(row),
                        now,
                        now,
                    ),
                )
        return len(rows)

    def _store_knowledge(self, rows: list[dict[str, Any]]) -> int:
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute("DELETE FROM knowledge_items")
            for row in rows:
                item_id = self._value(row, "ID", "id")
                content = self._value(row, "CONTENT", "content", "DESCRIPTION") or ""
                conn.execute(
                    """
                    INSERT INTO knowledge_items(id, doc_id, title, knowledge_type, template_id, content_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item_id,
                        "oracle",
                        self._value(row, "NAME", "name") or item_id,
                        self._value(row, "TYPE", "type") or "",
                        "oracle",
                        self.db.json_dumps({"raw": row, "text": content}),
                        now,
                        now,
                    ),
                )
        return len(rows)

    @staticmethod
    def _value(row: dict[str, Any], *keys: str) -> Any:
        for key in keys:
            if key in row:
                return row[key]
            lowered = key.lower()
            if lowered in row:
                return row[lowered]
        return None
