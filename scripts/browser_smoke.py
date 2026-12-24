"""Runs a temporary loopback server and headless installed Edge. No GUI windows."""
import os
import json
from pathlib import Path
import subprocess
import sys
import time

import httpx
import socket
from test_workspace import isolated


def main(work, track):
    with socket.socket() as check:
        check.bind(("127.0.0.1", 8766))
    root = Path(__file__).resolve().parents[1]
    fixtures = work.parent / "fixtures"
    fixtures.mkdir()
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    report_dir = root / "reports"
    report_dir.mkdir(exist_ok=True)
    with (report_dir / "browser-service.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen([sys.executable,"-B","-m","minermaster.cli","serve","--workspace",str(work),"--port","8766"],
                                   cwd=root, stdout=log, stderr=log, creationflags=flags)
        try:
            track(process)
            with httpx.Client(timeout=1) as client:
                for _ in range(100):
                    if process.poll() is not None:
                        raise RuntimeError("浏览器测试服务启动失败，检查 reports/browser-service.log")
                    try:
                        if client.get("http://127.0.0.1:8766/api/health").is_success:
                            break
                    except httpx.RequestError:
                        time.sleep(.2)
                else:
                    raise RuntimeError("服务启动超时")
            selection = sys.argv[1:]
            with (report_dir / "browser-test.log").open("w", encoding="utf-8") as browser_log:
                result = subprocess.run(
                    ["node", str(root/"frontend/node_modules/@playwright/test/cli.js"), "test",
                     "--config", str(root/"frontend/playwright.config.ts"), *selection],
                    cwd=root/"frontend", env={**os.environ, "MINERMASTER_TEST_FIXTURES": str(fixtures)},
                    creationflags=flags, stdout=browser_log, stderr=subprocess.STDOUT,
                )
            if result.returncode:
                print("Browser regression failed; see reports/browser-test.log.", flush=True)
                raise SystemExit(result.returncode)
            if selection:
                print("Selected browser regression passed.", flush=True)
                return
            (report_dir / "browser.json").write_text(json.dumps({"status": "passed", "browser": "installed Edge, headless", "exit_code": result.returncode,
                "checks": ["upload", "field mapping", "dataset import", "live Yahoo acquisition", "invalid configuration rejected", "background task", "reload persistence", "research tree", "factor report", "factor directory",
                           "local directory discovery", "Feather shard naming", "external dataset reference", "input budget preflight",
                           "research on new layout", "conversion cancellation"]}, indent=2), encoding="utf-8")
            print("Browser regression passed; screenshots saved under reports/", flush=True)
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    with isolated() as (work, track):
        main(work, track)
