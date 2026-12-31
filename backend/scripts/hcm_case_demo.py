"""Local synthetic-case sandbox. Run from backend with .venv/bin/python scripts/hcm_case_demo.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from app.services.clinical_drools import evaluate

app = FastAPI(docs_url=None, redoc_url=None)
app.add_middleware(CORSMiddleware, allow_origins=["http://127.0.0.1:5185", "http://localhost:5185"],
                   allow_methods=["POST"], allow_headers=["Content-Type"])


@app.post("/simulate")
def simulate(inputs: dict):
    try:
        return evaluate(inputs)["results"]
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, "请检查年龄、数值范围及单位") from exc


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=5184, access_log=False)
