import os
import sys
from pathlib import Path

# Ensure backend directory is on sys.path
backend_dir = Path(__file__).resolve().parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

import uvicorn
from app.main import app

if __name__ == "__main__":
    # 本地启动默认使用 5183 端口，可通过 PORT 环境变量自定义（如 Docker 中设为 5185）
    port = int(os.environ.get("PORT", "5183"))
    uvicorn.run(app, host="0.0.0.0", port=port)
