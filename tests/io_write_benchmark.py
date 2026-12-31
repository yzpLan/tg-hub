"""Offline synthetic benchmark on a scratch mount; never use production data."""
import asyncio,contextlib,datetime,os,sqlite3,time
from pathlib import Path
from types import SimpleNamespace as NS
from app import db,archive_store,engine as m

assert str(db.DATA).startswith("/bench/"), "benchmark requires an isolated scratch mount"
assert not db.DB.exists()
db.init()
generation=(datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(hours=1)).isoformat()
chats=[str(-1007000000000-i) for i in range(14)]
with db.conn() as c:
    c.executemany("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",[(x,"QA source "+str(i),generation) for i,x in enumerate(chats)])
base=datetime.datetime.now(datetime.timezone.utc)
def io():
    fields={}
    f=Path("/sys/fs/cgroup/io.stat")
    if f.is_file():
        for line in f.read_text().splitlines():
            words=line.split()
            for v in words[1:]:
                if v.startswith("wbytes="):fields[words[0]]=int(v.split("=")[1])
    p={k:int(v.strip()) for k,v in (x.split(":",1) for x in Path("/proc/self/io").read_text().splitlines())}
    return fields,p
class Fake:
    def __init__(self):self.messages={}
    async def get_entity(self,ref):return NS(noforwards=False,left=False,kicked=False,username="qa",ref=str(ref))
    async def iter_messages(self,entity,**kw):
        assert not hasattr(m.Engine,"_check_archive_source"),"live-only benchmark forbids history"
        for msg in self.messages.get(entity.ref,[]):
            if msg.id>kw.get("min_id",0):yield msg
async def workload():
    e=m.Engine();e.user=Fake();e.user_status="已连接"
    if hasattr(e,"_archive_ready"):
        e._archive_ready(e.user,force=True);e.archive_live_since=base
    for turn in range(12):
        stamp=base+datetime.timedelta(minutes=turn)
        db.utcnow=lambda stamp=stamp:stamp.isoformat()
        for i,ch in enumerate(chats[:5]):
            msg=NS(id=turn+1,date=stamp,raw_text="synthetic chat "+("x"*120),sender_id=100,noforwards=False,out=False)
            e.user.messages[ch]=[msg]
            await e.on_user(NS(message=msg,chat_id=int(ch),chat=NS(noforwards=False)))
            if i%2==1:archive_store.flush()
        for src in db.rows("SELECT * FROM sources ORDER BY chat"):
            result=await e._check_archive_source(src) if hasattr(e,"_check_archive_source") else await e._catchup_source(src)
            assert result["ok"],result
        archive_store.flush()
        for _ in range(25):
            db.settings();archive_store.source_rows();archive_store.flush()
    assert db.rows("SELECT count(*) n FROM archive_records")[0]["n"]==60
    assert db.rows("SELECT count(*) n FROM archive_dirty")[0]["n"]==0
    assert sum(r["live_count"] for r in archive_store.source_rows())==60
    assert db.rows("SELECT count(*) n FROM events WHERE kind='archive'")[0]["n"]>=(0 if hasattr(m.Engine,"_log_archive_projection") else 60)
mode=os.getenv("BENCH_MODE","app")
anchor=contextlib.nullcontext()
if mode=="anchor-only":
    @contextlib.contextmanager
    def hold():
        c=sqlite3.connect(db.DB)
        c.execute("SELECT 1 FROM sqlite_master").fetchall()
        try:yield
        finally:c.close()
    anchor=hold()
elif mode=="app" and hasattr(db,"runtime_wal"):
    anchor=db.runtime_wal()
with db.conn() as c:assert c.execute("PRAGMA synchronous").fetchone()[0]==2
with anchor:
    t=time.monotonic();before=io()
    asyncio.run(workload())
time.sleep(2)
after=io()
print("mode",mode,"elapsed_s",round(time.monotonic()-t,2))
print("device_write_bytes",{k:v-before[0].get(k,0) for k,v in after[0].items() if v-before[0].get(k,0)})
print("logical_write_bytes",after[1]["wchar"]-before[1]["wchar"],"process_write_bytes",after[1]["write_bytes"]-before[1]["write_bytes"])
print("records",60,"logs",db.rows("SELECT count(*) n FROM events WHERE kind='archive'")[0]["n"])
