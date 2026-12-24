import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from minermaster.llm import DeepSeek
from minermaster.formula import builtin_catalog
from minermaster.store import Workspace

store = Workspace("workspace")
llm = DeepSeek(store, "live-llm-verification", max_calls=1)
result = llm.propose("Explore price-volume reversal using only historical information.", ["close", "volume"],
                     builtin_catalog())
report = {"model": llm.settings.llm_model, "hypothesis": result["hypothesis"], "branches": result["branches"],
          "calls": llm.calls, "tokens": llm.tokens}
Path("reports").mkdir(exist_ok=True)
Path("reports/live-llm.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"model": report["model"], "branch_count": len(result["branches"]), "calls": llm.calls, "tokens": llm.tokens}))
