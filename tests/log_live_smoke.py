"""Real-time console cursor is a per-view read-only boundary, never retention."""
import asyncio
from app import db,log_maintenance as lm,web
from app.engine import UserError
assert not db.DB.exists()
db.init()
for kind in ("account","archive","maintenance","workspace","config","download","forward","schedule"):
    db.log(kind,"old "+kind)
assert lm.unified_page("system")["total"]==5
assert lm.unified_page("download")["total"]==1
assert lm.unified_page("forward")["total"]==1
assert lm.unified_page("schedule")["total"]==1
assert db.reserve("fwd:old:1","forward")
lm.dispatch_snapshot("fwd:old:1","forward",task_id="old",name="running")
assert db.reserve("sched:old:1","schedule")
db.finish("sched:old:1","sent")
before=db.rows("SELECT * FROM events ORDER BY id")
dispatch_before=db.rows("SELECT * FROM dispatch ORDER BY key")
cursor=lm.live_cursor()
def live(kind="",c=cursor):
    return lm.unified_page(kind,live=True,event_after=c["event"],dispatch_after=c["dispatch"])
assert live()["total"]==0
assert db.rows("SELECT * FROM events ORDER BY id")==before
assert db.rows("SELECT * FROM dispatch ORDER BY key")==dispatch_before
assert lm.unified_page()["total"]==10
# Changes after the boundary include both newly inserted events (even if
# their timestamp was backdated) and an already-running dispatch completing.
db.write("INSERT INTO events(date,level,kind,detail) VALUES(?,?,?,?)",("2025-01-01T00:00:00+00:00","warning","download","new backdated download"))
db.log("archive","new system")
db.finish("fwd:old:1","sent")
assert db.reserve("sched:new:1","schedule")
assert live()["total"]==4
assert live("system")["total"]==1 and live("download")["total"]==1
assert live("forward")["items"][0]["status"]=="sent"
assert live("schedule")["items"][0]["status"]=="sending"
assert lm.unified_page()["total"]==13
# A second clear suppresses all currently visible entries, but another view
# and the complete retained history continue to see them.
cursor2=lm.live_cursor()
assert live(c=cursor2)["total"]==0
assert live()["total"]==4
assert lm.unified_page()["total"]==13
db.finish("sched:new:1","sent")
assert live(c=cursor2)["total"]==1 and live(c=cursor2)["items"][0]["status"]=="sent"
# Latest 100 before first clear, full historical pagination independently.
for i in range(110):db.log("download",f"new {i}")
assert lm.unified_page("download",live=True)["total"]==100
assert lm.unified_page("download")["total"]==112
assert live("download")["total"]==111
for kw in ({"live":True,"event_after":0},{"live":True,"event_after":-1,"dispatch_after":0},{"event_after":0,"dispatch_after":0}):
    try:lm.unified_page(**kw)
    except ValueError:pass
    else:raise AssertionError("invalid cursor accepted")
async def check():
    cur=await web.logs_cursor()
    assert cur==lm.live_cursor()
    assert (await web.logs_page(kind="all",live=True,event_after=cur["event"],dispatch_after=cur["dispatch"]))["total"]==0
    try:await web.log_prune(web.LogPrune(tab="all",days=0))
    except UserError:pass
    else:raise AssertionError("stale UI may erase history")
    assert (await web.logs_page(kind="all"))["total"]==123
asyncio.run(check())
print("PASS five groups, non-destructive clear boundary, new events and dispatch completion, independent history, stale deletion route blocked")
