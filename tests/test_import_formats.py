import pandas as pd
import pytest
from minermaster.store import Workspace


META = dict(asset_class="equity", market="US", data_type="bars", frequency="1d", source="local", timezone="UTC")
MAP = {"day": "timestamp", "ticker": "symbol"}


@pytest.mark.parametrize("extension", ["csv", "parquet", "feather"])
def test_formats_and_column_filter(tmp_path, extension):
    frame = pd.DataFrame({"day": ["2024-01-01", "2025-01-02"], "ticker": ["A", "A"], "custom": [1., 2.]})
    file = tmp_path / f"data.{extension}"
    getattr(frame, f"to_{extension}")(file, **({"index": False} if extension != "feather" else {}))
    store = Workspace(tmp_path / "work")
    data = store.import_file(file, META, MAP)
    assert [shard["path"] for shard in data["shards"]] == [
        "date=2024-01-01/part-000000.parquet", "date=2025-01-02/part-000000.parquet",
    ]
    assert store.read(data["id"], start="2025-01-01").custom.tolist() == [2.]


def test_write_failure_never_publishes(tmp_path, monkeypatch):
    store = Workspace(tmp_path / "work")
    frame = pd.DataFrame({"day": ["2024-01-01"], "ticker": ["A"]})
    def fail(*args, **kwargs):
        raise OSError("simulated disk full")
    monkeypatch.setattr(pd.DataFrame, "to_parquet", fail)
    with pytest.raises(OSError):
        store.import_frame(frame, META, MAP)
    assert store.list("dataset") == []
    assert store.list("diagnostic")


def test_financial_availability(tmp_path):
    store = Workspace(tmp_path / "work")
    frame = pd.DataFrame({"timestamp": ["2024-03-31"], "symbol": ["A"], "period_end": ["2024-03-31"], "available_at": ["2024-04-30"]})
    data = store.import_frame(frame, {**META, "data_type": "financials"}, {"timestamp": "timestamp", "symbol": "symbol"})
    assert store.read(data["id"], end="2024-04-01").empty


def test_csv_preserves_symbol_zeros_and_numeric_time_requires_unit(tmp_path):
    store = Workspace(tmp_path/"work")
    file = tmp_path/"codes.csv"
    file.write_text("day,ticker,close\n2024-01-01,001234,10\n", encoding="utf-8")
    record = store.import_file(file, META, MAP)
    assert store.read(record["id"]).symbol.iloc[0] == "001234"
    numeric = pd.DataFrame({"timestamp": [1704067200], "symbol": ["A"]})
    mapping = {"timestamp": "timestamp", "symbol": "symbol"}
    with pytest.raises(ValueError, match="time_unit"):
        store.import_frame(numeric, META, mapping)
    record = store.import_frame(numeric, {**META, "time_unit": "s"}, mapping)
    assert store.read(record["id"]).timestamp.iloc[0] == pd.Timestamp("2024-01-01", tz="UTC")
