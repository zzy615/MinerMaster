from dataclasses import replace
import gzip
import os
from pathlib import Path
import subprocess
import sys
import time

import pandas as pd
import pytest

from minermaster.data_jobs import DataJobs, TERMINAL
from minermaster.ingestion import publish
from minermaster.local_data import Discovery, select_sources, version_path
from minermaster.resources import Budget, BudgetExceeded, Meter, ResourcePool
from minermaster.store import Workspace


META = dict(asset_class="equity", market="CN", data_type="bars", frequency="1d", source="local",
            timezone="Asia/Shanghai", dataset_slug="daily_stock", display_name="股票日线")
MAPPING = {"date": "timestamp", "ticker": "symbol"}


def test_budget_and_shared_reservations(monkeypatch):
    from types import SimpleNamespace
    from minermaster import resources
    monkeypatch.setattr(resources.psutil, "virtual_memory", lambda: SimpleNamespace(available=1024**3))
    assert ResourcePool().limit_mb == 128
    pool = ResourcePool(600)
    assert pool.acquire("data1", "data", 350)
    assert not pool.acquire("research", "research", 300)
    assert not pool.acquire("data2", "data", 100)
    pool.release("data1")
    assert pool.acquire("research", "research", 300)
    pool.release("research")
    assert pool.acquire("data3", "data", 350)
    assert pool.allocate("fixed", "research", 500, fixed=True) is None
    assert pool.allocate("auto", "research", 600, fixed=False) == 250
    assert pool.allocate("second", "research", 600, fixed=False) is None
    with pytest.raises(BudgetExceeded):
        pool.acquire("too-large", "data", 601)
    with pytest.raises(ValueError):
        Budget(batch_rows=0)
    with pytest.raises(ValueError):
        Budget(record_bytes=1024**3)
    assert Budget().effective()["batch_bytes"] == 8 * 1024**2


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object")
def test_windows_process_commit_limit():
    script = (
        "from minermaster.resources import windows_memory_limit\n"
        "handle = windows_memory_limit(128)\n"
        "try:\n"
        "    data = bytearray(192 * 1024**2)\n"
        "except MemoryError:\n"
        "    print('allocation rejected')\n"
        "else:\n"
        "    raise SystemExit(1)\n"
    )
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "allocation rejected" in result.stdout


def test_discovery_skip_and_cancel(tmp_path):
    folder = tmp_path / "source"
    folder.mkdir()
    (folder / "inner").mkdir()
    for path in (folder / "a.csv", folder / "inner/b.csv", folder / "readme.txt"):
        path.write_text("x\ny", encoding="utf-8")
    cursor = Discovery(folder, replace(Budget(), page_size=1, discovery_entries=1))
    seen = []
    while True:
        page = cursor.page()
        assert page["checked"] <= 1
        seen += [Path(item["path"]).name for item in page["files"]]
        if not page["has_more"]:
            break
    assert sorted(seen) == ["a.csv", "b.csv"]
    cursor = Discovery(folder)
    with pytest.raises(InterruptedError):
        cursor.page(lambda: True)


@pytest.mark.parametrize("fmt", ["parquet", "feather"])
def test_shards_roundtrip_and_reference(tmp_path, fmt):
    source = tmp_path / "daily.csv.gz"
    data = "date,ticker,close\n2025-01-02,000001,10\n2025-01-02,000002,12\n2025-01-03,000001,13\n"
    with gzip.open(source, "wt", encoding="utf-8") as stream:
        stream.write(data)
    store = Workspace(tmp_path / "work")
    budget = replace(Budget(), batch_rows=1)
    record = publish(store, [source], META, MAPPING, mode="managed", output=fmt, budget=budget)
    assert record["path"].startswith("datasets/equity/cn/bars/1d/local/daily_stock--")
    assert [shard["path"] for shard in record["shards"]] == [
        f"date=2025-01-02/part-000000.{fmt}", f"date=2025-01-02/part-000001.{fmt}",
        f"date=2025-01-03/part-000000.{fmt}"]
    assert store.read(record["id"], ["close"], symbols=["000001"]).close.tolist() == [10, 13]
    reference = publish(store, [source], META, MAPPING, dataset_id=record["dataset_id"], checksum=True)
    assert reference["path"] != record["path"]
    assert sorted(path.name for path in store.path(reference["path"]).iterdir()) == [
        "manifest.json", "sources-000000.json",
    ]
    assert store.read(reference["id"], ["symbol"]).symbol.tolist() == ["000001", "000002", "000001"]
    source.unlink()
    with pytest.raises(ValueError, match="不可用"):
        store.read(reference["id"])
    assert len(store.read(record["id"])) == 3


def test_names_duplicates_and_scan_caps(tmp_path):
    store = Workspace(tmp_path / "work")
    for name in ("con", "../daily", "too--many", "bad/name", "a" * 33):
        with pytest.raises(ValueError):
            version_path(store, META, name, "a" * 32, "b" * 32)
    csv = tmp_path / "a.csv"
    gz = tmp_path / "a.csv.gz"
    csv.write_text("date,ticker,close\n2025-01-02,A,10\n", encoding="utf-8")
    with gzip.open(gz, "wb") as stream:
        stream.write(csv.read_bytes())
    with pytest.raises(ValueError, match="副本"):
        select_sources([csv, gz])
    assert select_sources([csv, gz], "csv.gz") == [gz.resolve()]
    with pytest.raises(BudgetExceeded, match="扫描"):
        publish(store, [gz], META, MAPPING, budget=replace(Budget(), scan_bytes=20), mode="managed")
    assert not store.list("dataset")


def test_child_preview_and_budget_failure(tmp_path):
    source = tmp_path / "sample.csv"
    pd.DataFrame({"symbol": ["001", "002"], "close": [2.0, 3.0]}).to_csv(source, index=False)
    store = Workspace(tmp_path / "work")
    jobs = DataJobs(store, ResourcePool(768))
    try:
        for budget in ({}, {"scan_bytes": 5}):
            job = jobs.submit("preview", {"path": str(source)}, budget)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                result = store.get("data_job", job["id"])
                if result["status"] in TERMINAL:
                    break
                time.sleep(.1)
            assert result["status"] == "completed", result
            assert result["result"]["sample"][0]["symbol"] == "001"
    finally:
        jobs.close()


def test_warmup_and_nested_windows(tmp_path):
    from dataclasses import asdict
    from minermaster.evaluation import EvaluationConfig
    from minermaster.research_input import prepare
    from minermaster.formula import Runtime, panels

    csv = tmp_path / "warm.csv"
    pd.DataFrame({"date": pd.date_range("2025-01-01", periods=20),
                  "ticker": "000001", "close": range(20)}).to_csv(csv, index=False)
    store = Workspace(tmp_path / "work")
    data = publish(store, [csv], {**META, "timezone": "UTC"}, MAPPING, mode="managed", output="feather")
    cfg = EvaluationConfig(train_end="2025-01-09", test_start="2025-01-10", test_end="2025-01-18")
    plan, raw = prepare(store, dict(dataset_id=data["id"], evaluation=asdict(cfg), input_start="2025-01-06",
                                    symbols=["000001"], warmup_bars=3, fields=["close"]))
    assert plan["available_warmup_bars"] == 3 and plan["rows"] == 13
    rt = Runtime()
    expr = "ts_delta(ts_mean(close,3),1)"
    assert rt.history(expr) == 3
    actual = rt.compute(expr, panels(raw, ["close"]))
    expected = rt.compute(expr, panels(store.read(data["id"]), ["close"]))
    pd.testing.assert_frame_equal(actual.loc["2025-01-06":], expected.loc["2025-01-06":"2025-01-18"],
                                  check_freq=False)


def test_publication_retry_after_catalog_failure(tmp_path, monkeypatch):
    csv = tmp_path / "daily.csv"
    csv.write_text("date,ticker,close\n2025-01-02,000001,10\n", encoding="utf-8")
    store = Workspace(tmp_path / "work")
    original = store.put

    def fail(kind, body, db=None):
        if kind == "dataset":
            raise OSError("catalog write failed")
        return original(kind, body, db)

    ident = "a" * 32
    monkeypatch.setattr(store, "put", fail)
    with pytest.raises(OSError):
        publish(store, [csv], META, MAPPING, mode="managed", publication_id=ident)
    assert not store.list("dataset")
    assert (store.path(store.get("publication", ident)["path"]) / "manifest.json").is_file()
    monkeypatch.setattr(store, "put", original)
    result = publish(store, [csv], META, MAPPING, mode="managed", publication_id=ident)
    assert result["rows"] == 1
    assert publish(store, [csv], META, MAPPING, mode="managed", publication_id=ident) == result
    assert len(store.list("dataset")) == 1


def test_event_aggregation_across_out_of_order_shards(tmp_path):
    from minermaster.events import derive_bars, trades_to_bars

    source = tmp_path / "trades.csv"
    source.write_text(
        "timestamp,symbol,price,quantity\n"
        "2025-01-02T00:00:45Z,A,14,2\n2025-01-02T00:01:05Z,A,15,3\n"
        "2025-01-02T00:00:01Z,A,10,1\n2025-01-02T00:00:44Z,A,16,4\n",
        encoding="utf-8",
    )
    store = Workspace(tmp_path / "work")
    managed = publish(store, [source], {**META, "timezone": "UTC", "data_type": "trades"}, {},
                      mode="managed", budget=replace(Budget(), batch_rows=1))
    expected = trades_to_bars(store.read(managed["id"])).sort_values("timestamp")
    derived = derive_bars(store, managed["id"], meter=Meter(replace(Budget(memory_mb=2048), batch_rows=1)))
    actual = store.read(derived["id"]).sort_values("timestamp")
    pd.testing.assert_frame_equal(actual[expected.columns], expected, check_dtype=False)


def test_financial_asof_uses_known_announcements_across_batches(tmp_path):
    from minermaster.events import join_financials
    store = Workspace(tmp_path / "work")
    prices = pd.DataFrame(dict(timestamp=pd.date_range("2025-01-01", periods=5), symbol="A", close=1.0))
    financial = pd.DataFrame(dict(timestamp=["2024-12-29", "2024-12-15"], symbol="A",
                                  period_end=["2024-12-29", "2024-12-15"],
                                  available_at=["2025-01-04", "2025-01-02"], eps=[2.0, 1.0]))
    meta = {**META, "timezone": "UTC"}
    mapping = {"timestamp": "timestamp", "symbol": "symbol"}
    p = store.import_frame(prices, meta, mapping)
    f = store.import_frame(financial, {**meta, "data_type": "financials"}, mapping)
    result = join_financials(store, f["id"], p["id"], meter=Meter(replace(Budget(memory_mb=2048), batch_rows=1)),
                             start="2025-01-03", end="2025-01-05", symbols=["A"])
    assert store.read(result["id"]).eps.tolist() == [1.0, 2.0, 2.0]


def test_backup_manifest_and_verified_replacement(tmp_path):
    from minermaster.ingestion import rebind_source
    import shutil
    import json

    source = tmp_path / "daily.csv"
    source.write_text("date,ticker,close\n2025-01-02,A,10\n", encoding="utf-8")
    store = Workspace(tmp_path / "work")
    reference = publish(store, [source], META, MAPPING, checksum=True)
    duplicate_name = publish(store, [source], META, MAPPING, checksum=False)
    assert reference["dataset_id"] != duplicate_name["dataset_id"]
    assert reference["path"] != duplicate_name["path"]
    backup = store.backup(tmp_path / "backup")
    manifest = json.loads((backup / "backup-manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["external_dependencies"]) == 2
    assert not manifest["includes_external_source_data"]
    assert not list(backup.rglob("*.csv"))
    moved = tmp_path / "moved.csv"
    shutil.copyfile(source, moved)
    source.unlink()
    restored = Workspace(backup)
    with pytest.raises(ValueError, match="不可用"):
        restored.read(reference["id"])
    wrong = tmp_path / "wrong.csv"
    wrong.write_text("date,ticker,close\n2025-01-02,A,20\n", encoding="utf-8")
    with pytest.raises(ValueError, match="不一致"):
        rebind_source(restored, reference["id"], str(source), wrong, Meter(Budget()))
    rebind_source(restored, reference["id"], str(source), moved, Meter(Budget()))
    assert restored.read(reference["id"]).close.tolist() == [10]
    assert restored.get("dataset", reference["id"])["source_files"][0]["path"] == str(source)


def test_projected_parquet_and_feather_decode_limit(tmp_path):
    from minermaster.batch_io import batches
    import pyarrow as pa
    import pyarrow.parquet as pq

    pdframe = pd.DataFrame({"visible": range(100), "ignored": ["a" * 2048] * 100})
    parquet = tmp_path / "source.parquet"
    pq.write_table(pa.Table.from_pandas(pdframe), parquet, write_statistics=False, use_dictionary=False)
    meter = Meter(replace(Budget(), scan_bytes=15000))
    actual = pd.concat(batches(parquet, meter, ["visible"]))
    assert actual.visible.tolist() == list(range(100))
    assert "ignored" not in actual
    with pytest.raises(BudgetExceeded):
        list(batches(parquet, Meter(replace(Budget(), scan_bytes=15000))))
    feather = tmp_path / "source.feather"
    pdframe.to_feather(feather, compression="lz4")
    with pytest.raises(BudgetExceeded, match="解码上界"):
        list(batches(feather, Meter(replace(Budget(), shard_decoded_bytes=1000))))


def test_csv_quoted_multiline_and_oversized_record(tmp_path):
    from minermaster.batch_io import batches
    source = tmp_path / "quoted.csv.gz"
    with gzip.open(source, "wt", encoding="utf-8", newline="") as stream:
        stream.write('symbol,note\n000001,"a\nb"\n000002,"' + ('z' * 80) + '"\n')
    meter = Meter(replace(Budget(), batch_rows=1))
    frames = list(batches(source, meter, strings=["symbol"]))
    assert frames[0].iloc[0].to_dict() == {"symbol": "000001", "note": "a\nb"}
    with pytest.raises(BudgetExceeded, match="单条记录"):
        list(batches(source, Meter(replace(Budget(), record_bytes=40))))


def test_incremental_book_uses_history_before_range(tmp_path):
    from minermaster.events import derive_book_features
    store = Workspace(tmp_path / "work")
    frame = pd.DataFrame(dict(timestamp=["2025-01-02T00:00:00Z", "2025-01-02T00:01:00Z"],
                              symbol="A", kind=["snapshot", "delta"], sequence=[1, 2],
                              bids=["[[9,2]]", "[[9,4]]"], asks=["[[11,2]]", "[]"]))
    record = store.import_frame(frame, {**META, "data_type": "orderbook", "timezone": "UTC"},
                                {"timestamp": "timestamp", "symbol": "symbol"})
    sampled = derive_book_features(store, record["id"], start="2025-01-02T00:01:00Z",
                                   meter=Meter(replace(Budget(memory_mb=2048), batch_rows=1)))
    result = store.read(sampled["id"])
    assert result.close.tolist() == [10.0]
    assert result.imbalance.iloc[0] == pytest.approx(1 / 3)


def test_tardis_wide_snapshot_keeps_all_levels_and_timestamp(tmp_path):
    fields = {"symbol": ["XRPUSDT", "XRPUSDT"], "timestamp": [1704067200000000, 1704067200000000],
              "local_timestamp": [1704067200000100, 1704067200000200]}
    for side in ("bids", "asks"):
        for level in range(25):
            fields[f"{side}[{level}].price"] = [100 - level, 100 - level] if side == "bids" else [101 + level, 101 + level]
            fields[f"{side}[{level}].amount"] = [level + 1, level + 2]
    file = tmp_path / "book.csv"
    pd.DataFrame(fields).to_csv(file, index=False)
    meta = {**META, "adapter": "tardis_snapshot", "book_kind": "snapshot", "data_type": "orderbook",
            "timezone": "UTC", "time_unit": "us"}
    store = Workspace(tmp_path / "work")
    record = publish(store, [file], meta, {}, mode="managed", budget=replace(Budget(), batch_rows=1))
    data = store.read(record["id"])
    assert len(data.columns) == 103 and "sequence" not in data
    assert data["asks[24].amount"].tolist() == [25, 26]
    assert data.timestamp.iloc[0] == pd.Timestamp("2024-01-01T00:00:00Z")
    assert data.local_timestamp.tolist() == [1704067200000100, 1704067200000200]


def test_l1_combines_nanosecond_time_and_keeps_quantity_semantics(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    file = tmp_path / "l1.parquet"
    time = pa.array([34200000000001, 34200000000002], type=pa.int64()).cast(pa.time64("ns"))
    table = pa.table({"trading_date": ["2025-01-02", "2025-01-03"], "trade_time": time,
                      "instrument_id": ["A", "A"], "cum_volume": [5000, 10], "delta_volume": [1, 10],
                      "last_px": [10, 11], "mid_px": [9.5, 11.5], "stale": [False, True],
                      "bid_px_2": [0.0, 10.0], "bid_sz_2": [2600, 100]})
    pq.write_table(table, file)
    store = Workspace(tmp_path / "work")
    meta = {**META, "adapter": "l1", "book_kind": "snapshot", "data_type": "orderbook"}
    record = publish(store, [file], meta, {"instrument_id": "symbol"}, mode="managed", output="feather")
    data = store.read(record["id"])
    assert data.timestamp.iloc[0] == pd.Timestamp("2025-01-02T01:30:00.000000001Z")
    assert data.delta_volume.tolist() == [1, 10]
    assert data.cum_volume.tolist() == [5000, 10]
    assert data.stale.tolist() == [False, True]
    assert data[["bid_px_2", "bid_sz_2"]].iloc[0].tolist() == [0.0, 2600]


def test_cancel_after_first_shard_leaves_no_version(tmp_path):
    file = tmp_path / "daily.csv"
    file.write_text("date,ticker,close\n2025-01-02,A,10\n2025-01-03,A,11\n", encoding="utf-8")
    store = Workspace(tmp_path / "work")
    written = []
    budget = replace(Budget(), batch_rows=1)
    with pytest.raises(InterruptedError):
        publish(store, [file], META, MAPPING, mode="managed", budget=budget,
                meter=Meter(budget, cancelled=lambda: bool(written)), progress=written.append)
    assert len(written) == 1 and written[0]["written_bytes"] > 0
    assert not store.list("dataset")
    assert list((store.root / "staging").rglob("*.parquet"))
    assert file.read_text(encoding="utf-8").endswith("2025-01-03,A,11\n")


def test_sparse_panel_preflight_and_explicit_scope(tmp_path, monkeypatch):
    from dataclasses import asdict
    from minermaster.evaluation import EvaluationConfig
    from minermaster import research_input
    file = tmp_path / "daily.csv"
    file.write_text("date,ticker,close\n2025-01-02,A,10\n", encoding="utf-8")
    store = Workspace(tmp_path / "work")
    record = publish(store, [file], META, MAPPING)
    cfg = EvaluationConfig(train_end="2025-01-04", test_start="2025-01-05", test_end="2025-01-07")
    job = dict(dataset_id=record["id"], evaluation=asdict(cfg), fields=["close"], memory_mb=1024)
    with pytest.raises(ValueError, match="明确"):
        research_input.prepare(store, job)
    sparse = pd.DataFrame({
        "timestamp": pd.date_range("2025-01-02", periods=3000, freq="min", tz="UTC"),
        "symbol": [f"S{i}" for i in range(3000)], "close": 1.0,
    })
    monkeypatch.setattr(research_input, "research_batches", lambda *args, **kwargs: iter([sparse]))
    with pytest.raises(BudgetExceeded, match="内存"):
        research_input.prepare(store, {**job, "all_symbols": True, "input_start": "2025-01-02"})


def test_daily_financial_requires_availability_confirmation(tmp_path):
    from minermaster.local_data import source_hint
    folder = tmp_path / "daily_data" / "14_financials"
    folder.mkdir(parents=True)
    file = folder / "income.csv"
    file.write_text("ts_code,end_date,ann_date,eps\n000001,20241231,20250102,1.5\n", encoding="utf-8")
    assert source_hint(file)["data_type"] == "financials"
    store = Workspace(tmp_path / "work")
    metadata = {**META, "adapter": "daily_data", "data_type": "financials", "available_at_format": "%Y%m%d"}
    mapping = {"ts_code": "symbol", "end_date": "period_end", "ann_date": "available_at"}
    with pytest.raises(ValueError, match="确认"):
        publish(store, [file], metadata, mapping)
    record = publish(store, [file], {**metadata, "availability_rule": "next_calendar_day"}, mapping,
                     mode="managed", fields=["eps"])
    assert store.read(record["id"]).timestamp.iloc[0] == pd.Timestamp("2025-01-02T16:00:00Z")
    assert source_hint("F:/daily_data/03_barra_style/risk.csv")["data_type"] == "risk_exposure"
def test_folder_import_scans_all_pages_and_nested_files(tmp_path):
    from minermaster.folder_import import publish_folder
    folder = tmp_path / "market"
    nested = folder / "sub"
    nested.mkdir(parents=True)
    for i in range(5):
        parent = nested if i % 2 else folder
        (parent / f"{i}.csv").write_text(
            f"tradeDate,ticker,closePrice_raw_derived\n2025-01-0{i+1},000001,{i+10}\n", encoding="utf-8")
    (folder / "README.txt").write_text("metadata", encoding="utf-8")
    budget = replace(Budget(), page_size=1, discovery_entries=2)
    store = Workspace(tmp_path / "work")
    states = []
    record = publish_folder(store, str(folder), budget=budget, meter=Meter(budget),
                            publication_id="1" * 32, progress=states.append)
    assert len(record["source_files"]) == 5
    assert sorted(store.read(record["id"]).close.tolist()) == [10, 11, 12, 13, 14]
    assert record["folder_import"]["files_total"] == 5
    assert {"discover", "validate", "import"} == {state["phase"] for state in states}
    (nested / "other.csv").write_text("ts_code,ann_date,eps\n000001,20250101,1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="不同结构"):
        publish_folder(store, str(folder), budget=budget, meter=Meter(budget),
                       publication_id="2" * 32, progress=lambda _: None)
    assert len(store.list("dataset")) == 1
def test_csv_input_cache_matches_uncached_and_rechecks_source(tmp_path):
    from minermaster.research_input import prepare
    from dataclasses import asdict
    from minermaster.evaluation import EvaluationConfig

    source = tmp_path / "prices.csv"
    source.write_text("date,ticker,close\n2024-01-01,000001,10\n2024-01-02,000001,11\n2024-01-03,000001,12\n2024-01-04,000001,13\n", encoding="utf-8")
    store = Workspace(tmp_path / "work")
    record = publish(store, [source], {**META, "timezone": "UTC"}, MAPPING)
    cfg = EvaluationConfig(train_end="2024-01-02", test_start="2024-01-03", test_end="2024-01-04")
    job = {"dataset_id": record["id"], "evaluation": asdict(cfg), "input_start": "2024-01-01",
           "symbols": ["000001"], "fields": ["close"]}
    original, a = prepare(store, job)
    cached, b = prepare(store, job)
    assert not original["input_cache_hit"] and cached["input_cache_hit"]
    pd.testing.assert_frame_equal(a, b)
    from minermaster.research_cache import research_batches
    for purpose, expected in [((4, "training"), False), ((4, "test"), False), ((4, "test"), True)]:
        meter = Meter(Budget())
        list(research_batches(store, record, meter, ["timestamp", "symbol", "close"],
                              pd.Timestamp("2024-01-01", tz="UTC"), pd.Timestamp("2024-01-02", tz="UTC"),
                              ["000001"], purpose=purpose))
        assert getattr(meter, "input_cache_hit", False) is expected
    source.write_text("date,ticker,close\n", encoding="utf-8")
    with pytest.raises(ValueError, match="源文件已变化"):
        prepare(store, job)
def test_local_reads_ignore_capacity_caps_and_imports_ignore_deadlines(tmp_path, monkeypatch):
    from minermaster.data_jobs import DataJobs

    store = Workspace(tmp_path)
    jobs = DataJobs.__new__(DataJobs)
    jobs.store, jobs.pool = store, ResourcePool(limit_mb=128)
    monkeypatch.setattr(jobs.pool, "available_limit_mb", lambda: 0)
    legacy = {"memory_mb": 512, "seconds": 1, "scan_bytes": 1024**3, "output_bytes": 5 * 1024**3}
    for operation in ("publish", "publish_folder"):
        job = jobs.submit(operation, {}, legacy)
        assert all(job["budget"][key] is None for key in legacy)
        assert jobs.pool.acquire(job["id"], "data", job["budget"]["memory_mb"])
        assert not jobs.pool.acquire("second-data-job", "data", None)
        jobs.pool.release(job["id"])
        meter = Meter(Budget(**job["budget"]))
        meter.started -= 601
        meter.check(extra=1024**3)
        meter.scan(legacy["scan_bytes"] + 1)
        meter.output(legacy["output_bytes"] + 1)
        assert meter.report()["scan_bytes"] > legacy["scan_bytes"]
        assert meter.report()["written_bytes"] > legacy["output_bytes"]
        with pytest.raises(ValueError, match="等待"):
            jobs.wait(job["id"], seconds=0)
        assert store.get("data_job", job["id"])["status"] == "queued"
        store.put("data_job", {**job, "status": "failed", "budget": {**job["budget"], **legacy}})
        retry = jobs.retry(job["id"])
        assert all(retry["budget"][key] is None for key in legacy)

    preview = jobs.submit("preview", {}, {"memory_mb": 512, "seconds": 1})
    assert preview["budget"]["memory_mb"] is None
    meter = Meter(Budget(**preview["budget"]))
    meter.check(extra=1024**3)
    meter.started -= 2
    with pytest.raises(BudgetExceeded, match="时间"):
        meter.check()
    with pytest.raises(BudgetExceeded, match="内存"):
        jobs.submit("derive", {}, {"memory_mb": 512})
    with pytest.raises(ValueError, match="必须设置内存预算"):
        jobs.submit("input_plan", {}, {"memory_mb": None})
    with pytest.raises(ValueError, match="必须设置读写预算"):
        jobs.submit("input_plan", {}, {"output_bytes": None})
