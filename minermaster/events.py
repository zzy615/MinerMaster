"""Ordered book replay and observable event-to-bar transformations."""
import pandas as pd


class OrderBook:
    def __init__(self):
        self.bids = {}
        self.asks = {}
        self.sequence = None
        self.complete = False

    def update(self, kind, sequence, bids, asks, first_sequence=None):
        if kind == "snapshot":
            self.bids, self.asks = {}, {}
            self.complete = True
        elif kind == "delta":
            if not self.complete or self.sequence is None:
                raise ValueError("增量前缺少有效快照")
            first_sequence = sequence if first_sequence is None else first_sequence
            if sequence <= self.sequence:
                return
            if not first_sequence <= self.sequence + 1 <= sequence:
                self.complete = False
                raise ValueError("订单簿更新序号断档，需要新快照")
        else:
            raise ValueError("订单簿类型必须为 snapshot 或 delta")
        for side, levels in ((self.bids, bids), (self.asks, asks)):
            for price, quantity in levels:
                price, quantity = float(price), float(quantity)
                if price <= 0 or quantity < 0:
                    self.complete = False
                    raise ValueError("非法订单簿价格或数量")
                if quantity == 0:
                    side.pop(price, None)
                else:
                    side[price] = quantity
        self.sequence = int(sequence)
        if self.bids and self.asks and max(self.bids) >= min(self.asks):
            self.complete = False
            raise ValueError("交叉订单簿")

    def market_order(self, side, quantity):
        if not self.complete or quantity <= 0 or side not in ("buy", "sell"):
            raise ValueError("订单或订单簿状态无效")
        levels = self.asks if side == "buy" else self.bids
        remaining, notional = float(quantity), 0.
        for price in sorted(levels, reverse=side == "sell"):
            take = min(remaining, levels[price])
            notional += take * price
            remaining -= take
            levels[price] -= take
            if levels[price] == 0:
                levels.pop(price)
            if remaining <= 0:
                break
        filled = quantity - remaining
        return {"filled": filled, "remaining": remaining, "average_price": notional / filled if filled else None,
                "notional": notional, "status": "filled" if remaining == 0 else "partial" if filled else "unfilled"}


def trades_to_bars(frame, frequency="1min", timezone="UTC"):
    required = {"timestamp", "symbol", "price", "quantity"}
    if not required.issubset(frame):
        raise ValueError(f"逐笔字段缺失: {required - set(frame)}")
    data = frame.copy()
    data["timestamp"] = pd.to_datetime(data.timestamp, utc=True).dt.tz_convert(timezone)
    if (data.price <= 0).any() or (data.quantity < 0).any():
        raise ValueError("非法逐笔价格或数量")
    result = []
    for symbol, part in data.groupby("symbol"):
        part = part.sort_values("timestamp").set_index("timestamp")
        bars = part.price.resample(frequency, closed="left", label="right").ohlc()
        bars["volume"] = part.quantity.resample(frequency, closed="left", label="right").sum()
        bars["symbol"] = symbol
        result.append(bars.dropna(subset=["close"]).reset_index())
    combined = pd.concat(result, ignore_index=True)
    combined["timestamp"] = combined.timestamp.dt.tz_convert("UTC")
    return combined


def derive_bars(store, ident, frequency="1min", meter=None, **scope):
    source = store.get("dataset", ident)
    if meter:
        from .event_batches import event_bars
        frame = event_bars(store, source, meter, frequency, scope)
    else:
        raw = store.read(ident, columns=["timestamp", "symbol", "price", "quantity"], **scope)
        if raw.empty:
            raise ValueError("范围内没有可转换的逐笔数据")
        frame = trades_to_bars(raw, frequency, source["timezone"])
    meta = {k: source[k] for k in ("asset_class", "market", "timezone")}
    meta.update(data_type="bars", frequency=frequency, source="derived", timestamp_semantics="bar_close")
    if source.get("contract"):
        meta["contract"] = source["contract"]
    return store.import_frame(frame, meta, {"timestamp": "timestamp", "symbol": "symbol"},
                              parent={"dataset_id": ident, "version": source["version"], "transform": "trades_to_bars", "frequency": frequency}, meter=meter)


def derive_book_features(store, ident, frequency="1min", meter=None, **scope):
    import json
    source = store.get("dataset", ident)
    adapter = source.get("adapter")
    if meter:
        from .event_batches import event_bars
        mode = True if adapter in {"l1", "tardis_snapshot"} else "incremental"
        bars = event_bars(store, source, meter, frequency, scope, snapshot=mode)
        return _publish_book(store, source, bars, frequency, meter)
    if adapter in {"l1", "tardis_snapshot"}:
        bid, ask = ("bid_px_1", "ask_px_1") if adapter == "l1" else ("bids[0].price", "asks[0].price")
        bid_size, ask_size = ("bid_sz_1", "ask_sz_1") if adapter == "l1" else ("bids[0].amount", "asks[0].amount")
        data = store.read(ident, columns=["symbol", "timestamp", bid, ask, bid_size, ask_size], meter=meter, **scope)
        if meter:
            meter.check(int(data.memory_usage(deep=True).sum()) * 6)
        data = data[(data[bid] > 0) & (data[ask] >= data[bid])].copy()
        data["close"] = (data[bid] + data[ask]) / 2
        data["spread"] = data[ask] - data[bid]
        total = data[bid_size] + data[ask_size]
        data["imbalance"] = ((data[bid_size] - data[ask_size]) / total.where(total != 0)).fillna(0)
    else:
        data = store.read(ident, meter=meter, **scope)
        if meter:
            meter.check(int(data.memory_usage(deep=True).sum()) * 6)
    result = []
    for symbol, group in data.groupby("symbol"):
        if adapter in {"l1", "tardis_snapshot"}:
            local = group.sort_values("timestamp", kind="stable").set_index("timestamp").tz_convert(source["timezone"])
            bars = local[["close", "spread", "imbalance"]].resample(frequency, closed="left", label="right").last()
            bars = bars.dropna(subset=["close"]).tz_convert("UTC")
            bars["symbol"] = symbol
            result.append(bars.reset_index())
            continue
        book = OrderBook()
        observations = []
        for row in group.sort_values("timestamp").to_dict("records"):
            parse = lambda x: json.loads(x) if isinstance(x, str) else x
            first = row.get("first_sequence")
            book.update(row["kind"], row["sequence"], parse(row["bids"]), parse(row["asks"]), first if first is not None and pd.notna(first) else None)
            if book.bids and book.asks:
                bid, ask = max(book.bids), min(book.asks)
                bid_quantity, ask_quantity = sum(book.bids.values()), sum(book.asks.values())
                observations.append({"timestamp": row["timestamp"], "close": (bid+ask)/2, "spread": ask-bid,
                                     "imbalance": (bid_quantity-ask_quantity)/(bid_quantity+ask_quantity) if bid_quantity+ask_quantity else 0})
        if observations:
            local = pd.DataFrame(observations).set_index("timestamp").tz_convert(source["timezone"])
            bars = local.resample(frequency, closed="left", label="right").last().dropna(subset=["close"]).tz_convert("UTC")
            bars["symbol"] = symbol
            result.append(bars.reset_index())
    if not result:
        raise ValueError("没有完整可用的订单簿特征")
    return _publish_book(store, source, pd.concat(result, ignore_index=True), frequency, meter)


def _publish_book(store, source, frame, frequency, meter):
    metadata = {k: source[k] for k in ("asset_class", "market", "timezone")}
    metadata.update(data_type="bars", frequency=frequency, source="derived-book", timestamp_semantics="bar_close", price_semantics="midquote")
    if source.get("contract"):
        metadata["contract"] = source["contract"]
    return store.import_frame(frame, metadata, {"timestamp": "timestamp", "symbol": "symbol"},
                              parent={"dataset_id": source["id"], "version": source["version"], "transform": "book_features", "frequency": frequency}, meter=meter)


def join_financials(store, financial_id, price_id, meter=None, start=None, end=None, symbols=None):
    financial, price = store.get("dataset", financial_id), store.get("dataset", price_id)
    if financial["data_type"] != "financials" or price["data_type"] != "bars":
        raise ValueError("需要财务数据与行情数据各一份")
    if financial.get("financial_profile"):
        raise ValueError("Tushare 财务数据请在日线研究中选择为辅助源，由首发证据对齐")
    if meter:
        from .event_batches import financial_asof
        merged = financial_asof(store, financial, price, meter, start, end, symbols)
    else:
        left = store.read(price_id, start=start, end=end, symbols=symbols)
        right = store.read(financial_id, end=end, symbols=symbols)
        if price.get("timestamp_semantics") == "bar_open":
            left["timestamp"] += pd.Timedelta(price["frequency"])
        right = right.drop(columns=[c for c in ("period_end", "available_at") if c in right])
        merged = pd.merge_asof(left.sort_values("timestamp"), right.sort_values("timestamp"), on="timestamp", by="symbol", direction="backward", suffixes=("", "_financial"))
    metadata = {k: price[k] for k in ("asset_class", "market", "timezone", "frequency")}
    metadata.update(data_type="bars", source="derived-financial-join", timestamp_semantics="bar_close")
    return store.import_frame(merged, metadata, {"timestamp": "timestamp", "symbol": "symbol"},
                              parent={"transform": "financial_asof_join", "sources": [{"id": x["id"], "version": x["version"]} for x in (financial, price)]}, meter=meter)
