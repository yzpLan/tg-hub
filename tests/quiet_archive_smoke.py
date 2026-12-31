"""No per-message INFO noise, single shared write interval, real projection summaries."""
import asyncio,time
from datetime import datetime,timedelta,timezone
from unittest.mock import patch
from app import db,archive_store as a,engine as m
assert not db.DB.exists()
db.init()
chat="-100700000007";stamp=datetime.now(timezone.utc);gen=(stamp-timedelta(hours=1)).isoformat()
db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat,"QA quiet",gen))
def add(mid,text,method="event"):
    return a.put("live","",chat,"QA quiet",mid,stamp+timedelta(seconds=mid),"QA",text,"texts",require_enabled=True,generation=gen,ingest_method=method,replayable=method=="event")
def durable(table):
    with db.conn() as c:return c.execute("SELECT count(*) FROM "+table).fetchone()[0]
def logs():
    return db.rows("SELECT * FROM events WHERE kind='archive' ORDER BY id")
async def run():
    e=m.Engine()
    db.save_settings({"archive_projection_minutes":60})
    e.archive_projection_last=100
    assert not e.archive_projection_due(3699) and e.archive_projection_due(3700)
    with db.runtime_wal():
        assert add(1,"private synthetic alpha")
        assert add(2,"private synthetic beta")
        # Normal repeated events do not generate INFO or change message count.
        assert not add(2,"private synthetic beta")
        assert durable("archive_records")==0
        # All new records remain buffered beyond the old 60-second timer.
        assert add(3,"private synthetic gamma")
        before=durable("archive_records")
        with patch.object(db.time,"monotonic",return_value=time.monotonic()+3500):
            assert db.flush_due()==0
        assert durable("archive_records")==before and a.has_live(chat,3)
        source=a.source_rows()[0]
        assert source["live_count"]==3 and source["last_ingested_at"] and source["last_ingest_method"]=="event"
        assert not logs()
        db.save_settings({"archive_projection_minutes":1})
        assert not e.archive_projection_due(159) and e.archive_projection_due(160)
        result=a.flush(100)
        assert result==1 and result.changed_files==1 and result.message_count==3 and result.failed_files==0
        assert durable("archive_records")==3 and not db.pending_records
        e._log_archive_projection(result)
        assert len(logs())==1 and "涉及 3 条消息" in logs()[0]["detail"]
        assert "private synthetic" not in logs()[0]["detail"]
        assert durable("events")==0 # ordinary summary still visible before commit
        # No dirty files means no new successful log.
        result=a.flush(100);e._log_archive_projection(result)
        assert len(logs())==1 and durable("events")==1
        # Real Telegram edit/deletion remains immediate; no per-message success log.
        assert not add(1,"edited",method="edit")
        assert a.delete_live_message(chat,2)==1
        assert durable("archive_records")==2 and len(logs())==1
        assert add(4,"manual pending")
        result=await e.flush_archive_now()
        assert result["ok"] and result["files_changed"]==1 and result["messages"]==3
        assert durable("archive_records")==3 and not db.pending_records
        assert len(logs())==2 and "立即归档完成" in logs()[-1]["detail"]
        result=await e.flush_archive_now()
        assert result["ok"] and result["files_changed"]==0 and len(logs())==2
        # Projection failures remain reported, never suppressed as normal noise.
        assert add(5,"retry pending")
        with patch.object(a,"write_projection",side_effect=OSError("filesystem failure")):
            failed=a.flush(100)
            assert failed==0 and failed.failed_files==1
            e._log_archive_projection(failed)
        assert logs()[-1]["level"]=="warning" and "待重试" in logs()[-1]["detail"]
        e._log_archive_projection(a.flush(100))
        assert logs()[-1]["level"]=="info" and len(logs())==4
        # Pressure is the only autonomous early database flush.
        db.flush_pending()
        with patch.object(db,"BATCH_MAX",4):
            assert add(6,"pressure 1") and add(7,"pressure 2") and add(8,"pressure 3")
            before=durable("archive_records")
            assert add(9,"pressure 4")
            assert durable("archive_records")>before and a.source_rows()[0]["live_count"]==8
        assert add(10,"stop")
        await e.stop()
        assert not db.pending_records and durable("archive_records")==9
        assert a.pending()==0
    assert not db.pending_records and not db.pending_events
asyncio.run(run())
print("PASS quiet live archive: shared dynamic interval/pressure, immediate webpage, true projection summary/no-op, manual drain, warnings, edit/delete, graceful stop")
