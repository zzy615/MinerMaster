"""Runs actual algorithms and optional real LLM against one labelled fixture."""
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from minermaster.demo import create_demo
from minermaster.store import Workspace
from minermaster.tasks import run_job


def main():
    store = Workspace("workspace")
    fixture = create_demo(store)
    report_path = Path("reports/engines.json")
    outcomes = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {}
    for engine in (sys.argv[1:] or ["random", "gplearn", "alphaforge", "minermaster"]):
        task = store.put("task", {"dataset_id": fixture["dataset"]["id"], "dataset_version": fixture["dataset"]["version"],
                                  "engine": engine, "fields": ["close", "volume"], "evaluation": fixture["evaluation"],
                                  "max_candidates": 4 if engine == "minermaster" else 2, "time_budget": 240,
                                  "memory_mb": 2048, "max_calls": 4, "rounds": 2,
                                  "seed": 0, "status": "queued", "idea": "Explore price-volume reversal with multiple research directions."})
        run_job(str(store.root), task["id"])
        result = store.get("task", task["id"])
        outcomes[engine] = {"task_id": task["id"], "status": result["status"], "candidates": len(result.get("result_ids", [])),
                            "error": result.get("error"), "calls": result.get("llm_calls"), "tokens": result.get("llm_tokens")}
        Path("reports").mkdir(exist_ok=True)
        Path("reports/engines.json").write_text(json.dumps(outcomes, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({engine: outcomes[engine]}, ensure_ascii=True), flush=True)
    if any(v["status"] != "completed" or v["candidates"] < 1 for v in outcomes.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
