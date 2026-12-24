"""Inspect a complete directory in the worker before publishing its dataset."""
from pathlib import Path
import re

from .batch_io import source_columns
from .ingestion import publish
from .local_data import Discovery, select_sources, source_hint
from .resources import BudgetExceeded


def settings(root, first, columns, metadata, mapping):
    hints = {key: value for key, value in source_hint(first).items() if value is not None}
    adapter = metadata.get("adapter", hints.get("adapter"))
    crypto = adapter in {"tardis_trades", "tardis_snapshot"}
    slug = re.sub(r"[^a-z0-9]+", "_", root.name.lower()).strip("_")[:32].rstrip("_")
    if re.fullmatch(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", slug):
        slug = "folder"
    meta = {
        "asset_class": "equity", "market": "cn", "data_type": "bars", "frequency": "1d",
        "source": "local", "timezone": "UTC" if crypto else "Asia/Shanghai",
        "dataset_slug": slug or "local_folder", "display_name": root.name,
        **hints, **metadata,
    }
    if "frequency" not in metadata:
        if adapter == "l1":
            meta["frequency"] = "1min"
        elif crypto:
            meta["frequency"] = "event"
    if crypto:
        meta.setdefault("time_unit", "us")
    if adapter == "l1":
        meta.setdefault("partition_semantics", "trading_date")
    result = dict(mapping)
    candidates = {
        "symbol": ("symbol", "instrument_id", "secID", "ts_code", "ticker", "code"),
        "close": ("close", "closePrice_raw_derived", "closePrice"),
    }
    if adapter != "l1" and meta["data_type"] != "financials":
        candidates["timestamp"] = ("timestamp", "tradeDate", "datetime", "date", "trading_date", "trade_date")
    if meta["data_type"] == "trades":
        candidates.update(price=("price",), quantity=("quantity", "amount", "size"))
    if meta["data_type"] == "financials":
        candidates["period_end"] = ("period_end", "end_date")
        # Announcement availability must be explicitly confirmed.
        if "available_at" in columns:
            candidates["available_at"] = ("available_at",)
    for target, aliases in candidates.items():
        if target not in result.values() and target not in columns:
            raw = next((key for key in aliases if key in columns and key not in result), None)
            if raw:
                result[raw] = target
    if "timestamp_format" not in meta and adapter == "daily_data" and result.get("trade_date") == "timestamp":
        meta["timestamp_format"] = "%Y%m%d"
    return meta, result, hints


def publish_folder(store, folder, *, budget, meter, publication_id, progress,
                   metadata=None, mapping=None, prefer=None, financial=None, industry=None, **params):
    root = Path(folder.strip().strip('"')).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("整文件夹导入需要一个本机文件夹路径")
    from .financial import REVIEW_ONLY, date_field, profile
    table = profile(root)
    if root.name.lower() == "14_financials":
        raise ValueError("财务根目录有不同表结构，请先预览财务目录并按表登记")
    if table in REVIEW_ONLY:
        raise ValueError(REVIEW_ONLY[table])
    if table:
        if not isinstance(financial, dict) or financial.get("confirmed") is not True:
            raise ValueError("请在财务目录预览中确认按上海时区次自然日起可用")
        metadata = {**(metadata or {}), "data_type": "financials", "timezone": "Asia/Shanghai",
                    "financial_profile": table, "availability_rule": "next_calendar_day",
                    "available_at_format": "%Y%m%d", "timestamp_semantics": "available_at",
                    "adapter": "daily_data"}
        mapping = {"ts_code": "symbol", "end_date": "period_end", date_field(table): "available_at"}
    elif financial is not None:
        raise ValueError("财务预设只适用于已识别的 Tushare 子表")
    cursor = Discovery(root, budget)
    paths = []
    checked = 0
    metadata_size = 0
    try:
        while True:
            meter.check(metadata_size)
            page = cursor.page(cancelled=meter.cancelled)
            checked += page["checked"]
            for item in page["files"]:
                paths.append(item["path"])
                metadata_size += 1024 + 12 * len(item["path"])
            if budget.memory_mb is not None and metadata_size > min(64 * 1024**2, budget.memory_mb * 1024**2 // 8):
                raise BudgetExceeded("目录清单超出内存预算，请选择子文件夹或增加预算")
            progress({**meter.report(), "phase": "discover", "checked_entries": checked, "files_found": len(paths)})
            if not page["has_more"]:
                break
    finally:
        cursor.close()
    if not paths:
        raise ValueError("文件夹内没有可导入的 CSV、CSV.GZ、Parquet 或 Feather 文件")
    files = select_sources(sorted(paths, key=str.casefold), prefer or "csv.gz")
    expected = None
    for index, file in enumerate(files, start=1):
        meter.check(metadata_size)
        try:
            columns = source_columns(file, meter)
            if not columns or len(set(columns)) != len(columns):
                raise ValueError("字段为空或重复")
        except (OSError, ValueError) as exc:
            raise ValueError(f"无法读取文件字段 {file}: {exc}") from exc
        if expected is None:
            expected = set(columns)
            meta, resolved_mapping, hints = settings(root, file, columns, metadata or {}, mapping or {})
        elif set(columns) != expected or {k: v for k, v in source_hint(file).items() if v is not None} != hints:
            raise ValueError(f"文件夹含不同结构或类型：{files[0]} 与 {file}。请选择结构一致的子文件夹")
        if index % budget.page_size == 0 or index == len(files):
            progress({**meter.report(), "phase": "validate", "files_found": len(paths),
                      "files_total": len(files), "files_checked": index})
    count = len(files)
    mapped = {resolved_mapping.get(field, field) for field in expected}
    required = {"timestamp", "symbol"}
    if meta.get("adapter") == "l1":
        required = {"trading_date", "trade_time", "symbol"}
    elif meta["data_type"] == "financials":
        required = {"symbol", "available_at", "period_end"}
    elif meta["data_type"] == "trades":
        required.update(("price", "quantity"))
    if missing := sorted(required - mapped):
        raise ValueError(f"{files[0]} 缺少标准字段 {', '.join(missing)}，请在字段映射中指定对应列")
    if table:
        raw_required = {"ts_code", "end_date", "ann_date", date_field(table)}
        if date_field(table) == "f_ann_date":
            raw_required.add("report_type")
        if missing := raw_required - expected:
            raise ValueError(f"财务子表缺少源字段 {'、'.join(sorted(missing))}")
    summary = {"folder": str(root), "files_found": len(paths), "files_total": count,
               "duplicate_copies": len(paths) - count}
    if meta["data_type"] == "industry":
        from .industry import LABEL, NEW_COLUMNS
        if not isinstance(industry, dict) or not industry.get("security_master"):
            raise ValueError("行业登记需要证券主表路径")
        if not {"ticker", "tradeDate", LABEL} <= expected:
            raise ValueError("行业哑变量文件需要 ticker、tradeDate 和 industryID1")
        dates = [Path(file).name.split(".")[0] for file in files]
        if len(set(dates)) != len(dates):
            raise ValueError("行业文件存在重复交易日分片")
        meta.update(industry_profile="daily_dummies", industry_new_columns=sorted(expected & NEW_COLUMNS),
                    timezone="Asia/Shanghai", partition_timezone="Asia/Shanghai")
        if not (metadata or {}).get("dataset_slug"):
            meta["dataset_slug"] = "industry_dummies"
    elif industry is not None:
        raise ValueError("行业配置仅适用于行业目录")
    progress({**meter.report(), **summary, "phase": "import"})
    return publish(store, files, meta, resolved_mapping, budget=budget, meter=meter,
                   publication_id=publication_id, folder_summary=summary,
                   financial_evidence_path=(financial or {}).get("evidence_path"),
                   industry=industry,
                   progress=lambda value: progress({**value, **summary, "phase": "import"}), **params)
