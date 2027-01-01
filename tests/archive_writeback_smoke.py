"""Ordinary OS writeback, local integrity reconciliation and explicit durability."""
import asyncio,contextlib,hashlib,os
from datetime import datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import patch
from app import db,archive_store as a,engine as m
assert not db.DB.exists()
db.init()
chat="-100700009001";now=datetime.now(timezone.utc);gen=(now-timedelta(hours=1)).isoformat()
db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat,"QA writeback",gen))
def add(mid,body):
    return a.put("live","",chat,"QA writeback",mid,now+timedelta(seconds=mid),"QA",body,"texts",require_enabled=True,generation=gen,ingest_method="event",replayable=True)
def live_path():
    row=db.rows("SELECT * FROM archive_file_stats WHERE scope='live'")[0]
    folder=db.rows("SELECT folder FROM archive_folders WHERE chat=?",(chat,))[0]["folder"]
    return a.file_path(row,folder)
def exact(path):
    rows=db.rows("SELECT * FROM archive_records WHERE scope='live' ORDER BY date,mid")
    expected="".join(a.log_text(row,a.zone(),False) for row in rows).encode()
    assert path.read_bytes()==expected
    sig=db.rows("SELECT * FROM archive_projection_signatures WHERE scope='live'")[0]
    assert sig["content_bytes"]==len(expected) and sig["content_digest"]==hashlib.sha256(expected).hexdigest()
    return expected
def restart():
    a._APPEND_STATES.clear();a._WRITEBACK_PATHS.clear()
    db.init()
real_conn=db.conn
trace=[]
@contextlib.contextmanager
def traced(*args,**kwargs):
    with real_conn(*args,**kwargs) as c:
        mode=c.execute("PRAGMA synchronous").fetchone()[0]
        c.set_trace_callback(lambda sql:trace.append((mode,sql)))
        yield c
real_fsync=os.fsync
with db.runtime_wal():
    assert add(1,"first")
    with patch.object(db,"conn",traced),patch.object(a.os,"fsync",side_effect=AssertionError("ordinary file fsync")):
        assert a.flush(durable=False)==1
    assert any(mode==2 and "UPDATE archive_dirty SET revision" in sql for mode,sql in trace),trace
    assert any(mode==1 and "DELETE FROM archive_dirty" in sql for mode,sql in trace),trace
    path=live_path();inode=path.stat().st_ino;exact(path)
    assert path in a._WRITEBACK_PATHS
    assert add(2,"second")
    with patch.object(a.os,"fsync",side_effect=AssertionError("ordinary append fsync")):
        result=a.flush(durable=False)
    assert result==1 and path.stat().st_ino==inode
    expected=exact(path)
    assert a.pending()==0
    # A user-triggered immediate sync on an otherwise clean queue settles
    # only recent known files; it does not issue a global filesystem sync.
    with patch.object(a.os,"fsync",wraps=real_fsync) as fs:
        done=asyncio.run(m.Engine().flush_archive_now())
        assert done["ok"] and fs.call_count==1
    assert not a._WRITEBACK_PATHS
    # Detect both partial writes and same-size corruption at restart. The
    # surviving local records are reconstructed, not fetched from Telegram.
    path.write_bytes(expected[:-7]);restart()
    assert a.pending()==1 and path.exists()
    assert a.flush(durable=False)==1 and exact(path)==expected
    modified=bytes([expected[0]^1])+expected[1:]
    path.write_bytes(modified);restart()
    assert a.pending()==1 and a.flush(durable=False)==1 and exact(path)==expected
    # Failed or interrupted ordinary projection leaves durable dirty intent.
    assert add(3,"third")
    with patch.object(a,"write_projection",side_effect=OSError("synthetic partial write")):
        failed=a.flush(durable=False)
    assert failed.failed_files==1 and a.pending()==1
    restart()
    assert a.pending()==1 and a.flush(durable=False)==1
    expected=exact(path)
    assert b"third" in expected
    # Startup must NOT undo the user's explicit external removal semantics.
    path.unlink();restart()
    assert a.pending()==0 and not path.exists()
    assert a.refresh_file_presence()==1
    assert a.source_rows()[0]["live_count"]==0
    assert a.flush(durable=False)==0 and not path.exists()
    missing=a.check_files()["missing"][0]
    assert a.reconcile_file("live","",chat,missing["day"],missing["count"],"regenerate")==0
    with patch.object(a.os,"fsync",wraps=real_fsync) as fs:
        assert a.flush()==1 and fs.call_count>=1
    assert exact(path)==expected
    # Explicit clear retains complete sync and cascades the signature table.
    assert a.clear_live(chat)==3
    assert a.flush()==1 and not path.exists()
    assert not db.rows("SELECT * FROM archive_projection_signatures")
    # A history projection that happens to be picked up by the automatic
    # worker must still fsync and commit derived stats FULL.
    jid=a.create_task(chat,"QA history","",now.date().isoformat(),now.date().isoformat(),100)["id"]
    assert a.put("history",jid,chat,"QA history",99,now,"QA","history","texts")
    trace.clear()
    with patch.object(db,"conn",traced),patch.object(a.os,"fsync",wraps=real_fsync) as fs:
        assert a.flush(durable=False)==1 and fs.call_count>=1
    assert any(mode==2 and "DELETE FROM archive_dirty" in sql for mode,sql in trace),trace
    assert not db.rows("SELECT * FROM archive_projection_signatures WHERE scope='history'")
    # Legacy file_stats layout is unchanged; the additive child table means
    # a 1.0.8 positional insert remains valid (no downgrade data wipe).
    with db.conn() as c:
        assert len(c.execute("PRAGMA table_info(archive_file_stats)").fetchall())==9
print("PASS ordinary writeback without per-file fsync, durable intent, NORMAL derived stats, explicit settle, partial/same-size recovery, external deletion, history FULL and additive schema")
