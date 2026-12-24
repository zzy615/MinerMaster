"""Schedule financial-imputation work from published directory imports."""
import json
from pathlib import Path

from .financial_imputation import BASE, METHOD
from .resources import Budget
from .store import uid


OPERATION = "financial_imputation"
INDICATOR = "04_tushare_fina_indicator"
BALANCE = "02_tushare_balancesheet"
REQUIRED = {INDICATOR: set(BASE), BALANCE: {"comp_type"}}


def missing_fields(record):
    return sorted(REQUIRED[record["financial_profile"]] - {field["mapped_to"] for field in record["fields"]})


def schedule(store, record, db):
    profile = record.get("financial_profile")
    folder = (record.get("folder_import") or {}).get("folder")
    if profile not in REQUIRED or not folder:
        return None
    if absent := missing_fields(record):
        return {"status": "missing_fields", "profile": profile, "fields": absent}
    other = BALANCE if profile == INDICATOR else INDICATOR
    root = Path(folder).parent
    candidates = store.project("dataset", {"id": "$.id", "profile": "$.financial_profile",
                                           "folder": "$.folder_import.folder"}, db)
    counterpart = None
    unavailable = None
    for item in candidates:
        if item["profile"] != other or not item["folder"] or Path(item["folder"]).parent != root:
            continue
        candidate = store.get("dataset", item["id"], db)
        if absent := missing_fields(candidate):
            unavailable = unavailable or absent
            continue
        counterpart = candidate
        break
    if counterpart is None:
        if unavailable:
            return {"status": "missing_fields", "profile": other, "fields": unavailable}
        return {"status": "waiting", "profile": other}
    indicator, balance = (record, counterpart) if profile == INDICATOR else (counterpart, record)
    sources = [{"id": item["id"], "version": item["version"]} for item in (indicator, balance)]
    source_ids = [item["id"] for item in sources]
    for published in published_panels(store, db):
        if published["parent"].get("sources") == sources and published["imputation"].get("method") == METHOD:
            return {"status": "reused", "dataset_id": published["id"], "audit": published["imputation"]["audit"],
                    "source_ids": source_ids}
    params = {"dataset_id": indicator["id"], "dataset_version": indicator["version"],
              "balance_dataset_id": balance["id"], "balance_dataset_version": balance["version"]}
    ident = store.cache_key({"operation": OPERATION, "method": METHOD, "sources": sources})[:32]
    job = store.find("data_job", ident, db)
    if job is None or job["status"] in {"completed", "cancelled"}:
        budget = Budget.for_local_read(seconds=None)
        job = store.put("data_job", {"id": ident, "status": "queued", "operation": OPERATION,
                                     "params": params, "budget": budget.effective()}, db)
    return {"status": job["status"], "job_id": ident, "source_ids": source_ids}


def published_panels(store, db):
    for row in store.project("dataset", {"id": "$.id", "version": "$.version", "parent": "$.parent",
                                          "imputation": "$.financial_imputation"}, db):
        if row["imputation"] and row["parent"]:
            yield {**row, "imputation": json.loads(row["imputation"]), "parent": json.loads(row["parent"])}


def run_job(store, ident, params, meter, progress):
    from .financial_imputation_report import run

    indicator = store.get("dataset", params["dataset_id"])
    balance = store.get("dataset", params["balance_dataset_id"])
    for record, expected, version in ((indicator, INDICATOR, params["dataset_version"]),
                                      (balance, BALANCE, params["balance_dataset_version"])):
        if record.get("financial_profile") != expected or record["version"] != version or missing_fields(record):
            raise ValueError("自动填补的财务输入版本或字段已失效")
    with store.connect() as db:
        recovered = next((row for row in published_panels(store, db)
                          if row["imputation"].get("job_id") == ident), None)
    if recovered:
        audit = (store.root.parent / recovered["imputation"]["audit"]).resolve()
        if not audit.is_relative_to(store.path("artifacts/financial-imputation")):
            raise ValueError("自动填补审计目录不在工作区工件目录")
        info = json.loads((audit / "summary.json").read_text(encoding="utf-8"))
        info["dataset"] = {"id": recovered["id"], "version": recovered["version"]}
    else:
        audit = store.path(f"artifacts/financial-imputation/{ident}-{uid()[:8]}")
        info = run(store, indicator, balance, audit, meter, True, progress=progress, job_id=ident)
    return {**info, "dataset_id": info["dataset"]["id"], "audit": str(audit.relative_to(store.root))}
