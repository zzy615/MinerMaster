from pathlib import Path
import json
import pytest
from fastapi import HTTPException

from minermaster.similarity_view import operator_block
from scripts.test_workspace import isolated, reclaim


def test_calls():
    rows = [dict(id=k, name=k, version="1", params=p)
            for k, p in zip("abcd", [["x"], ["y"], None, ["*args"]])]
    rows.append(dict(id="e", name="e", version="1", signatures=[["x"], ["x", "window"]]))
    get = lambda key: operator_block(rows, key, 0, 0, 16)
    key = get("")["snapshot"]
    m = get(key)["matrix"]
    assert m[0][:4] == [1, .5, None, 0]
    assert m[4][4] == 1
    assert m == list(map(list, zip(*m)))
    rows[0]["version"] = "2"
    with pytest.raises(HTTPException):
        get(key)


@pytest.mark.parametrize("exc", [ValueError, KeyboardInterrupt])
def test_temporary_cleanup(exc):
    with isolated() as (first, _):
        first.mkdir()
        with pytest.raises(exc):
            with isolated() as (second, _):
                second.mkdir()
                raise exc()
        assert first.exists() and not second.parent.exists()
    assert not first.parent.exists()


def test_stale_and_links(monkeypatch, tmp_path):
    import scripts.test_workspace as ws
    monkeypatch.setattr(ws.tempfile, "gettempdir", lambda: str(tmp_path))
    path = tmp_path / "minermaster-test-old"
    path.mkdir()
    reclaim(path)
    assert path.exists()
    (path / "owner.json").write_text(json.dumps(dict(name=path.name, processes=[99999999])))
    with monkeypatch.context() as m:
        m.setattr(ws, "linked", lambda p: p == path)
        reclaim(path)
        assert path.exists()
    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", lambda p: (_ for _ in ()).throw(PermissionError()))
        reclaim(path)
        assert path.exists()
    reclaim(path)
    assert not path.exists()
