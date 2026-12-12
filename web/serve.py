import argparse
import ipaddress
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx


ROOT = Path(__file__).resolve().parents[1]


def wait_ready(process, url, timeout):
    deadline = time.monotonic() + timeout
    while process.poll() is None and time.monotonic() < deadline:
        try:
            if httpx.get(url, timeout=0.8, trust_env=False).is_success:
                return True
        except httpx.RequestError:
            pass
        time.sleep(0.2)
    return False


def serve(host="localhost", *, proxy=False):
    api_url = f"http://{host}:8000"
    web_url = f"http://{host}:8501"
    processes = []
    child_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    if proxy:
        caddy = shutil.which("caddy")
        local_caddy = ROOT / ".reverse-trip" / "bin" / ("caddy.exe" if sys.platform == "win32" else "caddy")
        if caddy is None and local_caddy.is_file():
            caddy = str(local_caddy)
        if caddy is None:
            print("代理模式需要 Caddy，请添加到 PATH 或放入 .reverse-trip/bin。", file=sys.stderr)
            return 1
    try:
        backend = subprocess.Popen([sys.executable, "-m", "uvicorn", "api:app", "--host", host, "--port", "8000"],
                                   cwd=ROOT, env={**child_env, "PLAN_WEB_ORIGIN": web_url})
        processes.append(backend)
        if not wait_ready(backend, f"{api_url}/health", timeout=60 if proxy else 25):
            print("规划接口启动失败，请查看 FastAPI 日志。", file=sys.stderr)
            return 1

        frontend_command = [sys.executable, "-m", "web.run_streamlit", "run", "web/app.py", "--server.headless",
                            "true", "--server.address", host, "--server.port", "8501"]
        frontend_env = {**child_env, "PLAN_API_URL": api_url}
        if proxy:
            frontend_command.extend(["--server.fileWatcherType", "none"])
        frontend = subprocess.Popen(frontend_command, cwd=ROOT, env=frontend_env)
        processes.append(frontend)
        if proxy:
            if not wait_ready(frontend, f"{web_url}/_stcore/health", timeout=30):
                print("页面启动失败，请查看 Streamlit 日志。", file=sys.stderr)
                return 1
            proxy_env = child_env.copy()
            if sys.platform == "win32":
                proxy_env.setdefault("PLAN_PROXY_BIND", "127.0.0.1")
            processes.append(subprocess.Popen(
                [caddy, "run", "--config", "deploy/Caddyfile", "--adapter", "caddyfile"],
                cwd=ROOT, env=proxy_env,
            ))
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
    parser = argparse.ArgumentParser()
    bind = parser.add_mutually_exclusive_group()
    bind.add_argument("--lan", type=ipaddress.IPv4Address, metavar="IP", help="在指定局域网地址上提供手机预览")
    bind.add_argument("--proxy", action="store_true", help="由 Caddy 在一个端口提供网页和规划接口")
    options = parser.parse_args()
    if options.lan and not any(options.lan in ipaddress.IPv4Network(network)
                               for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        parser.error("--lan 需要本机的局域网 IPv4 地址")
    if options.proxy:
        signal.signal(signal.SIGTERM, signal.default_int_handler)
    host = str(options.lan) if options.lan else "127.0.0.1" if options.proxy else "localhost"
    raise SystemExit(serve(host, proxy=options.proxy))
