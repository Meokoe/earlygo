import os
import subprocess
import sys
import time
from pathlib import Path

import httpx


ROOT = Path(__file__).resolve().parents[1]
API = "http://localhost:8000"


def serve():
    processes = []
    child_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    try:
        backend = subprocess.Popen([sys.executable, "-m", "uvicorn", "api:app", "--host", "localhost",
                                    "--port", "8000"], cwd=ROOT, env=child_env)
        processes.append(backend)
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if backend.poll() is not None:
                return backend.returncode or 1
            try:
                if httpx.get(f"{API}/health", timeout=0.8, trust_env=False).is_success:
                    break
            except httpx.RequestError:
                pass
            time.sleep(0.2)
        else:
            print("本地接口未能在 25 秒内启动，请查看上方日志。", file=sys.stderr)
            return 1

        frontend = subprocess.Popen([sys.executable, "-m", "web.run_streamlit", "run", "web/app.py", "--server.headless",
                                     "true", "--server.address", "localhost", "--server.port", "8501"],
                                    cwd=ROOT, env={**child_env, "PLAN_API_URL": API})
        processes.append(frontend)
        while all(process.poll() is None for process in processes):
            time.sleep(0.25)
        return next(process.returncode for process in processes if process.returncode is not None)
    except KeyboardInterrupt:
        return 0
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    raise SystemExit(serve())
