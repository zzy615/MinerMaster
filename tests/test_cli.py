import subprocess
import sys


def test_documented_backup_restore(tmp_path):
    workspace = tmp_path / "work"
    backup = tmp_path / "backup"
    restore = tmp_path / "restore"
    commands = [
        ["init", "--workspace", str(workspace)],
        ["backup", "--workspace", str(workspace), "--destination", str(backup)],
        ["restore", "--source", str(backup), "--workspace", str(restore)],
    ]
    for args in commands:
        subprocess.run([sys.executable, "-m", "minermaster.cli", *args], check=True, capture_output=True)
    assert (restore / "catalog.sqlite").exists()
