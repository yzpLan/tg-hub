"""WAL lifetime, committed transaction recovery and exact atomic projection."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
from app import db,archive_store
assert not db.DB.exists()
db.init()
wal=Path(str(db.DB)+"-wal")
with db.runtime_wal():
    for i in range(5):
        db.write("INSERT OR REPLACE INTO settings VALUES(?,?)",("io_qa_marker",str(i)))
        assert db.rows("SELECT value FROM settings WHERE key='io_qa_marker'")[0]["value"]==str(i)
    with db.conn() as c:
        assert c.execute("PRAGMA synchronous").fetchone()[0]==2
        assert c.execute("PRAGMA journal_mode").fetchone()[0].lower()=="wal"
        assert not c.in_transaction
    assert wal.is_file() and wal.stat().st_size>0
assert db.rows("SELECT value FROM settings WHERE key='io_qa_marker'")[0]["value"]=="4"
# Abrupt process exit (not a clean SQLite close) must replay committed rows.
code="from app import db\nimport os\nwith db.runtime_wal():\n db.write('INSERT OR REPLACE INTO settings VALUES(?,?)',('io_qa_crash','1'))\n os._exit(0)\n"
subprocess.run([sys.executable,"-c",code],check=True)
assert db.rows("SELECT value FROM settings WHERE key='io_qa_crash'")[0]["value"]=="1"
with tempfile.TemporaryDirectory(prefix="projection-smoke-") as tmp:
    path=Path(tmp)/"day.txt"
    old="x"*70000+"\n"
    changed=old+"新消息\n"
    with patch.object(archive_store,"log_text",lambda m,tz,include_date=False:m):
        assert archive_store.write_projection(path,[old],None)=="rewrite"
        inode=path.stat().st_ino
        assert archive_store.write_projection(path,[old],None)=="unchanged"
        assert path.stat().st_ino==inode
        assert archive_store.write_projection(path,[old,"新消息\n"],None) in ("clone","rewrite")
        assert path.read_text()==changed
        with patch("fcntl.ioctl",side_effect=OSError("unsupported filesystem")):
            assert archive_store.write_projection(path,[changed,"suffix\n"],None)=="rewrite"
        assert path.read_text()==changed+"suffix\n"
        assert archive_store.write_projection(path,["edited "+old],None)=="rewrite"
        saved=path.read_bytes()
        with patch.object(archive_store.os,"fsync",side_effect=OSError("synthetic failure")):
            try:archive_store.write_projection(path,["edit again"],None)
            except OSError:pass
            else:raise AssertionError("failed fsync was not reported")
        assert path.read_bytes()==saved
        assert not list(Path(tmp).glob(".archive-*"))
print("PASS: persistent idle WAL, FULL durability, crash replay, unchanged projection/CoW fallback, atomic failed write")
