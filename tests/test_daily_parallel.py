import pandas as pd
from minermaster.ingestion import ordered_shards
from minermaster.resources import Budget, Meter


def test_ordered_daily_feather(tmp_path):
    paths = []
    for i in range(9):
        path = tmp_path / f"{i}.feather"
        pd.DataFrame({"close":[i]*100, "unused":[i+1]*100}).to_feather(path)
        paths.append(path)

    def read(workers):
        meter = Meter(Budget(memory_mb=2048))
        frames = list(ordered_shards(iter(paths), meter, ["close"], workers))
        assert [x.close.iloc[0] for x in frames] == list(range(9))
        assert all(list(x) == ["close"] for x in frames)
        return meter.source_bytes, meter.scanned

    assert read(1) == read(4)
