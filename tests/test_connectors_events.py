import httpx
import pandas as pd
import pytest
from minermaster.connectors import DataSourceError, fetch_bars
from minermaster.events import OrderBook, trades_to_bars
from minermaster.events import derive_bars
from minermaster.events import join_financials
from minermaster.store import Workspace


def test_capabilities_and_rate_limit():
    with pytest.raises(DataSourceError, match="不支持"):
        fetch_bars("yahoo", "BTC", "2024-01-01", "2024-01-02", asset_class="crypto_spot")
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(429))) as client:
        with pytest.raises(DataSourceError) as exc:
            fetch_bars("yahoo", "A", "2024-01-01", "2024-01-02", client=client)
        assert exc.value.category == "rate_limit"


def test_yahoo_parse():
    payload = {"chart": {"result": [{"timestamp": [1704067200], "indicators": {"quote": [{"open": [1], "high": [2], "low": [1], "close": [2], "volume": [3]}]}}]}}
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload))) as client:
        frame = fetch_bars("yahoo", "A", "2024-01-01", "2024-01-02", client=client)
    assert frame.close.tolist() == [2]


def test_book_execution_gap_and_recovery():
    book = OrderBook()
    book.update("snapshot", 10, [[99, 5]], [[100, 2], [101, 3]])
    fill = book.market_order("buy", 4)
    assert fill["average_price"] == 100.5
    assert book.market_order("buy", 10)["remaining"] == 9
    with pytest.raises(ValueError, match="断档"):
        book.update("delta", 12, [], [])
    assert not book.complete
    book.update("snapshot", 20, [[99, 2]], [[101, 2]])
    book.update("delta", 21, [[99, 0], [98, 3]], [])
    assert 99 not in book.bids and book.complete


def test_bar_boundary_and_availability():
    frame = pd.DataFrame({"timestamp": ["2024-01-01T00:00:59Z", "2024-01-01T00:01:00Z"], "symbol": ["A", "A"], "price": [10, 20], "quantity": [1, 2]})
    bars = trades_to_bars(frame)
    assert bars.close.tolist() == [10, 20]
    assert bars.timestamp.iloc[0] == pd.Timestamp("2024-01-01T00:01:00Z")


@pytest.mark.parametrize("frequency", ["1min", "1h", "1d"])
def test_derived_lineage_and_contract(tmp_path, frequency):
    store = Workspace(tmp_path)
    meta = dict(asset_class="crypto_derivative", market="test", data_type="trades", frequency="tick", source="local", timezone="UTC",
                contract={"multiplier": 10, "settlement_currency": "USD", "perpetual": True})
    frame = pd.DataFrame({"timestamp": ["2024-01-01T00:00:00Z"], "symbol": ["A"], "price": [10.], "quantity": [2.]})
    source = store.import_frame(frame, meta, {"timestamp": "timestamp", "symbol": "symbol"})
    derived = derive_bars(store, source["id"], frequency)
    assert derived["parent"]["version"] == source["version"]
    assert store.read(derived["id"]).close.tolist() == [10.]
    assert source["contract"]["multiplier"] == 10


def test_daily_boundary_uses_declared_timezone():
    frame = pd.DataFrame({"timestamp": ["2024-01-01T00:30:00+08:00"], "symbol": ["A"], "price": [10.], "quantity": [1.]})
    assert trades_to_bars(frame, "1d", "Asia/Shanghai").timestamp.iloc[0] == pd.Timestamp("2024-01-01T16:00:00Z")


def test_financial_join_uses_local_availability(tmp_path):
    store = Workspace(tmp_path)
    meta = dict(asset_class="equity", market="CN", source="local", timezone="Asia/Shanghai", frequency="1d")
    financial = pd.DataFrame({"timestamp": ["2024-03-31"], "symbol": ["A"], "period_end": ["2024-03-31"], "available_at": ["2024-04-30"], "earnings": [2.]})
    f = store.import_frame(financial, {**meta, "data_type": "financials"}, {"timestamp": "timestamp", "symbol": "symbol"})
    prices = pd.DataFrame({"timestamp": ["2024-04-29", "2024-05-01"], "symbol": ["A", "A"], "close": [10., 11.]})
    p = store.import_frame(prices, {**meta, "data_type": "bars", "timestamp_semantics": "bar_close"}, {"timestamp": "timestamp", "symbol": "symbol"})
    joined = store.read(join_financials(store, f["id"], p["id"])["id"])
    assert pd.isna(joined.earnings.iloc[0]) and joined.earnings.iloc[1] == 2.
