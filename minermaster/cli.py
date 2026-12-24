import argparse
import json
import shutil
from pathlib import Path

from .config import Settings, configure_logging
from .store import Workspace


def main():
    parser = argparse.ArgumentParser(prog="minermaster")
    parser.add_argument("command", choices=["serve", "init", "backup", "restore", "clear-cache",
                                          "discover", "register", "convert", "data-status", "data-cancel"], default="serve", nargs="?")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--destination", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--request", type=Path, help="本地数据作业 JSON")
    parser.add_argument("--job")
    args = parser.parse_args()
    configure_logging()
    settings = Settings.load()
    root = (args.workspace or settings.workspace).resolve()
    if args.command == "restore":
        if args.source is None or root.exists():
            parser.error("恢复需要 --source，目标工作区必须尚不存在")
        Workspace(args.source)
        shutil.copytree(args.source, root)
        restored = Workspace(root)
        print(f"已恢复工作区: {root}")
        from .ingestion import effective_source
        from .local_data import verify_source
        from .resources import Budget, Meter
        meter = Meter(Budget())
        for dataset in restored.list("dataset"):
            if dataset.get("storage_mode") != "external":
                continue
            for source in dataset["source_files"]:
                try:
                    verify_source(effective_source(restored, dataset["id"], source), meter)
                except ValueError as exc:
                    print(f"{dataset['id']} 外部依赖待处理: {exc}")
        return
    store = Workspace(root)
    if args.command == "discover":
        from .local_data import Discovery
        if args.source is None:
            parser.error("discover 需要 --source")
        cursor = Discovery(args.source)
        try:
            print(json.dumps(cursor.page(), ensure_ascii=False))
        finally:
            cursor.close()
        return
    if args.command in {"register", "convert", "data-status", "data-cancel"}:
        from .data_jobs import DataJobs, TERMINAL
        from .resources import ResourcePool
        import time
        if args.command == "data-status":
            if not args.job:
                parser.error("data-status 需要 --job")
            print(json.dumps(store.get("data_job", args.job), ensure_ascii=False))
            return
        if args.command == "data-cancel":
            if not args.job:
                parser.error("data-cancel 需要 --job")
            controller = DataJobs.__new__(DataJobs)
            controller.store = store
            print(json.dumps(controller.cancel(args.job), ensure_ascii=False))
            return
        if args.request is None:
            parser.error("register/convert 需要 --request")
        payload = json.loads(args.request.read_text(encoding="utf-8-sig"))
        params = {**payload["params"], "mode": "external" if args.command == "register" else "managed"}
        jobs = DataJobs(store, ResourcePool(limit_mb=settings.worker_memory_limit_mb))
        try:
            result = jobs.submit("publish", params, payload.get("budget"))
            print(json.dumps({"id": result["id"], "status": result["status"]}), flush=True)
            while result["status"] not in TERMINAL:
                time.sleep(.2)
                result = store.get("data_job", result["id"])
            print(json.dumps(result, ensure_ascii=False))
            if result["status"] != "completed":
                raise SystemExit(1)
        finally:
            jobs.close()
        return
    if args.command == "init":
        print(f"已初始化工作区: {root}")
        return
    if args.command == "clear-cache":
        store.clear_cache()
        print("已清理可重建计算缓存，原始数据及研究记录保留")
        return
    if args.command == "backup":
        if args.destination is None:
            parser.error("备份需要 --destination")
        print(f"已备份到: {store.backup(args.destination)}")
        return
    import os
    os.environ["MINERMASTER_WORKSPACE"] = str(root)
    import uvicorn
    uvicorn.run("minermaster.api:app", host=settings.host, port=args.port)


if __name__ == "__main__":
    main()
