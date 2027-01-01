"""Offline defaults/migrations, Compose local-day retention and pending queue."""
import asyncio,json,os
from datetime import datetime,date,timezone,timedelta
from unittest.mock import patch
from app import db,archive_store as store,migration
from app.engine import Engine

assert not db.DB.exists(),"fresh isolated data required"
os.environ["TZ"]="Asia/Shanghai"
db.init()
assert store.default_days()==30
raw=json.dumps({"sources":[{"chat":"-1001"},{"chat":"-1002","retention_days":0},{"chat":"-1003","retention_days":"17"},{"chat":"-1004","retention_days":2.5},{"chat":"-1005","retention_days":True},{"chat":"-1006","retention_days":-1}]})
assert migration.apply(raw)["skipped"]==3
assert {r["chat"]:r["retention_days"] for r in db.rows("SELECT chat,retention_days FROM sources")}=={"-1001":30,"-1002":0,"-1003":17}
# Existing values, even former defaults, cannot be distinguished from explicit
# user settings. Preserve them verbatim across an upgrade.
db.save_settings({"archive_default_retention":7,"log_retention_days":365})
db.write("UPDATE sources SET retention_days=7 WHERE chat='-1001'")
db.write("DELETE FROM settings WHERE key='archive_schema_v2'")
db.init()
assert db.settings()["archive_default_retention"]==7
assert {r["chat"]:r["retention_days"] for r in db.rows("SELECT chat,retention_days FROM sources")}=={"-1001":7,"-1002":0,"-1003":17}
# Obsolete settings do not affect new operation or delete existing logs.
with db.conn() as c:
    c.executemany("INSERT OR REPLACE INTO settings VALUES(?,?)",[(k,"1") for k in ("log_retention_days","automation_log_retention_days","max_file_mib")])
    c.execute("INSERT INTO events(date,level,kind,detail) VALUES('2000-01-01T00:00:00+00:00','info','qa','retained')")
db.init()
assert not ({"log_retention_days","automation_log_retention_days","max_file_mib"}&db.settings().keys())
assert db.rows("SELECT * FROM events WHERE detail='retained'")
assert not hasattr(Engine,"storage_maintenance_loop")
db.write("DELETE FROM settings WHERE key='archive_default_retention'")
db.init()
assert store.default_days()==30
# Very old source schema lacks a per-source retention column.
with db.conn() as c:
    c.execute("DROP TABLE sources")
    c.execute("CREATE TABLE sources(chat TEXT PRIMARY KEY,title TEXT NOT NULL,enabled INTEGER NOT NULL DEFAULT 0,keyword TEXT NOT NULL DEFAULT '',last_id INTEGER DEFAULT 0)")
    c.execute("INSERT INTO sources(chat,title) VALUES('-1009','legacy source')")
db.write("DELETE FROM settings WHERE key='archive_schema_v2'")
db.init()
assert db.rows("SELECT retention_days FROM sources WHERE chat='-1009'")==[{"retention_days":30}]
db.write("INSERT INTO sources(chat,title,retention_days) VALUES('-10010','local day source',2)")
db.write("INSERT INTO sources(chat,title,retention_days) VALUES('-10011','permanent source',0)")
before=datetime(2026,12,30,15,59,tzinfo=timezone.utc)
after=before+timedelta(minutes=1)
assert store.retention_day(before)==date(2026,12,30)
assert store.retention_day(after)==date(2026,12,31)
os.environ["TZ"]="America/Los_Angeles"
assert store.retention_day(after)==date(2026,12,30)
os.environ["TZ"]="Asia/Shanghai"
# At Shanghai local 12/30, 2-day retention includes 12/29 and 12/30.
old=datetime(2026,12,29,1,tzinfo=timezone.utc)
fresh=old+timedelta(days=1)
assert store.put("history","history-independent","-10010","old",2,old,"QA","manual history","texts")
assert store.put("live","","-10011","permanent",3,old,"QA","permanent","texts")
with db.runtime_wal():
    assert store.put("live","","-10010","local",4,old,"QA","old but in range","texts",ingest_method="event",replayable=True)
    assert store.put("live","","-10010","local",5,fresh,"QA","fresh","texts",ingest_method="event",replayable=True)
    db.log("archive","QA ordinary prior projection summary",replayable=True)
    assert len(db.pending_records)==2 and len(db.pending_events)==1
    # No expired records: must not call barrier or otherwise drain the buffer.
    with patch.object(db,"flush_pending",side_effect=AssertionError("unexpected buffer drain")):
        assert store.clean_retention(today=store.retention_day(before))==0
    assert len(db.pending_records)==2 and len(db.pending_events)==1
    # Rollover + actual expiry drains the buffer, removes only expired live
    # records, leaves history and permanent source intact.
    assert store.clean_retention(today=store.retention_day(after))==1
    rows=db.rows("SELECT scope,chat,mid FROM archive_records ORDER BY mid")
    assert [(r["scope"],r["chat"],r["mid"]) for r in rows]==[("history","-10010",2),("live","-10011",3),("live","-10010",5)],rows
    assert not db.pending_records
# The daily scheduler runs once at startup and then at Compose-local midnight.
async def tick():
    engine=Engine()
    days=[]
    with patch.object(store,"clean_retention",side_effect=lambda *,today:days.append(today) or 0):
        assert await engine.archive_retention_tick(before)
        assert not await engine.archive_retention_tick(before+timedelta(seconds=30))
        assert await engine.archive_retention_tick(after)
        assert not await engine.archive_retention_tick(after+timedelta(hours=4))
    assert days==[date(2026,12,30),date(2026,12,31)]
asyncio.run(tick())
print("PASS 30-day defaults, legacy preservation, validated imports, Compose-local daily retention, no-change buffer preservation, live/history expiry isolation")
