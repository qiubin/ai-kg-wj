import sys
import os
import asyncio
import oracledb

# Ensure backend directory is in path so we can import app modules
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app.core.config import get_settings
from app.db.database import get_db
from app.services.knowledge_center_service import KnowledgeCenterService

def sync_oracle():
    print("Starting Oracle Sync...")
    try:
        # Connect to Oracle
        connection = oracledb.connect(
            user=os.environ["ORACLE_USER"],
            password=os.environ["ORACLE_PASSWORD"],
            dsn=os.environ["ORACLE_DSN"]
        )
        cursor = connection.cursor()
        
        # Get KnowledgeCenterService
        settings = get_settings()
        db = get_db()
        # Vector indexing was removed from the project; templates sync without it.
        kc_service = KnowledgeCenterService(db, settings)

        print("Fetching Node Classes...")
        cursor.execute("SELECT ID, CLASS_CODE, CLASS_NAME FROM zycdss.neo4j_node_class WHERE VALID_FLAG = 1")
        node_classes = cursor.fetchall()
        
        print(f"Found {len(node_classes)} valid node classes.")
        
        for cls in node_classes:
            class_id, class_code, class_name = cls
            
            # Fetch Properties (Relations)
            cursor.execute("""
                SELECT NAME, CODE, SORT_NO, DATA_TYPE, STATUS, TYPE 
                FROM zycdss.neo4j_node_relation 
                WHERE CLASS_ID = :1 AND VALID_FLAG = 1
                ORDER BY SORT_NO ASC
            """, [class_id])
            
            relations = cursor.fetchall()
            
            properties = []
            for rel in relations:
                prop_name, prop_code, sort_no, data_type, status, prop_type = rel
                
                # Map Oracle data type to our field_type
                if prop_type == 1:
                    field_type = "relation"
                else:
                    dt = str(data_type).lower() if data_type else ""
                    if "text" in dt or "string" in dt:
                        field_type = "string"
                    elif "area" in dt:
                        field_type = "textarea"
                    elif "int" in dt or "num" in dt:
                        field_type = "number"
                    elif "select" in dt or "dict" in dt:
                        field_type = "select"
                    else:
                        field_type = "string"
                    
                display_str = "展示" if status == 1 else "不展示"
                
                properties.append({
                    "name": prop_name or prop_code,
                    "code": prop_code,
                    "order": sort_no or 0,
                    "field_type": field_type,
                    "display": display_str
                })
            
            payload = {
                "node_label": class_code,
                "node_name": class_name,
                "properties": properties
            }
            
            template_name = f"{class_name}"
            kc_service.save_template(template_name, "graph", payload)
            print(f"Saved template: {template_name} with {len(properties)} properties.")
            
        cursor.close()
        connection.close()
        print("Sync completed successfully.")

    except Exception as e:
        print(f"Error during sync: {e}")

if __name__ == "__main__":
    sync_oracle()
