"""Explicit live verification. Never writes request credentials or response bodies."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx
from minermaster.connectors import acquire
from minermaster.store import Workspace


def main():
    store = Workspace("workspace")
    report = {}
    for source, symbol, asset, market in [("yahoo", "AAPL", "equity", "US"), ("binance", "BTCUSDT", "crypto_spot", "Binance")]:
        try:
            record = acquire(store, source, symbol, "2024-01-01", "2024-01-04", "1d", asset, market)
            report[source] = {"status": "ok", "dataset_id": record["id"], "rows": record["rows"]}
        except Exception as exc:
            report[source] = {"status": "failed", "category": getattr(exc, "category", type(exc).__name__)}
    key = os.getenv("DEEPSEEK_API_KEY")
    if not key:
        report["deepseek"] = {"status": "missing_key"}
    else:
        try:
            with httpx.Client(timeout=20) as client:
                response = client.get("https://api.deepseek.com/models", headers={"Authorization": "Bearer " + key})
                report["deepseek"] = {"http_status": response.status_code}
                if response.is_success:
                    report["deepseek"]["model_ids"] = [x["id"] for x in response.json().get("data", [])]
        except httpx.RequestError:
            report["deepseek"] = {"status": "network_failed"}
    Path("reports").mkdir(exist_ok=True)
    Path("reports/live-connections.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
