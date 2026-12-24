"""Read-only source discovery, identity checks, and workspace naming."""
from collections import deque
from hashlib import sha256
import os
from pathlib import Path
import re

from .resources import Budget


def file_format(path):
    name = Path(path).name.lower()
    for suffix in (".csv.gz", ".csv", ".parquet", ".feather"):
        if name.endswith(suffix):
            return suffix[1:]
    raise ValueError("支持 CSV、CSV.GZ、Parquet 和 Feather V2")


def source_hint(path):
    folder = {part.lower() for part in Path(path).parts}
    if "l1_data" in folder:
        return dict(adapter="l1", data_type="orderbook", asset_class="equity", market="cn", book_kind="snapshot")
    if "tardis_crypto" in folder:
        name = Path(path).name.lower()
        kind = "orderbook" if "book_snapshot" in name else "trades" if "_trades_" in name else None
        return dict(adapter="tardis_snapshot" if kind == "orderbook" else "tardis_trades",
                    data_type=kind, asset_class="crypto_derivative" if "binance-futures" in name else None,
                    market="binance" if name.startswith("binance") else None)
    if "daily_data" in folder:
        by_folder = {
            "06_stock_daily": "bars", "07_adjustment": "adjustment", "14_financials": "financials",
            "04_industry": "industry", "03_barra_style": "risk_exposure", "11_barra_returns": "risk_returns",
            "10_index_futures": "bars",
        }
        feature = next((value for key, value in by_folder.items() if key in folder), None)
        return dict(adapter="daily_data", data_type=feature, market="cn",
                    asset_class="futures" if "10_index_futures" in folder else "equity")
    return {}


def code(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9]+(?:[_-][a-z0-9]+)*", value):
        raise ValueError(f"无效目录代码: {value!r}")
    if re.fullmatch(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", value):
        raise ValueError(f"Windows 保留名称: {value}")
    return value


def version_path(store, metadata, slug, dataset_id, version):
    if len(code(slug)) > 32:
        raise ValueError("数据集短名最多 32 字符")
    if not all(re.fullmatch(r"[0-9a-f]{32}", value) for value in (dataset_id, version)):
        raise ValueError("数据集和版本标识必须是 32 位小写十六进制")
    keys = ("asset_class", "market", "data_type", "frequency", "source")
    parts = [code(metadata[key].lower()) for key in keys]
    base = store.root / "datasets"
    relative = "/".join(["datasets", *parts, f"{slug}--{dataset_id}", f"v-{version}"])
    destination = store.path(relative)
    if base.resolve() != base or destination != store.root / relative:
        raise ValueError("数据集目录不能经过符号链接或目录联接")
    example = destination / "date=2000-01-01" / "part-000000.parquet"
    if os.name == "nt" and len(str(example).encode("utf-16-le")) // 2 >= 260:
        raise ValueError("目录路径过长，请使用更短的短名或工作区路径")
    return relative


class Discovery:
    """A live cursor retains directory iterators instead of loading whole folders."""
    def __init__(self, root, budget=None):
        self.root = Path(str(root).strip().strip('"')).resolve(strict=True)
        self.budget = budget or Budget()
        self.stack = deque()
        self.single = self.root if self.root.is_file() else None
        if self.single is None:
            self.stack.append(os.scandir(self.root))

    def close(self):
        self.single = None
        while self.stack:
            self.stack.pop().close()

    def page(self, cancelled=None):
        results = []
        checked = 0
        while (self.stack or self.single) and len(results) < self.budget.page_size and checked < self.budget.discovery_entries:
            if cancelled and cancelled():
                self.close()
                raise InterruptedError("目录发现已取消")
            if self.single:
                path, self.single = self.single, None
            else:
                entry = next(self.stack[-1], None)
                if entry is None:
                    self.stack.pop().close()
                    continue
                checked += 1
                path = Path(entry.path)
                if entry.is_symlink() or getattr(path, "is_junction", lambda: False)():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    self.stack.append(os.scandir(path))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            try:
                fmt = file_format(path)
            except ValueError:
                continue
            results.append(dict(path=str(path), format=fmt, bytes=path.stat().st_size, hints=source_hint(path)))
        return dict(files=results, checked=checked, has_more=bool(self.stack or self.single))


def source_record(path, meter, checksum=False):
    path = Path(path).resolve(strict=True)
    stat = path.stat()
    result = dict(path=str(path), size=stat.st_size, mtime_ns=stat.st_mtime_ns,
                  format=file_format(path), integrity="size_mtime")
    if checksum:
        digest = sha256()
        with path.open("rb") as stream:
            while block := stream.read(meter.budget.parse_bytes):
                meter.check(len(block))
                meter.scan(len(block))
                meter.source_bytes += len(block)
                digest.update(block)
        after = path.stat()
        if (after.st_size, after.st_mtime_ns) != (stat.st_size, stat.st_mtime_ns):
            raise ValueError("计算校验值时源文件发生变化")
        result.update(integrity="sha256", sha256=digest.hexdigest())
    return result


def verify_source(record, meter):
    try:
        current = source_record(record["path"], meter, record.get("integrity") == "sha256")
    except OSError as exc:
        raise ValueError(f"外部源文件不可用: {record['path']}") from exc
    if current != record:
        raise ValueError(f"外部源文件已变化，请登记新版本: {record['path']}")


def select_sources(paths, prefer=None):
    groups = {}
    for value in paths:
        path = Path(value).resolve(strict=True)
        fmt = file_format(path)
        key = path.with_suffix("") if fmt == "csv.gz" else path
        groups.setdefault(str(key).casefold() if os.name == "nt" else str(key), {})[fmt] = path
    selected = []
    for options in groups.values():
        if len(options) > 1 and prefer not in options:
            raise ValueError("发现同名 CSV 与 CSV.GZ，请选择优先副本")
        selected.append(options[prefer] if prefer in options else next(iter(options.values())))
    return selected
