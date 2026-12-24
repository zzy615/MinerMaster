"""Read-only public market data connectors with explicit capability checks."""
from datetime import datetime
from urllib.parse import quote

import httpx
import pandas as pd


class DataSourceError(RuntimeError):
    def __init__(self, category, message):
        self.category = category
        super().__init__(message)


CAPABILITIES = {
    "yahoo": {"asset_classes": ["equity", "futures"], "data_types": ["bars"],
              "frequencies": ["1d", "1h", "1m"], "authentication": "public", "history": "provider-dependent; intraday history limited"},
    "binance": {"asset_classes": ["crypto_spot"], "data_types": ["bars"],
                "frequencies": ["1d", "1h", "1m"], "authentication": "public", "history": "symbol listing onward, provider access applies"},
}


def fetch_json(client, url, params=None):
    try:
        response = client.get(url, params=params, timeout=20)
    except httpx.RequestError as exc:
        raise DataSourceError("network", "数据源网络连接失败") from exc
    categories = {401: "authentication", 403: "permission", 429: "rate_limit", 418: "rate_limit", 451: "permission"}
    if response.status_code >= 400:
        raise DataSourceError(categories.get(response.status_code, "provider"), f"数据源返回 HTTP {response.status_code}")
    try:
        return response.json()
    except ValueError as exc:
        raise DataSourceError("invalid_response", "数据源未返回有效 JSON") from exc


def fetch_bars(source, symbol, start, end, frequency="1d", asset_class="equity", client=None):
    capability = CAPABILITIES.get(source)
    if capability is None or asset_class not in capability["asset_classes"] or frequency not in capability["frequencies"]:
        raise DataSourceError("unsupported", "数据源不支持所选资产或频率")
    start_ts, end_ts = pd.Timestamp(start), pd.Timestamp(end)
    start_ts = start_ts.tz_localize("UTC") if start_ts.tz is None else start_ts.tz_convert("UTC")
    end_ts = end_ts.tz_localize("UTC") if end_ts.tz is None else end_ts.tz_convert("UTC")
    if start_ts >= end_ts:
        raise ValueError("start 必须早于 end（结束时点不包含）")
    own_client = client is None
    client = client or httpx.Client(headers={"User-Agent": "Mozilla/5.0 MinerMaster/0.1"}, follow_redirects=True)
    try:
        if source == "yahoo":
            interval = {"1h": "60m", "1m": "1m", "1d": "1d"}[frequency]
            payload = fetch_json(client, f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}",
                                 {"period1": int(start_ts.timestamp()), "period2": int(end_ts.timestamp()), "interval": interval})
            if payload.get("chart", {}).get("error"):
                raise DataSourceError("provider", "Yahoo 拒绝区间、频率或标的请求")
            results = payload.get("chart", {}).get("result") or []
            if not results or not results[0].get("timestamp"):
                raise DataSourceError("empty", "所选区间无行情")
            result = results[0]
            frame = pd.DataFrame(result["indicators"]["quote"][0])
            # Yahoo timestamps denote period starts; preserve that source meaning.
            frame["timestamp"] = pd.to_datetime(result["timestamp"], unit="s", utc=True)
        else:
            cursor = int(start_ts.timestamp() * 1000)
            end_ms = int(end_ts.timestamp() * 1000)
            rows = []
            while cursor < end_ms:
                page = fetch_json(client, "https://data-api.binance.vision/api/v3/klines",
                                  {"symbol": symbol.upper(), "interval": frequency, "startTime": cursor, "endTime": end_ms - 1, "limit": 1000})
                if not isinstance(page, list):
                    raise DataSourceError("invalid_response", "Binance K 线格式无效")
                if not page:
                    break
                rows.extend(page)
                next_cursor = int(page[-1][6]) + 1
                if next_cursor <= cursor:
                    raise DataSourceError("invalid_response", "分页时间未前进")
                cursor = next_cursor
            if not rows:
                raise DataSourceError("empty", "所选区间无行情")
            frame = pd.DataFrame({"timestamp": pd.to_datetime([r[0] for r in rows], unit="ms", utc=True),
                                  **{name: [float(r[i]) for r in rows] for i, name in enumerate(["open", "high", "low", "close", "volume"], 1)}})
        frame["symbol"] = symbol
        frame = frame[(frame.timestamp >= start_ts) & (frame.timestamp < end_ts)]
        if frame.empty:
            raise DataSourceError("empty", "所选区间无行情")
        return frame.drop_duplicates(["timestamp", "symbol"]).sort_values("timestamp")
    finally:
        if own_client:
            client.close()


def acquire(store, source, symbol, start, end, frequency, asset_class, market, client=None):
    frame = fetch_bars(source, symbol, start, end, frequency, asset_class, client)
    return store.import_frame(frame, {"asset_class": asset_class, "market": market, "data_type": "bars", "frequency": frequency,
                                      "source": source, "timezone": "UTC", "request": {"symbol": symbol, "start": start, "end": end},
                                      "timestamp_semantics": "bar_open"}, {"timestamp": "timestamp", "symbol": "symbol"})
