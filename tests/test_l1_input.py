from types import SimpleNamespace
import pandas as pd
import pytest
from minermaster.l1_input import reduce_day, validate


def test_snapshot_clock_and_aggregation():
    frame = pd.DataFrame(dict(symbol=["A"]*3, timestamp=pd.to_datetime(
        ["2025-01-02 01:31", "2025-01-02 05:01", "2025-01-02 06:57"], utc=True),
        last_px=[1,2,3], cum_volume=[5,9,12], delta_volume=[5,4,3], bid_sz_1=[1,4,7]))
    minute = reduce_day(frame, {"mode":"minute"}, "last_px", frame.columns)
    assert minute.timestamp.equals(frame.timestamp)
    spec = {"mode":"daily","rules":{"bid_sz_1":"mean"}}
    day = reduce_day(frame, spec, "last_px", frame.columns).iloc[0]
    assert day.timestamp == pd.Timestamp("2025-01-02T07:00Z")
    assert (day.last_px, day.cum_volume, day.delta_volume, day.bid_sz_1) == (3,12,12,4)
    for bad in (frame.iloc[:2], pd.concat([frame,frame]), frame.assign(cum_volume=[1,4,2])):
        with pytest.raises(ValueError):
            reduce_day(bad, spec, "last_px", frame.columns)


def test_l1_contract():
    record=dict(data_type="orderbook",adapter="l1",book_kind="snapshot",frequency="1min",
                version="v",timezone="Asia/Shanghai",fields=[dict(mapped_to=k,dtype="float64")
                for k in ["last_px","cum_volume"]])
    job=dict(dataset_version="v",engine="minermaster",fields=["cum_volume"],l1=dict(mode="minute"))
    config=SimpleNamespace(reference_price="last_px",execution_price="last_px")
    assert validate(record, job, config)
    for change in [dict(dataset_version="old"),dict(fields=["absent"]),
                   dict(l1=dict(mode="daily",rules={"cum_volume":"sum"}))]:
        with pytest.raises(ValueError):
            validate(record, {**job,**change}, config)


def test_daily_identity_and_masks(tmp_path):
    from minermaster.stock_universe import StockUniverse
    from minermaster.resources import Budget, Meter
    st = tmp_path / "10_vendor_st_daily_by_year"
    status = tmp_path / "08_vendor_daily_trading_status/2025"
    st.mkdir()
    status.mkdir(parents=True)
    (st/"2025.csv").write_text("tradeDate,secID,STflg\n2025-02-05,000043.XSHE,*ST\n")
    for day, ticker in [("05","300114"),("06","302132")]:
        (status/f"2025-02-{day}.csv").write_text(
            "secID,ticker,isOpen\n000043.XSHE,001914,1\n302132.XSHE,"+ticker+",1\n000001.XSHE,000001,0\n")
    u=StockUniverse({"root":str(tmp_path),"l1":True},Meter(Budget(memory_mb=2048)))
    for day in ["05","06"]:
        data=pd.DataFrame({"symbol":["001914.XSHE","300114.SZ","900901.XSHG","200001.XSHE",
            "920001.XBSE","000001.SZ","000002.SZ","302132.XSHE"],
            "timestamp":pd.Timestamp(f"2025-02-{day}T02:00Z")})
        out=u.apply(data,data.timestamp.notna()).set_index("symbol")
        assert len(out)==5
        assert out.loc["001914.XSHE","_research_eligible"] == (day=="06")
        assert out.loc["300114.SZ","_research_eligible"] == (day=="05")
        assert not out.loc["000001.SZ","_research_open"]
        assert not out.loc["000002.SZ","_research_open"]
    assert u.counts["suspended"]==2 and u.counts["st"]==1
    assert u.counts["missing_status"]==3


def test_handoff_once_and_revalidation(tmp_path, monkeypatch):
    from minermaster import l1_input, l1_handoff
    from minermaster.resources import Budget, Meter
    from minermaster.store import Workspace
    store = Workspace(tmp_path)
    record = dict(id="x",version="1",mapping={},scope={},source_files=[])
    frame = pd.DataFrame({"symbol":["A","B"],"last_px":[3.,2.]})
    calls=[]
    def read(*args, **kw):
        calls.append(1)
        yield frame
    monkeypatch.setattr(l1_input,"batches",read)

    def run(consume, context=1):
        meter=Meter(Budget(memory_mb=2048))
        frames=list(l1_handoff.handoff(store,record,meter,list(frame),None,None,["A","B"],
            spec={"mode":"daily"},price="last_px",consume=consume,context=context))
        pd.testing.assert_frame_equal(frames[0],frame)
        return getattr(meter,"input_cache_hit",False)
    assert not run(False)
    assert not run(True,2)
    assert run(True)
    assert not list(store.path("cache").glob("l1-*"))
    assert not run(True)
    assert len(calls)==3
    run(False)
    next(store.path("cache").glob("l1-*.arrow")).write_bytes(b"damaged")
    assert not run(True)
    assert not list(store.path("cache").glob("l1-*"))


def test_arrow_early_filter_matches_old(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from datetime import date, time
    from minermaster.resources import Budget, Meter
    from minermaster.local_data import source_record
    from minermaster.ingestion import source_batches
    path=tmp_path/"book.parquet"
    pq.write_table(pa.table(dict(instrument_id=pa.array(["A","B","C","B"],type=pa.large_string()),
        trading_date=[date(2025,1,d) for d in (2,2,2,3)],
        trade_time=[time(9,31)]*4,last_px=[1.,2.,3.,4.])),path)
    def read(early):
        meter=Meter(Budget(memory_mb=2048))
        src=source_record(path,meter,False)
        return pd.concat(source_batches(src,dict(adapter="l1",data_type="orderbook",
            book_kind="snapshot",timezone="Asia/Shanghai"),{"instrument_id":"symbol"},meter,
            ["last_px"],"2025-01-02","2025-01-02T08:00Z",["B"],early_filter=early),ignore_index=True)
    assert read(True).last_px.tolist()==[2.]
    pd.testing.assert_frame_equal(read(True),read(False))
