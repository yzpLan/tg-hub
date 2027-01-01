"""Simulated hour, exact projection ticks, isolated scratch data only.
Set PROJECTION_SECONDS=2 for v1.0.2, 150 for v1.0.3, 300 for v1.0.4.
Set CHECKPOINT_MINUTES=3 for v1.0.3+ and VERIFY_REALTIME=1.
All modes verify identical messages and final TXT contents; 1.0.7 deliberately reduces ordinary logs.
"""
import asyncio,datetime,os,time,json
from pathlib import Path
from types import SimpleNamespace as NS
from app import db,archive_store as a,engine as m
assert str(db.DATA).startswith("/bench/") and not db.DB.exists()
db.init()
# Check actual transaction policy of the image/source under test, without
# changing any settings. Prior release versions expose only the FULL default.
import inspect
low_write=False
with db.conn() as c:assert c.execute("PRAGMA synchronous").fetchone()[0]==2
if "replayable" in inspect.signature(db.conn).parameters:
    with db.conn(replayable=True) as c:low_write=c.execute("PRAGMA synchronous").fetchone()[0]==1
if os.getenv("EXPECT_REPLAYABLE_NORMAL"):assert low_write
base=datetime.datetime.now(datetime.timezone.utc).replace(hour=5,minute=0,second=0,microsecond=0)
generation=(base-datetime.timedelta(hours=1)).isoformat()
chats=[str(-1007000000000-i) for i in range(14)]
with db.conn() as c:
    c.executemany("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",[(x,"QA source "+str(i),generation) for i,x in enumerate(chats)])
def io():
    return {words[0]:int(next(x.split("=")[1] for x in words[1:] if x.startswith("wbytes="))) for words in (line.split() for line in Path("/sys/fs/cgroup/io.stat").read_text().splitlines()) if words}
class Fake:
    def __init__(self):self.messages={}
    async def get_entity(self,ref):return NS(noforwards=False,left=False,kicked=False,username="qa",ref=str(ref))
    async def iter_messages(self,entity,**kw):
        assert not hasattr(m.Engine,"_check_archive_source"),"live-only benchmark forbids history"
        for msg in self.messages.get(entity.ref,[]):
            if msg.id>kw.get("min_id",0):yield msg
interval=int(os.getenv("PROJECTION_SECONDS","2"))
cp_every=int(os.getenv("CHECKPOINT_MINUTES","1"))
counts={ch:0 for ch in chats};flushes=0
mutation_bench=os.getenv("MUTATION_BENCH","0")=="1"
deleted=0;unrelated_deletes=0
shared_interval=not hasattr(db,"BATCH_SECONDS") and hasattr(m.Engine,"_log_archive_projection")
batch_interval=interval if shared_interval else int(os.getenv("BATCH_SECONDS",str(getattr(db,"BATCH_SECONDS",60))))
next_batch=batch_interval
def clock_at(second):
    stamp=base+datetime.timedelta(seconds=second)
    db.utcnow=lambda:stamp.isoformat()
    return stamp
async def workload():
    global flushes,deleted,unrelated_deletes
    e=m.Engine();e.user=Fake();e.user_status="已连接"
    if hasattr(e,"_archive_ready"):
        e._archive_ready(e.user,force=True);e.archive_live_since=base
    next_tick=0;pending=[]
    use_writeback=hasattr(a,"_settle_writeback") and os.getenv("PROJECTION_WRITEBACK","1")=="1"
    def project_through(at):
        nonlocal next_tick
        global flushes,next_batch
        if hasattr(db,"flush_pending") and not shared_interval:
            while next_batch<=at:
                clock_at(next_batch);db.flush_pending();next_batch+=batch_interval
        while next_tick<=at:
            clock_at(next_tick)
            done=a.flush(100,durable=False) if use_writeback else a.flush(100)
            flushes+=done
            if shared_interval:e._log_archive_projection(done)
            next_tick+=interval
    for minute in range(60):
        e.user.messages={}
        offset=minute*60
        for i,second in enumerate((2,6,9,18,32,45,54)):
            at=offset+second
            project_through(at)
            stamp=clock_at(at)
            index=(minute*3+i*5)%12 if i>=3 else (minute+i)%4
            chat=chats[index];counts[chat]+=1
            msg=NS(id=counts[chat],date=stamp,raw_text="synthetic message "+("x"*(90+(minute+i)%70)),sender_id=100,noforwards=False,out=False)
            e.user.messages.setdefault(chat,[]).append(msg)
            await e.on_user(NS(message=msg,chat_id=int(chat),chat=NS(noforwards=False)))
            if i==2 and minute%2==0:
                edited=NS(**vars(msg));edited.raw_text+=" edited"
                await e.on_edit(NS(message=edited,chat_id=int(chat),chat=NS(noforwards=False),id=edited.id))
                e.user.messages[chat][-1]=edited
            if mutation_bench:
                # 420 unrelated delete notifications, one per collected message;
                # plus six ordinary deletes in enabled archived chats.
                await e.on_deleted(NS(chat_id=int(chats[-1])-1000,deleted_ids=[msg.id]))
                unrelated_deletes+=1
                if i==6 and minute%10==0:
                    await e.on_deleted(NS(chat_id=int(chat),deleted_ids=[msg.id]))
                    deleted+=1
            live=sum(r["live_count"] for r in a.source_rows())
            if os.getenv("VERIFY_REALTIME"):assert live==sum(counts.values())-deleted,(live,counts,deleted)
        project_through(offset+59)
        clock_at(offset+59)
        for src in db.rows("SELECT * FROM sources ORDER BY chat"):
            if hasattr(e,"_check_archive_source"):result=await e._check_archive_source(src,pending_checks=pending)
            elif hasattr(e,"_commit_archive_checks"):result=await e._catchup_source(src,pending_checks=pending)
            else:result=await e._catchup_source(src)
            assert result["ok"],result
        if hasattr(e,"_commit_archive_checks") and (minute%cp_every==0 or minute==59):e._commit_archive_checks(pending)
    project_through(3600)
    clock_at(3600)
    done=a.flush(100,settle_writeback=True) if use_writeback else a.flush(100)
    flushes+=done
    if shared_interval:e._log_archive_projection(done)
    assert db.rows("SELECT count(*) n FROM archive_records")[0]["n"]==420-deleted
    assert db.rows("SELECT count(*) n FROM archive_dirty")[0]["n"]==0
    assert sum(r["live_count"] for r in a.source_rows())==420-deleted
    logs=db.rows("SELECT * FROM events WHERE kind='archive'")
    if shared_interval:
        assert len(logs)==3600//interval and all("消息归档完成" in r["detail"] and "消息 #" not in r["detail"] for r in logs),logs
    else:assert len(logs)==450
    assert all(r["last_id"]==(0 if hasattr(e,"_check_archive_source") else counts[r["chat"]]) for r in db.rows("SELECT * FROM sources"))
    for r in db.rows("SELECT * FROM archive_file_stats"):
        folder=db.rows("SELECT folder FROM archive_folders WHERE chat=?",(r["chat"],))[0]["folder"]
        path=a.file_path(r,folder)
        messages=db.rows("SELECT * FROM archive_records WHERE scope=? AND batch=? AND chat=? AND day=? ORDER BY date,mid",(r["scope"],r["batch"],r["chat"],r["day"]))
        expected="".join(a.log_text(x,a.zone(),False) for x in messages).encode("utf-8")
        assert path.read_bytes()==expected
with db.runtime_wal():
    t=time.monotonic();before=io();asyncio.run(workload())
time.sleep(2)
after=io()
print(json.dumps({"records":420-deleted,"ingested":420,"edits":30,"deleted":deleted,"unrelated_deletes":unrelated_deletes,"events":db.rows("SELECT count(*) n FROM events WHERE kind='archive'")[0]["n"],"low_write":low_write,"writeback":hasattr(a,"_settle_writeback") and os.getenv("PROJECTION_WRITEBACK","1")=="1","projected_files":flushes,"interval":interval,"checkpoint_minutes":cp_every,"batch_seconds":batch_interval if hasattr(db,"flush_pending") else 0,"seconds":time.monotonic()-t,"bytes":{k:v-before.get(k,0) for k,v in after.items()}}))
