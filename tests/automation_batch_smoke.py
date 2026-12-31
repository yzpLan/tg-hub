"""Synthetic automatic-forward/scheduled-task batch operations. No Telegram sends."""
import asyncio
import importlib
import os
from pathlib import Path
import sys
import types

from app import db,automation_store as a
from app import workspaces as registry

assert not db.DB.exists(),"fresh isolated DB required"
db.init()
SECRET="configuration-content-must-not-enter-event-summary"
db.save_settings({"forward_enabled":False,"schedule_enabled":False})

def rule(rid,source="-100123",target="-100234",*,enabled=0,include="",dbmod=db):
    dbmod.write("INSERT INTO rules(id,name,source,target,include,exclude,prefix,enabled) VALUES(?,?,?,?,?,?,?,?)",
                (rid,"QA rule",source,target,include,"",SECRET,enabled))

def sched(rid,target="-100234",*,enabled=0,cron="*/5 * * * *",dbmod=db):
    dbmod.write("INSERT INTO schedules(id,name,target,message,cron,enabled) VALUES(?,?,?,?,?,?)",
               (rid,"QA schedule",target,SECRET,cron,enabled))

def get(table,rid,dbmod=db):
    rows=dbmod.rows("SELECT * FROM "+table+" WHERE id=?",(rid,))
    return rows[0] if rows else None

class Fake:
    def __init__(self):
        self.user=object()
        self.user_identity={"id":"789"}
        self.user_status="已连接"
        self.calls=[]
        self.hook=None
    async def resolve(self,ref):
        self.calls.append(ref)
        if self.hook:self.hook(ref)
        if ref in ("@Unavailable","@Blocked"):
            raise RuntimeError(SECRET)
        if ref=="@FirstAlias":
            return {"chat":"-100123","title":"QA alias"}
        if ref=="@InvalidResponse":
            return {"chat":"bad injected id","title":SECRET}
        return {"chat":ref,"title":"QA "+ref}
    async def send_message(self,*args,**kwargs):raise AssertionError("must not send")
    async def forward_messages(self,*args,**kwargs):raise AssertionError("must not forward")

def outcome(result,rid):
    return next(x for x in result["items"] if x["id"]==rid)

async def invalid(kind,action,ids,engine):
    try:await a.batch(kind,action,ids,engine)
    except ValueError:pass
    else:raise AssertionError("invalid batch accepted")

async def main():
    fake=Fake()
    rule("first");rule("second")
    rule("already","-100777","-100888",enabled=1)
    rule("denied",target="@Unavailable")
    rule("badregex",include="[")
    rule("alias",target="@FirstAlias")
    rule("badreply",target="@InvalidResponse")
    for args in (("invalid","pause",["first"]),("forward","bad",["first"]),
                 ("forward","delete",[]),("forward","delete",["first","x:y"]),
                 ("forward","delete",["first","%"]),("forward","delete",["first",None]),
                 ("forward","delete",["x"]*501)):
        await invalid(*args,fake)
    assert not fake.calls
    r=await a.batch("forward","enable",["first","second","denied","badregex","alias","badreply","missing","already","first"],fake)
    assert (r["total"],r["success"],r["skipped"],r["failed"])==(8,2,1,5),r
    assert outcome(r,"first")["ok"] and outcome(r,"first")["changed"]
    assert "目标" in outcome(r,"denied")["message"] and SECRET not in str(r)
    assert "正则" in outcome(r,"badregex")["message"]
    assert "不能相同" in outcome(r,"alias")["message"]
    assert fake.calls.count("-100123")==fake.calls.count("-100234")==1
    assert get("rules","first")["enabled"]==1 and get("rules","first")["source_title"]=="QA -100123"
    assert get("rules","second")["enabled"]==1 and not get("rules","denied")["enabled"]
    assert not get("rules","badregex")["enabled"] and not get("rules","alias")["enabled"]
    assert not db.settings()["forward_enabled"]

    # In-flight tasks can be paused for future executions, but cannot be deleted.
    dispatched="fwd:first:-100123:1"
    assert db.reserve(dispatched,"forward")
    n=len(fake.calls)
    r=await a.batch("rules","pause",["first","denied","unknown"],fake)
    assert (r["success"],r["skipped"],r["failed"])==(1,1,1)
    assert "当前执行不受影响" in outcome(r,"first")["message"]
    assert len(fake.calls)==n and not get("rules","first")["enabled"]
    finished="fwd:second:-100123:2"
    assert db.reserve(finished,"forward")
    db.finish(finished,"sent")
    r=await a.batch("forward","delete",["first","second","missing"],fake)
    assert (r["success"],r["failed"])==(1,2)
    assert "正在执行" in outcome(r,"first")["message"]
    assert get("rules","first") and not get("rules","second")
    assert len(db.rows("SELECT * FROM dispatch"))==2 and len(fake.calls)==n
    db.finish(dispatched,"sent")
    r=await a.batch("forward","delete",["first"],fake)
    assert r["success"]==1 and len(db.rows("SELECT * FROM dispatch"))==2

    # Concurrent edits/deletion while resolving must not get overwritten.
    rule("race",source="-100322",target="-100323")
    rule("gone",source="-100344",target="-100345")
    def edit(ref):
        if ref=="-100323":db.write("UPDATE rules SET include='changed' WHERE id='race'")
        if ref=="-100345":db.write("DELETE FROM rules WHERE id='gone'")
    fake.hook=edit
    r=await a.batch("forward","enable",["race","gone"],fake)
    assert r["success"]==0 and r["failed"]==2
    assert "配置已变化" in outcome(r,"race")["message"]
    assert get("rules","race")["include"]=="changed" and not get("rules","race")["enabled"]
    assert not get("rules","gone")
    fake.hook=None

    # Cron and all task config fields are validated without sending. Imported
    # unsafe expressions cannot be enabled by a batch action.
    sched("sched1");sched("sched2")
    sched("badcron",cron="* * * * *");sched("badpeer",target="@Blocked")
    r=await a.batch("schedules","enable",["sched1","sched2","badcron","badpeer"],fake)
    assert (r["success"],r["failed"])==(2,2)
    assert "五分钟" in outcome(r,"badcron")["message"] and SECRET not in str(r)
    assert get("schedules","sched1")["target_title"]=="QA -100234" and not db.settings()["schedule_enabled"]
    assert not get("schedules","badcron")["enabled"]
    assert db.reserve("sched:sched1:slot","schedule")
    n=len(fake.calls)
    r=await a.batch("schedule","delete",["sched1","sched2"],fake)
    assert (r["success"],r["failed"])==(1,1)
    assert get("schedules","sched1") and not get("schedules","sched2")
    assert len(fake.calls)==n

    # A reconnect or a time-zone change during resolution makes the entire
    # pending enable result stale; no previous-account resolution is written.
    sched("stalesession",target="-100456")
    def switch(ref):
        fake.user=object();fake.user_identity={"id":"990"}
    fake.hook=switch
    r=await a.batch("schedule","enable",["stalesession"],fake)
    assert r["failed"]==1 and not get("schedules","stalesession")["enabled"]
    fake.hook=lambda _:os.environ.__setitem__("TZ","UTC" if db.settings()["timezone"]!="UTC" else "Asia/Shanghai")
    sched("staletz",target="-100457")
    r=await a.batch("schedule","enable",["staletz"],fake)
    assert r["failed"]==1 and "时区" in outcome(r,"staletz")["message"]
    assert not get("schedules","staletz")["enabled"]
    fake.hook=None
    fake.user_status="未连接"
    r=await a.batch("schedule","enable",["staletz"],fake)
    assert r["failed"]==1 and not get("schedules","staletz")["enabled"]
    # Disconnect does not prevent local-only pause/delete.
    n=len(fake.calls)
    r=await a.batch("schedule","pause",["sched1","staletz"],fake)
    assert (r["success"],r["skipped"],r["failed"])==(1,1,0) and len(fake.calls)==n
    assert not get("schedules","sched1")["enabled"]
    assert len(db.rows("SELECT * FROM dispatch"))==3

    # All events contain controlled summaries, no task content, credentials,
    # names or raw Telegram errors.
    events=db.rows("SELECT kind,detail,level FROM events")
    assert any(x["kind"]=="forward" and "批量启用配置" in x["detail"] for x in events)
    assert any(x["kind"]=="schedule" and x["level"]=="warning" for x in events)
    assert SECRET not in str(events) and "QA rule" not in str(events)
    assert not db.settings()["forward_enabled"] and not db.settings()["schedule_enabled"]

    # A secondary workspace may have an identical ID; the operations and
    # batch summary are still scoped to the selected workspace DB.
    wid=registry.create("QA second")
    pkg=types.ModuleType("_test_batch_"+wid)
    pkg.__path__=[str(Path(db.__file__).parent)];pkg.__package__=pkg.__name__;pkg.WORKSPACE_ID=wid
    sys.modules[pkg.__name__]=pkg
    second=importlib.import_module(pkg.__name__+".db")
    store=importlib.import_module(pkg.__name__+".automation_store")
    second.init()
    rule("sameid",enabled=1);rule("sameid",enabled=1,dbmod=second)
    r=await store.batch("forward","delete",["sameid"],fake)
    assert r["success"]==1 and not get("rules","sameid",second) and get("rules","sameid")
    assert any("批量删除" in x["detail"] for x in second.rows("SELECT detail FROM events"))
    assert not any(SECRET in x["detail"] for x in second.rows("SELECT detail FROM events"))
    print("PASS automation batch: exact selection, idempotent counts, validation and resolve cache, concurrent edit/reconnect protection, in-flight pause/delete, durable logs, master unchanged, workspace isolation, no sends")

asyncio.run(main())
