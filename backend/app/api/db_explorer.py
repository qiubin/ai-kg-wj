from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.db.database import Database, get_db

router = APIRouter(prefix="/db_explorer", tags=["db_explorer"])

class QueryPayload(BaseModel):
    query: str

@router.get("/tables")
def get_tables(db: Database = Depends(get_db)):
    """Get all tables and their schema."""
    with db.connect() as conn:
        rows = conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table'").fetchall()
    
    tables = []
    for row in rows:
        name = row["name"]
        if name == "sqlite_sequence":
            continue
        sql = row["sql"]
        tables.append({"name": name, "schema": sql})
    return {"tables": tables}

@router.post("/query")
def execute_query(payload: QueryPayload, db: Database = Depends(get_db)):
    """Execute a raw SQL query."""
    query = payload.query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="Query cannot be empty")
        
    try:
        with db.connect() as conn:
            cursor = conn.execute(query)
            rows = cursor.fetchall()
            
            if cursor.description:
                columns = [desc[0] for desc in cursor.description]
                data = [dict(zip(columns, row)) for row in rows]
                return {"columns": columns, "data": data}
            else:
                return {"message": "Query executed successfully", "rows_affected": cursor.rowcount}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
