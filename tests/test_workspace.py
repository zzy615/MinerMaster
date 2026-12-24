import logging
import sqlite3

import pandas as pd
import pytest

from minermaster.config import SecretFilter, Settings
from minermaster.store import Workspace


def test_version_and_backup(tmp_path):
    root = tmp_path / "work"
    store = Workspace(root)
    store.put("task", {"id": "1", "status": "done"})
    assert Workspace(root).get("task", "1")["status"] == "done"
    backup = store.backup(tmp_path / "backup")
    assert Workspace(backup).get("task", "1")["status"] == "done"
    with sqlite3.connect(root / "catalog.sqlite") as db:
        db.execute("PRAGMA user_version=99")
    with pytest.raises(ValueError, match="不兼容"):
        Workspace(root)


def test_redaction(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-secret-key-123")
    record = logging.LogRecord("test", logging.INFO, "", 0, "%s", ("test-secret-key-123",), None)
    SecretFilter().filter(record)
    assert "test-secret" not in record.getMessage()
    assert Settings.load().host == "127.0.0.1"


def test_import_versions_fields_and_cache(tmp_path):
    store = Workspace(tmp_path / "work")
    frame = pd.DataFrame({"day": ["2024-01-01", "2024-01-02"], "ticker": ["A", "A"], "custom": [1, 2]})
    meta = dict(asset_class="equity", market="US", data_type="bars", frequency="1d", source="local", timezone="UTC")
    mapping = {"day": "timestamp", "ticker": "symbol"}
    a = store.import_frame(frame, meta, mapping)
    b = store.import_frame(frame, {**meta, "source": "other"}, mapping)
    assert a["id"] != b["id"]
    assert a["fields"][2]["name"] == "custom"
    assert store.read(a["id"], columns=["custom"]).custom.tolist() == [1, 2]
    (store.root / "cache" / "scratch").write_text("cache")
    store.clear_cache()
    assert len(store.read(a["id"])) == 2
    with pytest.raises(ValueError):
        store.import_frame(frame, meta, {})
    assert len(store.list("dataset")) == 2
