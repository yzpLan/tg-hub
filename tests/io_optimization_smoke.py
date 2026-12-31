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

# Candidate regression: authoritative counts and logs appear before TXT projection,
# in-flight changes cannot be lost when a batch commits older file snapshots,
# and a process crash after the message commit replays the durable dirty row.
import asyncio
import threading
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace as NS
from app import engine as m
store=archive_store
chat="-100700001001"
gen=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
stamp=datetime.now(timezone.utc)
db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat,"Synthetic QA source",gen))
def source(ref=chat):
    return next(r for r in store.source_rows() if r["chat"]==ref)
def add(mid,text):
    return store.put("live","",chat,"Synthetic QA source",mid,stamp+timedelta(seconds=mid),"QA",text,"texts",require_enabled=True,generation=gen,ingest_method="event")
entered=threading.Event();release=threading.Event();errors=[]
original=store.write_projection
def stalled(*args,**kwargs):
    entered.set()
    assert release.wait(5),"projection test timed out"
    return original(*args,**kwargs)
def run_projection():
    try:assert store.flush()==1
    except BaseException as ex:errors.append(ex)
with db.runtime_wal():
    assert add(1,"first")
    assert source()["live_count"]==1 and source()["live_files"]==0
    assert store.pending()==1
    with patch.object(store,"write_projection",stalled):
        worker=threading.Thread(target=run_projection)
        worker.start()
        try:
            assert entered.wait(5)
            assert add(2,"second")
            assert source()["live_count"]==2
        finally:
            release.set();worker.join(5)
        assert not worker.is_alive() and not errors,errors
    assert store.pending()==1, "new dirty generation was lost"
    assert source()["live_count"]==2 and source()["live_files"]==1
    assert store.flush()==1 and store.pending()==0
    row=db.rows("SELECT * FROM archive_file_stats WHERE chat=?",(chat,))[0]
    folder=db.rows("SELECT folder FROM archive_folders WHERE chat=?",(chat,))[0]["folder"]
    path=store.file_path(row,folder)
    assert "first" in path.read_text() and "second" in path.read_text()
    assert db.rows("SELECT count(*) n FROM events WHERE kind='archive'")[0]["n"]==2
code="from app import archive_store as s,db\nfrom datetime import datetime,timezone\nimport os\nwith db.runtime_wal():\n assert s.put('live','',"+repr(chat)+",'Synthetic QA source',3,datetime.now(timezone.utc),'QA','crash pending','texts',require_enabled=True,generation="+repr(gen)+",ingest_method='event')\n os._exit(0)\n"
subprocess.run([sys.executable,"-c",code],check=True)
assert source()["live_count"]==3 and store.pending()==1
assert store.flush()==1 and "crash pending" in path.read_text()

# Healthy-source checkpoints may lag on disk, but all accepted messages have
# committed and in-memory progress avoids fetching them again. Restart only
# replays an already-stored message; stale generation cannot advance a reset.
chat2="-100700001002"
db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat2,"Synthetic QA checkpoint",gen))
class Fake:
    def __init__(self):
        self.entity=NS(noforwards=False,left=False,kicked=False,username="qa")
        self.messages=[];self.min_ids=[]
    async def get_entity(self,ref):return self.entity
    async def iter_messages(self,entity,**kwargs):
        self.min_ids.append(kwargs.get("min_id",0))
        for msg in self.messages:
            if msg.id>kwargs.get("min_id",0):yield msg
def checkpoint_row():
    return db.rows("SELECT * FROM sources WHERE chat=?",(chat2,))[0]
async def checkpoint_qa():
    e=m.Engine();e.user=Fake();e.user_status="已连接"
    msg=NS(id=1,date=datetime.now(timezone.utc),raw_text="checkpoint durable",sender_id=100,noforwards=False,out=False)
    await e.on_user(NS(message=msg,chat_id=int(chat2),chat=NS(noforwards=False)))
    e.user.messages=[msg];pending=[]
    result=await e._catchup_source(checkpoint_row(),pending_checks=pending)
    assert result["ok"] and result["scanned"]==1 and result["added"]==0
    assert store.has_live(chat2,1) and checkpoint_row()["last_id"]==0
    assert pending and pending[-1][0]==1
    result=await e._catchup_source(checkpoint_row(),pending_checks=pending)
    assert result["ok"] and result["scanned"]==0 and e.user.min_ids[-1]==1
    # New Engine simulates loss of in-memory checkpoint before its batch.
    restarted=m.Engine();restarted.user=Fake();restarted.user_status="已连接";restarted.user.messages=[msg]
    result=await restarted._catchup_source(checkpoint_row())
    assert result["ok"] and result["scanned"]==1 and result["added"]==0
    assert checkpoint_row()["last_id"]==1
    # Manual retry can finish after a deferred healthy scan; committing
    # that older metadata must not regress the manual retry's time/progress.
    newer=(datetime.now(timezone.utc)+timedelta(minutes=1)).isoformat()
    with patch.object(db,"utcnow",lambda:newer):
        assert (await e.retry_archive_source(chat2))["ok"]
    e._commit_archive_checks(pending)
    assert not pending and checkpoint_row()["last_checked_at"]==newer
    assert checkpoint_row()["last_id"]==1

    # Actual clear-all changes the source generation. A stale pending update
    # cannot move the cleared source checkpoint or recreate old messages.
    pending=[(10,newer,chat2,gen)]
    cleared=store.clear_all_messages()
    assert cleared["messages"]>=1 and checkpoint_row()["archive_started_at"]!=gen
    e._commit_archive_checks(pending)
    assert checkpoint_row()["last_id"]==1 and not store.has_live(chat2,1)
    # Disable/re-enable then reset progress: the old generation is ignored.
    old_gen=checkpoint_row()["archive_started_at"]
    pending=[(10,newer,chat2,old_gen)]
    db.write("UPDATE sources SET enabled=0 WHERE chat=?",(chat2,))
    different=(datetime.now(timezone.utc)+timedelta(seconds=1)).isoformat()
    db.write("UPDATE sources SET enabled=1,archive_started_at=?,last_id=0,last_checked_at='' WHERE chat=?",(different,chat2))
    e._commit_archive_checks(pending)
    assert checkpoint_row()["last_id"]==0 and checkpoint_row()["last_checked_at"]==""
asyncio.run(checkpoint_qa())
print("PASS: realtime counts before TXT, concurrent dirty generation, crash pending replay and generation-scoped checkpoint batching")

# The public default is selective WAL NORMAL only on explicitly replayable
# transactions; there is no configuration mode or migration setting.
# Inspect actual PRAGMA values, not merely a caller's flag.
from contextlib import contextmanager
assert not ({"archive_low_write","archive_projection_seconds"}&db.settings().keys())
with db.conn() as c:assert c.execute("PRAGMA synchronous").fetchone()[0]==2
with db.conn(replayable=True) as c:assert c.execute("PRAGMA synchronous").fetchone()[0]==1

actual_conn=db.conn
modes=[]
@contextmanager
def traced_conn(*args,**kwargs):
    with actual_conn(*args,**kwargs) as c:
        modes.append(c.execute("PRAGMA synchronous").fetchone()[0])
        yield c
def verify_modes(fn,normal=False):
    modes.clear();value=fn()
    assert modes and all(x in (1,2) for x in modes),modes
    assert (1 in modes)==normal,(fn,modes)
    return value

chat3="-100700001003";generation=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat3,"QA low write",generation))
with patch.object(db,"conn",traced_conn),db.runtime_wal():
    def msg(mid,method="event",replayable=True,scope="live",text="QA message"):
        return store.put(scope,"qa-history" if scope=="history" else "",chat3,"QA low write",mid,datetime.now(timezone.utc),"QA",text,"texts",require_enabled=scope=="live",generation=generation,ingest_method=method,replayable=replayable)
    assert verify_modes(lambda:msg(1),normal=True)
    assert store.has_live(chat3,1)
    assert verify_modes(lambda:msg(2,"catchup"),normal=True)
    # History and edit paths cannot set NORMAL even if passed an unsafe flag.
    assert verify_modes(lambda:msg(3,"catchup",scope="history"))
    verify_modes(lambda:msg(1,"edit",text="QA edited"))
    verify_modes(lambda:msg(4,"catchup",replayable=False))
    verify_modes(lambda:db.log("archive","QA routine",replayable=True),normal=True)
    for level in ("warning","error"):
        verify_modes(lambda level=level:db.log("archive","QA important",level,replayable=True))
    for kind in ("config","auth","account","forward","schedule","download","maintenance","system"):
        verify_modes(lambda kind=kind:db.log(kind,"QA critical",replayable=True))
    with actual_conn(replayable=True) as c:
        try:db.log("archive","must not be NORMAL","warning",connection=c)
        except RuntimeError:pass
        else:raise AssertionError("warning accepted in NORMAL connection")
    verify_modes(lambda:db.save_settings({"max_file_mib":123}))
    verify_modes(lambda:db.new_session())
    assert verify_modes(lambda:db.reserve("qa:normal-mode-test","schedule"))
    verify_modes(lambda:db.finish("qa:normal-mode-test","sent"))
    verify_modes(lambda:db.enqueue("user",chat3,42,"files","qa.dat"))
    assert verify_modes(lambda:store.delete_live_message(chat3,2))==1
    verify_modes(lambda:store.flush(100))
    # A durable pending reply can be retried if its background enrichment
    # rolls back; it cannot create a new record.
    assert store.put("live","",chat3,"QA low write",5,datetime.now(timezone.utc),"QA","reply","texts",reply_id=999,reply_state="pending",require_enabled=True,generation=generation,ingest_method="event",replayable=True)
    pending=next(x for x in store.pending_replies() if x["chat"]==chat3)
    assert verify_modes(lambda:store.finish_reply(pending,"resolved","QA","resolved reply"),normal=True)
    assert verify_modes(lambda:store.clear_live(chat3))>=1

# Process-only abrupt termination leaves committed WAL transactions readable.
# This is not a power-loss test; WAL NORMAL can lose unsynced transactions
# when the operating system or storage loses power.
code="from app import archive_store as s,db\nfrom datetime import datetime,timezone\nimport os\nwith db.runtime_wal():\n assert s.put('live','',"+repr(chat3)+",'QA low write',99,datetime.now(timezone.utc),'QA','NORMAL committed','texts',require_enabled=True,generation="+repr(generation)+",ingest_method='event',replayable=True)\n os._exit(0)\n"
subprocess.run([sys.executable,"-c",code],check=True)
assert store.has_live(chat3,99)
assert any("消息 #99" in r["detail"] for r in db.rows("SELECT detail FROM events WHERE kind='archive'"))
assert store.pending()>0 and store.flush(100)>0

# Exercise the actual manual and automatic catch-up entry points with their
# real transaction choices. The fake Telegram client never touches network.
async def mode_qa():
    chat4="-100700001004"
    db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat4,"QA mode entry",generation))
    e=m.Engine();e.user=Fake();e.user_status="已连接"
    def mk(mid):
        return NS(id=mid,date=datetime.now(timezone.utc),raw_text="QA real entry",sender_id=100,noforwards=False,out=False)
    def row():return db.rows("SELECT * FROM sources WHERE chat=?",(chat4,))[0]
    with patch.object(db,"conn",traced_conn),db.runtime_wal():
        modes.clear();await e.on_user(NS(message=mk(1),chat_id=int(chat4),chat=NS(noforwards=False)))
        assert 1 in modes and store.has_live(chat4,1)
        e.user.messages=[mk(1),mk(2)]
        modes.clear();r=await e._catchup_source(row(),pending_checks=[])
        assert r["ok"] and r["added"]==1 and 1 in modes
        e.user.messages=[mk(3)]
        modes.clear();r=await e.retry_archive_source(chat4)
        assert r["ok"] and r["added"]==1 and modes and set(modes)=={2},modes
        # The recovery and warning paths are never NORMAL.
        e.user.entity.noforwards=True
        modes.clear();r=await e._catchup_source(row(),pending_checks=[])
        assert not r["ok"] and modes and set(modes)=={2},modes
        e.user.entity.noforwards=False
        e.archive_retry.clear()
        e.user.messages=[mk(4)]
        modes.clear();r=await e._catchup_source(row(),pending_checks=[])
        assert r["ok"] and r["added"]==1 and modes and set(modes)=={2},modes
        pending=[(4,db.utcnow(),chat4,generation)]
        verify_modes(lambda:e._commit_archive_checks(pending),normal=True)
        verify_modes(lambda:e._commit_archive_checks([(4,db.utcnow(),chat4,generation)],replayable=False))
asyncio.run(mode_qa())

# Actual projection loop uses the fixed 5-minute interval, while a full
# backlog batch is drained promptly. No mutable user setting controls it.
async def interval_qa():
    e=m.Engine();ticks=[0];projected=[]
    times=iter((299,300,301,302,601,602))
    async def run_thread(fn,*args,**kwargs):return fn(*args,**kwargs)
    async def sleep(seconds):
        try:ticks[0]=next(times)
        except StopIteration:raise asyncio.CancelledError
    def projection(limit):
        projected.append(ticks[0])
        return 100 if ticks[0]==300 else 1
    fake_time=NS(monotonic=lambda:ticks[0])
    fake_asyncio=NS(to_thread=run_thread,sleep=sleep,CancelledError=asyncio.CancelledError)
    with patch.object(m,"time",fake_time),patch.object(m,"asyncio",fake_asyncio),patch.object(store,"clean_retention",lambda:0),patch.object(store,"refresh_file_presence",lambda:0),patch.object(store,"flush",projection):
        try:await e.archive_projection_loop()
        except asyncio.CancelledError:pass
    assert m.ARCHIVE_PROJECTION_SECONDS==300
    assert projected==[0,300,302,602],projected
asyncio.run(interval_qa())
print("PASS: default selective WAL NORMAL, critical FULL paths, manual recovery, process crash replay, and five-minute TXT projection")
