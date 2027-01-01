"""Database-only migration, no archive filesystem access, durable batch semantics."""
import asyncio,contextlib,json,time
from datetime import datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import patch
from app import db,archive_store as a,engine as m
assert not db.DB.exists()
legacy=a.ROOT/"legacy"/"old.txt";legacy.parent.mkdir(parents=True);legacy.write_text("old export")
before=legacy.read_bytes()
db.init()
chat="-1007000012345";now=datetime.now(timezone.utc);gen=(now-timedelta(hours=1)).isoformat()
db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat,"QA",gen))
# Simulate old migration metadata including an already hidden message and
# pending prior projection. Neither old DB record nor hiding semantics change.
assert a.put("live","",chat,"QA",1,now,"QA","old visible","texts")
assert a.put("live","",chat,"QA",2,now,"QA","old hidden","texts")
with db.conn() as c:
    c.execute("INSERT INTO archive_hidden VALUES('live','',?,2)",(chat,))
    c.execute("INSERT INTO archive_dirty(scope,batch,chat,day) VALUES('live','',?,?)",(chat,a.day_for(now)))
    c.execute("DELETE FROM settings WHERE key='archive_db_only_v1'")
def forbid(fn):
    def wrap(path,*args,**kw):
        if str(path)==str(a.ROOT) or str(path).startswith(str(a.ROOT)+"/"):raise AssertionError("legacy archive touched: "+fn.__name__)
        return fn(path,*args,**kw)
    return wrap
async def main():
    with contextlib.ExitStack() as stack:
        for method in ("stat","open","iterdir","mkdir","unlink","rename","rmdir","glob","rglob"):
            stack.enter_context(patch.object(Path,method,forbid(getattr(Path,method))))
        db.init()
        assert db.rows("SELECT count(*) n FROM archive_records")[0]["n"]==2
        assert a.source_rows()[0]["live_count"]==1
        assert not db.rows("SELECT * FROM archive_dirty")
        assert not hasattr(a,"write_projection") and not hasattr(a,"refresh_file_presence")
        with db.runtime_wal():
            assert a.put("live","",chat,"QA",3,now,"QA","new buffered","texts",require_enabled=True,generation=gen,ingest_method="event",replayable=True)
            assert a.pending()==1 and a.source_rows()[0]["live_count"]==2
            assert db.rows("SELECT count(*) n FROM archive_records",visible=False)[0]["n"]==2
            e=m.Engine();result=await e.flush_archive_now()
            assert result=={"messages_written":1,"messages_pending":0,"ok":True}
            assert db.rows("SELECT count(*) n FROM archive_records",visible=False)[0]["n"]==3
            assert a.clear_live(chat)==3
            assert a.pending()==0
            e.user_status="未连接";await e.stop()
        db.init()
        assert not db.rows("SELECT * FROM archive_records")
    assert legacy.read_bytes()==before
asyncio.run(main())
print("PASS DB-only migration, no legacy filesystem access, hidden records preserved, durable explicit flush and clear")
