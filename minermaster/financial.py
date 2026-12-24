"""Tushare financial catalog and original-disclosure timing."""
from collections import Counter
from itertools import islice
from pathlib import Path

import pandas as pd

from .batch_io import batches, source_columns
from .local_data import Discovery

FINANCIAL_TABLES = {
    "01_tushare_income": "利润表",
    "02_tushare_balancesheet": "资产负债表",
    "03_tushare_cashflow": "现金流量表",
    "04_tushare_fina_indicator": "财务指标",
    "05_tushare_fina_audit": "审计意见",
    "06_tushare_fina_mainbz": "主营构成",
    "07_tushare_disclosure_date": "财报披露计划",
}
REVIEW_ONLY = {
    "06_tushare_fina_mainbz": "源行缺少实际披露时点",
    "07_tushare_disclosure_date": "披露计划用于核对日期，不能证明财务数值版本",
}
REPORT_TYPES = {str(code) for code in range(1, 13)}


def profile(path):
    return next((p.lower() for p in reversed(Path(path).parts) if p.lower() in FINANCIAL_TABLES), None)


def date_field(table):
    return "f_ann_date" if table.startswith(("01_", "02_", "03_")) else "ann_date"


def date_values(series):
    return pd.to_datetime(series.astype("string"), format="%Y%m%d", errors="coerce")


def candidate_dates(frame, table):
    date = date_values(frame[date_field(table)])
    if date_field(table) == "f_ann_date":
        other = date_values(frame["ann_date"])
        date = date.where(other.isna() | (other <= date), other).where(date.notna())
    return date.where(date >= date_values(frame["end_date"]))


def next_day(date):
    return (date.dt.normalize() + pd.Timedelta(days=1)).dt.tz_localize("Asia/Shanghai").dt.tz_convert("UTC")


def financial_preview(path, meter, progress=lambda _: None):
    root = Path(str(path).strip().strip('"')).resolve(strict=True)
    if root.name.lower() in FINANCIAL_TABLES:
        folders = [root]
    elif root.name.lower() == "14_financials":
        folders = sorted(p for p in root.iterdir() if p.name.lower() in FINANCIAL_TABLES and p.is_dir()
                         and not p.is_symlink() and not getattr(p, "is_junction", lambda: False)())
    else:
        raise ValueError("请选择 14_financials 或其中的财务子表目录")
    if not folders:
        raise ValueError("未找到支持的财务子表目录")
    result = []
    for folder in folders:
        table = folder.name.lower()
        entry = {"table": table, "label": FINANCIAL_TABLES[table], "path": str(folder),
                 "reason": REVIEW_ONLY.get(table), "fields": [], "report_types": {}}
        result.append(entry)
        required = {"ts_code", "end_date", date_field(table), "ann_date"}
        if date_field(table) == "f_ann_date":
            required.add("report_type")
        found, rows, invalid, samples = 0, 0, 0, []
        types = Counter()
        cursor = Discovery(folder, meter.budget)
        try:
            while True:
                page = cursor.page(meter.cancelled)
                for file in page["files"]:
                    meter.check()
                    found += 1
                    columns = source_columns(file["path"], meter)
                    if not entry["fields"]:
                        entry["fields"] = columns
                    if entry["reason"]:
                        break
                    if not required <= set(columns):
                        entry["reason"] = f"源文件缺少字段 {'、'.join(sorted(required - set(columns)))}"
                        break
                    if set(columns) != set(entry["fields"]):
                        entry["reason"] = "子表包含不同字段结构，请检查源文件"
                        break
                    for batch in batches(file["path"], meter, sorted(required), strings=tuple(sorted(required))):
                        available = next_day(candidate_dates(batch, table))
                        rows += len(batch)
                        meter.rows += len(batch)
                        invalid += int(available.isna().sum())
                        if "report_type" in batch:
                            codes = batch.report_type.astype("string").fillna("缺失")
                            types.update(codes.where(codes.isin(REPORT_TYPES | {"缺失"}), "未知"))
                        else:
                            types["无类型"] += len(batch)
                        if len(samples) < meter.budget.preview_rows:
                            samples.extend(islice(({"symbol": symbol, "period_end": period, "announcement": str(ann),
                                            "available_at": stamp.isoformat() if pd.notna(stamp) else None}
                                           for symbol, period, ann, stamp in zip(batch.ts_code, batch.end_date,
                                               batch[date_field(table)], available)
                                           if pd.notna(symbol) and pd.notna(period)),
                                           meter.budget.preview_rows - len(samples)))
                    if found % meter.budget.page_size == 0:
                        progress({**meter.report(), "phase": "validate", "files_checked": found, "table": table})
                if entry["reason"] or not page["has_more"]:
                    break
        finally:
            cursor.close()
        if not found and not entry["reason"]:
            entry["reason"] = "没有可登记文件"
        entry.update(rows=rows, invalid_dates=invalid, report_types=dict(types), date_samples=samples,
                     date_column=date_field(table), selected_by_default=not entry["reason"],
                     evidence_status="等待提交首发证据", mapping={"ts_code": "symbol", "end_date": "period_end",
                         date_field(table): "available_at"})
    return {"tables": result}
