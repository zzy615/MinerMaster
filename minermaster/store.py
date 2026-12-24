"""Versioned SQLite metadata and immutable, compressed data files."""
import hashlib
import json
import os
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

SCHEMA_VERSION = 1


def uid():
    return uuid.uuid4().hex


def encode(value):
    return json.dumps(value, ensure_ascii=False, default=str, allow_nan=False)


def dataset_inputs(params):
    return {params.get("dataset_id"), params.get("price_dataset_id"), params.get("balance_dataset_id"),
            *(source.get("dataset_id") for source in params.get("auxiliary_sources") or [])} - {None}


class Workspace:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "catalog.sqlite"
        with self.connect() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, SCHEMA_VERSION):
                raise ValueError(f"工作区结构版本 {version} 不兼容，当前支持 {SCHEMA_VERSION}")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS records (
                    kind TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL,
                    PRIMARY KEY(kind,id));
                CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT OR IGNORE INTO metadata VALUES('library_revision','0');
                PRAGMA user_version=1;
            """)
        for name in ("datasets", "artifacts", "cache", "staging"):
            (self.root / name).mkdir(exist_ok=True)

    @contextmanager
    def connect(self, immediate=False):
        db = sqlite3.connect(self.db_path, timeout=30)
        db.execute("PRAGMA journal_mode=WAL")
        try:
            if immediate:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def put(self, kind, body, db=None):
        body = dict(body)
        body.setdefault("id", uid())
        if db is None:
            with self.connect() as connection:
                return self.put(kind, body, connection)
        db.execute("INSERT INTO records VALUES(?,?,?) ON CONFLICT(kind,id) DO UPDATE SET body=excluded.body",
                   (kind, body["id"], encode(body)))
        return body

    def get(self, kind, ident, db=None):
        if db is None:
            with self.connect() as connection:
                return self.get(kind, ident, connection)
        row = db.execute("SELECT body FROM records WHERE kind=? AND id=?", (kind, ident)).fetchone()
        if row is None:
            raise KeyError(f"未找到 {kind}: {ident}")
        return json.loads(row[0])

    def list(self, kind, db=None):
        if db is None:
            with self.connect() as connection:
                return self.list(kind, connection)
        return [json.loads(row[0]) for row in db.execute("SELECT body FROM records WHERE kind=? ORDER BY rowid DESC", (kind,))]

    def project(self, kind, fields, db):
        """Decode only the requested fields of potentially large records."""
        columns = ", ".join("json_extract(body, ?)" for _ in fields)
        rows = db.execute(f"SELECT {columns} FROM records WHERE kind=? ORDER BY rowid DESC",
                          (*fields.values(), kind))
        return [dict(zip(fields, row)) for row in rows]

    def find(self, kind, ident, db=None):
        try:
            return self.get(kind, ident, db)
        except KeyError:
            return None

    def path(self, relative):
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root) or path == self.root:
            raise ValueError("路径必须位于工作区内")
        return path

    def delete_dataset(self, ident):
        from .local_data import version_path

        with self.connect(immediate=True) as db:
            record = self.find("dataset", ident, db)
            if record is None:
                record = self.get("deleted_dataset", ident, db)
            else:
                if any(ident in dataset_inputs(task) for task in self.list("task", db)):
                    raise ValueError("该数据集已被研究任务引用，无法删除")
                for child in self.list("dataset", db):
                    parent = child.get("parent") or {}
                    if parent.get("dataset_id") == ident or any(s.get("id") == ident for s in parent.get("sources", [])):
                        raise ValueError("该数据集已被派生数据引用，无法删除")
                if any(job["status"] in {"queued", "running", "cancelling"} and ident in dataset_inputs(job["params"])
                       for job in self.list("data_job", db)):
                    raise ValueError("该数据集有正在处理的作业，请等待或取消作业")
            if record.get("manifest_schema_version") != 2 or record["path"] != version_path(
                    self, record, record["dataset_slug"], record["dataset_id"], record["version"]):
                raise ValueError("无法核实该版本的工作区路径，停止删除")
            path = self.path(record["path"])
            if any(Path(source["path"]).resolve().is_relative_to(path)
                   for dataset in self.list("dataset", db) for source in dataset.get("source_files", [])):
                raise ValueError("该目录包含已登记的源文件，无法删除")
            self.put("deleted_dataset", record, db)
            db.execute("DELETE FROM records WHERE kind='dataset' AND id=?", (ident,))
        # The deletion record makes cleanup retryable if Windows holds a shard open.
        try:
            shutil.rmtree(path)
        except FileNotFoundError:
            if path.exists():
                raise
        return {"id": ident, "status": "deleted"}

    def import_frame(self, frame, metadata, mapping, parent=None, meter=None):
        required = {"asset_class", "market", "data_type", "frequency", "source", "timezone"}
        if not required.issubset(metadata):
            raise ValueError(f"缺少元数据: {sorted(required - metadata.keys())}")
        contract = metadata.get("contract")
        if contract is not None:
            if contract.get("multiplier", 0) <= 0 or not contract.get("settlement_currency"):
                raise ValueError("合约需要正乘数和结算币种")
            if not (contract.get("expiry") or contract.get("perpetual")):
                raise ValueError("合约需要到期日期或永续标记")
        if not {"timestamp", "symbol"}.issubset(mapping.values()):
            raise ValueError("必须映射 timestamp 和 symbol")
        if not set(mapping).issubset(frame.columns):
            raise ValueError("字段映射引用不存在的原始列")
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("标准字段映射不能重名")
        if meter:
            meter.check(int(frame.memory_usage(deep=True).sum()) * 4)
        data = frame.rename(columns=mapping).copy()
        if len(set(data.columns)) != len(data.columns):
            raise ValueError("映射后字段名重复")
        if data.empty or data.symbol.isna().any():
            raise ValueError("数据为空或缺少标的标识")
        data["symbol"] = data.symbol.astype(str)
        if pd.api.types.is_numeric_dtype(data.timestamp) and not (metadata.get("time_unit") or metadata.get("timestamp_format")):
            raise ValueError("数值时间列需要显式 time_unit 或 timestamp_format")
        times = pd.to_datetime(data.timestamp, errors="raise", unit=metadata.get("time_unit"), format=metadata.get("timestamp_format"))
        if times.dt.tz is None:
            times = times.dt.tz_localize(metadata["timezone"], ambiguous="raise", nonexistent="raise")
        data["timestamp"] = times.dt.tz_convert("UTC")
        if data.timestamp.isna().any():
            raise ValueError("缺少有效时间")
        if metadata["data_type"] == "trades":
            if not {"price", "quantity"}.issubset(data) or data[["price", "quantity"]].isna().any().any() or (data.price <= 0).any() or (data.quantity < 0).any():
                raise ValueError("逐笔需要有效 price 和 quantity")
        if metadata["data_type"] == "orderbook":
            from .events import OrderBook
            if not {"kind", "sequence", "bids", "asks"}.issubset(data):
                raise ValueError("订单簿需要 kind、sequence、bids、asks")
            for _, group in data.groupby("symbol"):
                book = OrderBook()
                for row in group.sort_values("timestamp").to_dict("records"):
                    bids = json.loads(row["bids"]) if isinstance(row["bids"], str) else row["bids"]
                    asks = json.loads(row["asks"]) if isinstance(row["asks"], str) else row["asks"]
                    first = row.get("first_sequence")
                    book.update(row["kind"], row["sequence"], bids, asks, first if first is not None and pd.notna(first) else None)
        if metadata["data_type"] == "financials":
            if not {"period_end", "available_at"}.issubset(data):
                raise ValueError("财务数据需要 period_end 与 available_at")
            available = pd.to_datetime(data.available_at, errors="raise")
            if available.dt.tz is None:
                available = available.dt.tz_localize(metadata["timezone"], ambiguous="raise", nonexistent="raise")
            available = available.dt.tz_convert("UTC")
            if available.isna().any() or data.period_end.isna().any():
                raise ValueError("财务报告期和可用时间不能为空")
            data["available_at"] = available
            data["timestamp"] = available  # research alignment follows availability
        ident, version = uid(), uid()
        from .local_data import version_path
        from .resources import Budget, BudgetExceeded, Meter
        slug = metadata.get("dataset_slug", "dataset")
        relative = version_path(self, metadata, slug, ident, version)
        stage = self.path(f"staging/{version}")
        stage.mkdir()
        try:
            meter = meter or Meter(Budget(memory_mb=None, seconds=None))
            budget = meter.budget
            partition_timezone = metadata["timezone"]
            shards = []
            for day, part in data.groupby(data.timestamp.dt.tz_convert(partition_timezone).dt.strftime("%Y-%m-%d")):
                folder = stage / f"date={day}"
                folder.mkdir()
                part = part.sort_values(["timestamp", "symbol"], kind="stable")
                for number, offset in enumerate(range(0, len(part), budget.batch_rows)):
                    rel = f"date={day}/part-{number:06d}.parquet"
                    batch = part.iloc[offset:offset + budget.batch_rows]
                    size = int(batch.memory_usage(deep=True).sum())
                    meter.check(size * 3)
                    if size > budget.shard_decoded_bytes or number > 999999:
                        raise BudgetExceeded("托管分片大小或数量超过上限")
                    batch.to_parquet(stage / rel, index=False, compression="zstd")
                    used = (stage / rel).stat().st_size
                    if used > budget.shard_bytes:
                        raise BudgetExceeded("托管分片写盘大小超过上限")
                    meter.output(used)
                    shards.append(dict(path=rel, rows=len(batch), bytes=used))
            manifest = {**metadata, "id": ident, "dataset_id": ident, "version": version, "path": relative,
                        "manifest_schema_version": 2, "storage_mode": "managed", "dataset_slug": slug,
                        "scope_required": False, "partition_timezone": partition_timezone,
                        "partition_semantics": "local_date", "format": "parquet", "compression": "zstd", "shards": shards,
                        "rows": len(data), "mapping": mapping, "parent": parent,
                        "symbols": sorted(data.symbol.unique().tolist()),
                        "fields": [{"name": c, "dtype": str(frame[c].dtype), "mapped_to": mapping.get(c, c)} for c in frame],
                        "created_at": datetime.now(timezone.utc).isoformat()}
            (stage / "manifest.json").write_text(encode(manifest), encoding="utf-8")
            destination = self.path(relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            meter.check()
            os.replace(stage, destination)
            self.put("dataset", manifest)
            return manifest
        except BaseException as exc:
            self.put("diagnostic", {"operation": "import", "error": type(exc).__name__, "message": str(exc)})
            raise

    def import_file(self, filename, metadata, mapping):
        path = Path(filename)
        from .batch_io import batches
        from .resources import Budget, MIB, BudgetExceeded, Meter
        if path.stat().st_size > 8 * MIB:
            raise BudgetExceeded("文件超过同步导入上限，请使用本地数据转换作业")
        try:
            meter = Meter(Budget.for_local_read(seconds=None))
            strings = [name for name, standard in mapping.items() if standard == "symbol"]
            parts, size = [], 0
            for part in batches(path, meter, strings=strings):
                size += int(part.memory_usage(deep=True).sum())
                if size > 16 * MIB:
                    raise BudgetExceeded("解码后超过同步导入上限，请使用本地数据转换作业")
                meter.check(size * 4)
                parts.append(part)
            if not parts:
                raise ValueError("数据为空")
            return self.import_frame(pd.concat(parts, ignore_index=True), metadata, mapping, meter=meter)
        except Exception as exc:
            self.put("diagnostic", {"operation": "import", "message": str(exc)})
            raise

    def read(self, ident, columns=None, start=None, end=None, symbols=None, meter=None):
        from .ingestion import materialize
        from .resources import Budget, Meter

        record = self.get("dataset", ident)
        return materialize(self, record, meter or Meter(Budget(memory_mb=2048, scan_bytes=128 * 1024**2)),
                           columns=columns, start=start, end=end, symbols=symbols)

    def cache_key(self, definition):
        return hashlib.sha256(json.dumps(definition, sort_keys=True, default=str).encode()).hexdigest()

    def clear_cache(self):
        directory = self.path("cache")
        for file in directory.iterdir():
            target = file.resolve()
            if not target.is_relative_to(directory) or file.is_symlink():
                raise ValueError("拒绝清理链接或工作区外文件")
            if target.is_file():
                target.unlink()

    def backup(self, destination):
        target = Path(destination).resolve()
        if target.is_relative_to(self.root) or self.root.is_relative_to(target):
            raise ValueError("备份位置必须与工作区分离")
        target.mkdir(parents=True, exist_ok=False)
        with self.connect(immediate=True) as db:
            backup_db = sqlite3.connect(target / "catalog.sqlite")
            try:
                # SQLite backup uses a separate reader to avoid backing up an active write transaction.
                with sqlite3.connect(self.db_path) as source:
                    source.backup(backup_db)
            finally:
                backup_db.close()
            for name in ("datasets", "artifacts"):
                shutil.copytree(self.root / name, target / name)
            relocations = {(item["dataset_id"], item["original_path"]): item["replacement"]
                           for item in self.list("source_relocation", db)}
            dependencies = [{"dataset_id": record["id"],
                             "source_files": [relocations.get((record["id"], source["path"]), source)
                                              for source in record["source_files"]]}
                            for record in self.list("dataset", db) if record.get("storage_mode") == "external"]
            (target / "backup-manifest.json").write_text(
                encode({"external_dependencies": dependencies, "includes_external_source_data": False}),
                encoding="utf-8",
            )
        return target
