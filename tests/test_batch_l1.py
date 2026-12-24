import datetime as dt
import pandas as pd
import pyarrow as pa
import pytest

from scripts.batch_l1 import FIELDS, reduce_file, workers
from minermaster.l1_input import reduce_day


def test_hybrid():
    assert workers(12, 16, 4*1024**3) == 3
    assert workers(12, 16, 1024**3) == 1
    day = pd.Timestamp("2025-01-02", tz="Asia/Shanghai")
    times = [dt.time(15), dt.time(9,31), dt.time(15), dt.time(9,31)]
    data = dict(instrument_id=["B","B","A","A"], trading_date=[day.date()]*4,
                trade_time=pa.array(times, type=pa.time64("ns")))
    data.update({k:[2.,1.,None,4.] for k in FIELDS})
    table = pa.table(data)
    actual = reduce_file(table, day, lambda: None)
    frame = table.to_pandas().rename(columns={"instrument_id":"symbol"})
    frame["timestamp"] = pd.to_datetime(["2025-01-02 07:00","2025-01-02 01:31"]*2, utc=True)
    spec = {"mode":"daily", "rules":{k:"mean" for k in FIELDS if k not in ("delta_volume","last_px")}}
    expected = reduce_day(frame, spec, "last_px", list(actual))
    pd.testing.assert_frame_equal(actual, expected)
    with pytest.raises(ValueError, match="重复"):
        reduce_file(pa.concat_tables([table,table]), day, lambda: None)


def test_workbench_handoff_and_boundary(tmp_path):
    import pyarrow.parquet as pq
    from minermaster.l1_handoff import handoff
    from minermaster.l1_input import batches
    from minermaster.local_data import source_record
    from minermaster.resources import Budget, Meter
    from minermaster.store import Workspace

    store = Workspace(tmp_path)
    def fresh():
        return Meter(Budget(memory_mb=2048))
    sources = []
    for day in (2, 3):
        path = tmp_path / f"asof_202501{day:02}.parquet"
        pq.write_table(pa.table(dict(instrument_id=["A","A"], trading_date=[dt.date(2025,1,day)]*2,
            trade_time=pa.array([dt.time(15), dt.time(9,31)], type=pa.time64("ns")),
            last_px=[10.,8.], bid_sz_1=[3,5], ask_sz_1=[7,9], delta_volume=[2,4])),path)
        sources.append(source_record(path, fresh(), False))
    record = dict(id="x", version="1", storage_mode="external", scope={}, source_files=sources,
                  mapping={"instrument_id":"symbol"})
    cols = ["timestamp","symbol","last_px","bid_sz_1","ask_sz_1","delta_volume"]
    args = (cols,None,pd.Timestamp("2025-01-02T07:00Z"),None)
    opts = dict(spec=dict(mode="daily",parallelism="fast", rules={"bid_sz_1":"max","ask_sz_1":"min"}),price="last_px")
    m = fresh()
    first = list(handoff(store,record,m,*args,**opts,consume=False,context=[]))
    assert m.daily_workers == 1 and len(first)==1
    assert first[0].iloc[0,2:].tolist()==[10,5,7,6]
    m = fresh()
    second = list(handoff(store,record,m,*args,**opts,consume=True,context=[]))
    assert m.input_cache_hit
    pd.testing.assert_frame_equal(first[0],second[0])
    result = list(batches(store,record,fresh(),cols,None,pd.Timestamp("2025-01-03T07:00Z"),None,**opts))
    assert [x.timestamp.iloc[0].day for x in result]==[2,3]


def test_full_fields_valid_quotes_and_cumulative():
    day = pd.Timestamp("2025-01-02", tz="Asia/Shanghai")
    fields = ["last_px","bid_sz_5","stale","cum_volume","delta_trade_count","mid_px","time_offset"]
    data = dict(instrument_id=["A"]*2, trading_date=[day.date()]*2,
                trade_time=pa.array([dt.time(15),dt.time(9,31)],type=pa.time64("ns")),
                bid_px_1=[12.,10.],ask_px_1=[11.,11.],mid_px=[11.5,10.5],
                last_px=[10.,9.], bid_sz_5=[12,4], stale=[True,False],
                cum_volume=[10,2],delta_trade_count=[2,1],time_offset=[25000,5460])
    rules = {"bid_sz_5":"mean","stale":"mean","mid_px":"mean"}
    result = reduce_file(pa.table(data), day, lambda: None, fields, rules)
    assert result[fields].iloc[0].tolist() == [10.,8.,.5,10.,3.,10.5,25000]
    data["cum_volume"] = [1,2]
    with pytest.raises(ValueError, match="累计值回退"):
        reduce_file(pa.table(data), day, lambda: None, fields, rules)
