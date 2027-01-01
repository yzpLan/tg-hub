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
    assert db.rows("SELECT count(*) n FROM events WHERE kind='archive'")[0]["n"]==0
code="from app import archive_store as s,db\nfrom datetime import datetime,timezone\nimport os\nwith db.runtime_wal():\n assert s.put('live','',"+repr(chat)+",'Synthetic QA source',3,datetime.now(timezone.utc),'QA','crash pending','texts',require_enabled=True,generation="+repr(gen)+",ingest_method='event')\n os._exit(0)\n"
subprocess.run([sys.executable,"-c",code],check=True)
assert source()["live_count"]==3 and store.pending()==1
assert store.flush()==1 and "crash pending" in path.read_text()

# Live-only intake: no history request on restart, reconnect, permission
# health or manual repair. Exact UTC-second boundary; old connection events
# are ignored only for archive intake. Deferred health metadata is guarded
# by the source generation (never advances a history checkpoint).
chat2="-100700001002"
db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days,last_id) VALUES(?,?,1,?,0,42)",(chat2,"Synthetic QA live-only",gen))
class Fake:
    def __init__(self):
        self.entity=NS(noforwards=False,left=False,kicked=False,username="qa")
        self.messages=[];self.history_reads=0;self.connected=True
        self._sender=NS(_state=NS(id=1,time_offset=0),_transport_connected=lambda:self.connected)
    async def get_entity(self,ref):return self.entity
    async def iter_messages(self,entity,**kwargs):
        self.history_reads+=1
        raise AssertionError("live-only health must not fetch history")
        yield
def checkpoint_row():
    return db.rows("SELECT * FROM sources WHERE chat=?",(chat2,))[0]
def event(mid,stamp,*,client=None,text="live QA",protected=False):
    return NS(message=NS(id=mid,date=stamp,raw_text=text,sender_id=100,noforwards=protected,out=False),chat_id=int(chat2),chat=NS(noforwards=False),client=client)
async def checkpoint_qa():
    e=m.Engine();e.user=Fake();e.user_status="已连接"
    # An identity that isn't ready cannot archive startup backlog.
    await e.on_user(event(1,datetime.now(timezone.utc),client=e.user))
    assert not store.has_live(chat2,1)
    e._archive_ready(e.user,force=True)
    cutoff=e.archive_live_since
    assert cutoff.microsecond==0
    await e.on_user(event(2,cutoff-timedelta(seconds=1),client=e.user))
    assert not store.has_live(chat2,2)
    await e.on_user(event(3,cutoff,client=e.user))
    assert store.has_live(chat2,3)
    # During a transport outage Telethon is_connected can remain true.
    e.user.connected=False
    await e.on_user(event(4,cutoff+timedelta(seconds=1),client=e.user))
    assert not store.has_live(chat2,4)
    e.user.connected=True;e.user._sender._state.id=2
    e._archive_reconnected(e.user)
    cutoff=e.archive_live_since
    await e.on_user(event(5,cutoff-timedelta(seconds=1),client=e.user))
    await e.on_user(event(6,cutoff,client=e.user))
    assert not store.has_live(chat2,5) and store.has_live(chat2,6)
    # If a queued event beats the successful reconnect callback, the changed
    # MTProto state ID establishes the boundary independently.
    e.user._sender._state.id=3
    await e.on_user(event(7,datetime.now(timezone.utc)-timedelta(seconds=10),client=e.user))
    assert not store.has_live(chat2,7)
    cutoff=e.archive_live_since
    e._archive_reconnected(e.user)
    assert e.archive_live_since==cutoff
    await e.on_user(event(8,cutoff,client=e.user))
    assert store.has_live(chat2,8)
    # Old client events and protected/keyword-excluded events stay excluded.
    await e.on_user(event(9,cutoff,client=Fake()))
    db.write("UPDATE sources SET keyword='live' WHERE chat=?",(chat2,))
    await e.on_user(event(10,cutoff,text="excluded",client=e.user))
    await e.on_user(event(11,cutoff,protected=True,client=e.user))
    assert all(not store.has_live(chat2,x) for x in (9,10,11))
    db.write("UPDATE sources SET keyword='' WHERE chat=?",(chat2,))
    # Source activation generation retains exact identity while allowing
    # a genuine same-second Telegram message.
    same_second=(cutoff+timedelta(microseconds=500000)).isoformat()
    db.write("UPDATE sources SET archive_started_at=? WHERE chat=?",(same_second,chat2))
    await e.on_user(event(12,cutoff,client=e.user))
    assert store.has_live(chat2,12)
    assert store.put("live","",chat2,"QA",13,cutoff,"QA","wrong generation","texts",require_enabled=True,generation=gen,ingest_method="event") is None
    # Restart does not read Telegram history, and a manual check only checks
    # permission. A replay from before the new live fence is discarded.
    restarted=m.Engine();restarted.user=Fake();restarted.user_status="已连接";restarted._archive_ready(restarted.user,force=True)
    rc=restarted.archive_live_since
    await restarted.on_user(event(14,rc-timedelta(seconds=1),client=restarted.user))
    assert not store.has_live(chat2,14)
    pending=[];result=await restarted._check_archive_source(checkpoint_row(),pending_checks=pending)
    assert result["ok"] and result["scanned"]==result["added"]==0
    assert pending and restarted.user.history_reads==0 and checkpoint_row()["last_id"]==42
    # Manual check can finish after deferred health; timestamp never regresses.
    newer=(datetime.now(timezone.utc)+timedelta(minutes=1)).isoformat()
    with patch.object(db,"utcnow",lambda:newer):
        assert (await restarted.retry_archive_source(chat2))["ok"]
    restarted._commit_archive_checks(pending)
    assert not pending and checkpoint_row()["last_checked_at"]==newer
    assert checkpoint_row()["last_id"]==42 and restarted.user.history_reads==0
    # Manual source enable resolves permission without reading the latest
    # message or modifying the compatibility checkpoint.
    from app import web
    db.write("UPDATE sources SET enabled=0 WHERE chat=?",(chat2,))
    async def resolve(ref):return {"chat":chat2,"title":"QA"}
    restarted.resolve=resolve
    with patch.object(web,"engine",restarted):
        assert (await web.source_toggle(chat2,web.Toggle(enabled=True)))["ok"]
    assert checkpoint_row()["enabled"] and checkpoint_row()["last_id"]==42 and restarted.user.history_reads==0
    old_gen=checkpoint_row()["archive_started_at"]
    pending=[(newer,chat2,old_gen)]
    cleared=store.clear_all_messages()
    assert cleared["messages"]>=1 and checkpoint_row()["archive_started_at"]!=old_gen
    restarted._commit_archive_checks(pending)
    assert checkpoint_row()["last_id"]==42 and not store.has_live(chat2,12)
    # Stale health metadata for disabled/re-enabled generation is ignored.
    old_gen=checkpoint_row()["archive_started_at"]
    pending=[(newer,chat2,old_gen)]
    db.write("UPDATE sources SET enabled=0 WHERE chat=?",(chat2,))
    different=(datetime.now(timezone.utc)+timedelta(seconds=1)).isoformat()
    db.write("UPDATE sources SET enabled=1,archive_started_at=?,last_checked_at='' WHERE chat=?",(different,chat2))
    restarted._commit_archive_checks(pending)
    assert checkpoint_row()["last_id"]==42 and checkpoint_row()["last_checked_at"]==""
asyncio.run(checkpoint_qa())
print("PASS: realtime counts, dirty replay, live-only startup/reconnect, source generations, and health-only checks")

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
    assert verify_modes(lambda:msg(1))
    assert store.has_live(chat3,1) and db.pending_records
    assert verify_modes(db.flush_pending,normal=True)==1
    assert verify_modes(lambda:msg(2,"catchup"))
    # History and edit paths cannot set NORMAL even if passed an unsafe flag.
    assert verify_modes(lambda:msg(3,"catchup",scope="history"))
    verify_modes(lambda:msg(1,"edit",text="QA edited"))
    assert db.pending_records and verify_modes(db.flush_pending,normal=True)==1
    verify_modes(lambda:msg(4,"catchup",replayable=False))
    verify_modes(lambda:db.log("archive","QA routine",replayable=True))
    assert verify_modes(db.flush_pending,normal=True)==1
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
    assert verify_modes(db.flush_pending,normal=True)==1
    pending=next(x for x in store.pending_replies() if x["chat"]==chat3)
    assert verify_modes(lambda:store.finish_reply(pending,"resolved","QA","resolved reply"))
    assert db.pending_records and verify_modes(db.flush_pending,normal=True)==1
    assert verify_modes(lambda:store.clear_live(chat3))>=1

# Process-only abrupt termination leaves committed WAL transactions readable.
# This is not a power-loss test; WAL NORMAL can lose unsynced transactions
# when the operating system or storage loses power.
code="from app import archive_store as s,db\nfrom datetime import datetime,timezone\nimport os\nwith db.runtime_wal():\n assert s.put('live','',"+repr(chat3)+",'QA low write',99,datetime.now(timezone.utc),'QA','NORMAL committed','texts',require_enabled=True,generation="+repr(generation)+",ingest_method='event',replayable=True)\n db.flush_pending()\n os._exit(0)\n"
subprocess.run([sys.executable,"-c",code],check=True)
assert store.has_live(chat3,99)
assert not any("消息 #99" in r["detail"] for r in db.rows("SELECT detail FROM events WHERE kind='archive'"))
assert store.pending()>0 and store.flush(100)>0

# Exercise the actual manual and automatic health-check entry points with their
# real transaction choices. The fake Telegram client never touches network.
async def mode_qa():
    chat4="-100700001004"
    db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat4,"QA mode entry",generation))
    e=m.Engine();e.user=Fake();e.user_status="已连接";e._archive_ready(e.user,force=True)
    def mk(mid):
        return NS(id=mid,date=datetime.now(timezone.utc),raw_text="QA real entry",sender_id=100,noforwards=False,out=False)
    def row():return db.rows("SELECT * FROM sources WHERE chat=?",(chat4,))[0]
    with patch.object(db,"conn",traced_conn),db.runtime_wal():
        modes.clear();await e.on_user(NS(message=mk(1),chat_id=int(chat4),chat=NS(noforwards=False)))
        assert 1 not in modes and store.has_live(chat4,1)
        assert verify_modes(db.flush_pending,normal=True)==1
        e.user.messages=[mk(1),mk(2)]
        pending=[];modes.clear();r=await e._check_archive_source(row(),pending_checks=pending)
        assert r["ok"] and r["added"]==0 and e.user.history_reads==0 and pending
        assert not store.has_live(chat4,2)
        verify_modes(lambda:e._commit_archive_checks(pending),normal=True)
        e.user.messages=[mk(3)]
        modes.clear();r=await e.retry_archive_source(chat4)
        assert r["ok"] and r["added"]==0 and modes and set(modes)=={2},modes
        # The recovery and warning paths are never NORMAL.
        e.user.entity.noforwards=True
        modes.clear();r=await e._check_archive_source(row(),pending_checks=[])
        assert not r["ok"] and modes and set(modes)=={2},modes
        e.user.entity.noforwards=False
        e.archive_retry.clear()
        e.user.messages=[mk(4)]
        modes.clear();r=await e._check_archive_source(row(),pending_checks=[])
        assert r["ok"] and r["added"]==0 and modes and set(modes)=={2},modes
        assert e.user.history_reads==0 and not store.has_live(chat4,4)
        pending=[(db.utcnow(),chat4,generation)]
        verify_modes(lambda:e._commit_archive_checks(pending),normal=True)
        verify_modes(lambda:e._commit_archive_checks([(db.utcnow(),chat4,generation)],replayable=False))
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
    def projection(limit,**kwargs):
        assert kwargs.get("durable") is False
        projected.append(ticks[0])
        return 100 if ticks[0]==300 else 1
    fake_time=NS(monotonic=lambda:ticks[0])
    fake_asyncio=NS(to_thread=run_thread,sleep=sleep,CancelledError=asyncio.CancelledError)
    with patch.object(m,"time",fake_time),patch.object(m,"asyncio",fake_asyncio),patch.object(store,"clean_retention",lambda **kwargs:0),patch.object(store,"refresh_file_presence",lambda:0),patch.object(store,"flush",projection):
        try:await e.archive_projection_loop()
        except asyncio.CancelledError:pass
    assert m.ARCHIVE_PROJECTION_SECONDS==300
    assert projected==[0,300,302,602],projected
asyncio.run(interval_qa())
print("PASS: default selective WAL NORMAL, critical FULL paths, manual recovery, process crash replay, and five-minute TXT projection")
