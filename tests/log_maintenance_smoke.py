"""Offline unified logs/maintenance regression. No account sessions or network."""
import importlib
import os
import sys
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import db, log_maintenance as lm, automation_store, workspaces as registry

assert not db.DB.exists(), "fresh isolated data required"
root = db.DOWNLOADS
db.init()
with db.conn() as c:
    lm.init(c)
db.save_settings({"timezone": "Asia/Shanghai"})
now = datetime.now(timezone.utc)
old = (now - timedelta(days=45)).isoformat()
recent = (now - timedelta(hours=1)).isoformat()
older = "2020-12-30T15:59:59+00:00"
boundary = "2020-12-30T16:00:00+00:00"
end_boundary = "2020-12-31T16:00:00+00:00"


def event(kind, detail, level="info", at=recent):
    db.write("INSERT INTO events(date,level,kind,detail) VALUES(?,?,?,?)", (at, level, kind, detail))


def dispatch(key, kind, status="sent", at=recent, error=""):
    db.write("INSERT INTO dispatch(key,kind,created,status,error) VALUES(?,?,?,?,?)", (key, kind, at, status, error))


db.write("INSERT INTO rules(id,name,source,target,include,exclude,prefix,enabled,source_title,target_title) VALUES(?,?,?,?,?,?,?,?,?,?)",
         ("forward1", "当前转发", "-10011", "-10022", "", "", "", 1, "当前来源", "当前目标"))
db.write("INSERT INTO schedules(id,name,target,message,cron,enabled,target_title) VALUES(?,?,?,?,?,?,?)",
         ("schedule1", "当前签到", "-10033", "/secret-marker", "0 9 * * *", 1, "当前签到群"))
db.write("INSERT INTO rules(id,name,source,target,include,exclude,prefix,enabled) VALUES(?,?,?,?,?,?,?,?)",
         ("legacy", "历史无快照", "-10011", "-10022", "", "", "", 1))
db.write("INSERT INTO sources(chat,title) VALUES(?,?)", ("-10011", "来源名称"))
db.write("INSERT INTO sources(chat,title) VALUES(?,?)", ("-10022", "目标名称"))
dispatch("fwd:forward1:-10011:1", "forward")
lm.dispatch_snapshot("fwd:forward1:-10011:1", "forward", task_id="forward1", name="执行时名称",
                     source="-100111", source_title="执行时来源", target="-100222", target_title="执行时目标")
lm.dispatch_snapshot("fwd:forward1:-10011:1", "forward", task_id="forward1", name="不得覆盖")
dispatch("fwd:legacy:-10011:2", "forward")
dispatch("fwd:deleted:-10011:3", "forward", "uncertain", error="Timeout")
lm.dispatch_snapshot("fwd:deleted:-10011:3", "forward", task_id="deleted", name="已删规则名称", target="-100777")
dispatch("sched:schedule1:2026-12-31T09:00:00+08:00", "schedule")
lm.dispatch_snapshot("sched:schedule1:2026-12-31T09:00:00+08:00", "schedule", task_id="schedule1",
                     name="旧签到名称", target="-100333", target_title="历史签到群")
event("forward", "转发任务完成")                  # legacy duplicate, not visible
event("forward", "转发未确认：Timeout", "warning")  # legacy duplicate, not visible
event("forward", "规则异常：ValueError", "warning") # unique operational event
event("schedule", "定时任务发送成功")             # legacy duplicate, not visible
event("schedule", "调度异常：CronError", "warning")
event("archive", "历史同步成功")
event("account", "连接失败", "error", old)

result = lm.event_page(tab="forward")
assert result["total"] == 4, result
assert result["page_size"] == 50
assert result["tasks"] and {x["id"] for x in result["tasks"]} >= {"legacy", "deleted", "forward1"}
items = {r["task_id"]: r for r in result["items"] if r["task_id"]}
assert items["forward1"]["name"] == "执行时名称"
assert items["forward1"]["target"] == "-100222" and items["forward1"]["source_title"] == "执行时来源"
assert items["legacy"]["name"] == "历史无快照" and items["legacy"]["source_title"] == "来源名称"
assert items["deleted"]["name"] == "已删规则名称" and "Timeout" in items["deleted"]["detail"]
assert {x["id"]: x["name"] for x in result["tasks"]}["forward1"] == "当前转发"
assert lm.event_page("forward", status="sent", task="forward1")["total"] == 1
assert lm.event_page("forward", status="warning")["total"] == 1
assert lm.event_page("schedule")["total"] == 2
assert "/secret-marker" not in str(lm.event_page("schedule"))
assert lm.event_page("schedule", task="schedule1")["items"][0]["name"] == "旧签到名称"
assert lm.event_page("system")["total"] == 2
assert set(lm.event_page("system")["modules"])=={"archive","account"}
assert lm.event_page("system",module="account",status="error")["total"]==1
assert lm.event_page("system",module="archive",status="error")["total"]==0
try:lm.event_page("forward",module="account")
except ValueError:pass
else:raise AssertionError("invalid module filter accepted")
db.write("DELETE FROM rules WHERE id='forward1'")
assert lm.event_page("forward", task="forward1")["items"][0]["name"] == "执行时名称"
assert {x["id"] for x in lm.event_page("forward")["tasks"]} >= {"forward1", "deleted", "legacy"}

# Local calendar dates use the configured Asia/Shanghai timezone and include
# the end date until its next local midnight.
event("archive", "before", at=older)
event("archive", "first", at=boundary)
event("archive", "after", at=end_boundary)
r = lm.event_page("system", start="2020-12-31", end="2020-12-31")
assert [x["detail"] for x in r["items"]] == ["first"], r
for i in range(60):
    event("download", "pagination-" + str(i))
all_system = lm.event_page("system")
assert all_system["total"] == 65 and len(all_system["items"]) == 50 and all_system["pages"] == 2
tail = lm.event_page("system", page=999)
assert tail["page"] == 2 and len(tail["items"]) == 15
assert lm.event_page("system", status="error")["total"] == 1
# New combined list sorts and paginates globally, not 50 rows per partition.
unified = lm.unified_page()
assert unified["total"] == 71 and len(unified["items"]) == 50 and unified["pages"] == 2, unified
assert unified == lm.unified_page("all")
assert unified["items"] == sorted(unified["items"], key=lambda r:(r["date"],r["id"]), reverse=True)
assert lm.unified_page(page=2)["total"] == 71 and len(lm.unified_page(page=2)["items"]) == 21
assert lm.unified_page("system")["total"] == 5
assert lm.unified_page("download")["total"] == 60
assert lm.unified_page("account",status="error")["total"] == 1
assert lm.unified_page("forward",status="warning")["total"] == 2
assert lm.unified_page("forward",status="info")["total"] == 2
assert lm.unified_page(status="warning")["total"] == 3
assert lm.unified_page("forward",status="sent",task="forward1")["items"][0]["level"] == "info"
assert lm.unified_page("forward",status="uncertain")["items"][0]["level"] == "warning"
assert lm.unified_page("all",task="forward1")["total"] == 1
assert lm.unified_page(start="2020-12-31",end="2020-12-31")["items"][0]["detail"] == "first"
assert "account" in unified["modules"] and "download" in unified["modules"]
for params in ({"kind":"bad query"}, {"kind":"system","task":"forward1"}, {"status":"bad"}, {"start":"2025-99-01"}):
    try:lm.unified_page(**params)
    except ValueError:pass
    else:raise AssertionError("invalid unified filter accepted")
for params in ({"tab": "bad"}, {"start":"2027-01-02", "end":"2027-01-01"}, {"start":"2027-99-99"}, {"status":"unknown"}):
    try:
        lm.event_page(**params)
    except ValueError:
        pass
    else:
        raise AssertionError("invalid filter accepted")

# Retention never alters dispatch key, created/status/error, even after
# metadata is hidden and a task's most recent autoLast row predates cutoff.
dispatch("fwd:legacy:-10011:5", "forward", at=old)
lm.dispatch_snapshot("fwd:legacy:-10011:5", "forward", task_id="legacy", name="旧规则")
dispatch("sched:old-only:2025-01-01", "schedule", "uncertain", at=old, error="Timeout")
dispatch("sched:inflight:2025-01-01", "schedule", "sending", at=old)
lm.dispatch_snapshot("sched:inflight:2025-01-01", "schedule", task_id="inflight", name="运行中")
event("forward", "old operational", at=old)
before = db.rows("SELECT * FROM dispatch ORDER BY key")
assert lm.maintenance(0, cleanup=False)["logs"]["total"] == 0
# Explicit old 365-day setting must still prune only the older visible types.
default_prune = lm.maintenance(365, cleanup=False)
assert default_prune["logs"] == {"system":3,"forward":0,"schedule":0,"total":3},default_prune
assert lm.event_page("system",status="error")["total"] == 1
old_last = automation_store.dispatch_meta("schedule", "old-only")
result = lm.maintenance(cleanup=False)
assert result["logs"]["forward"] == 2 and result["logs"]["schedule"] == 1 and result["logs"]["system"] == 1, result
assert db.rows("SELECT * FROM dispatch ORDER BY key") == before
assert automation_store.dispatch_meta("schedule", "old-only") == old_last
assert not db.reserve("sched:old-only:2025-01-01", "schedule")
assert lm.event_page("schedule", status="sending")["total"] == 1
assert not lm.event_page("schedule", task="old-only")["items"]
assert not lm.event_page("forward", task="legacy", start="2001-01-01", end="2001-01-01")["items"]
assert lm.event_page("system", status="error")["total"] == 0  # all visible types now auto-pruned
db.finish("sched:inflight:2025-01-01", "sent")
assert lm.event_page("schedule", task="inflight")["items"][0]["status"]=="sent"
lm.maintenance(30, cleanup=False)
assert db.rows("SELECT key FROM dispatch_log_meta WHERE task_id='inflight'")
before = db.rows("SELECT * FROM dispatch ORDER BY key")
assert lm.prune_logs("forward", 0)["forward"] == 4
assert lm.event_page("forward")["total"] == 0 and lm.event_page("schedule")["total"] == 3
assert db.rows("SELECT * FROM dispatch ORDER BY key") == before
assert lm.prune_logs("system", 0)["system"] == 61 and lm.event_page("system")["total"] == 0
event("archive","module to clear",at=datetime.now(timezone.utc).isoformat())
event("account","other module",at=datetime.now(timezone.utc).isoformat())
module_prune = lm.prune_logs("archive",0)
assert module_prune["archive"] == 1 and module_prune["total"] == 1
assert lm.unified_page("archive")["total"] == 0 and lm.unified_page("account")["total"] == 1
assert lm.prune_logs("system",0)["system"] == 1

new_key = "fwd:legacy:-10011:99"
assert db.reserve(new_key, "forward")
lm.dispatch_snapshot(new_key, "forward", task_id="legacy", name="new")
db.finish(new_key, "sent")
assert lm.event_page("forward")["total"] == 1

# Storage cleanup only removes old, orphaned, regular application partials.
# Protect all job IDs regardless of state, including complete/failed/cancelled.
def makepart(jid, aged=True, parent=root/"files"):
    p = parent / (".tg-" + jid + ".part")
    p.write_bytes(b"test-data")
    if aged:
        stamp = time.time() - 90000
        os.utime(p, (stamp, stamp))
    return p

orphan = makepart("a" * 24)
fresh = makepart("b" * 24, False)
protected = [fresh]
for i, status in enumerate(("queued","running","finalizing","paused","complete","failed","cancelled")):
    j = db.enqueue("user", "-100111", i + 1, "files")
    db.set_job(j["id"], status=status)
    protected.append(makepart(j["id"]))
busy = makepart("c"*24)
unrelated = root/"files"/".other.part"
unrelated.write_bytes(b"do not delete")
saved = root/"files"/"real-file.apk"
saved.write_bytes(b"saved")
target = root/"files"/"hard-target"
target.write_bytes(b"protected")
stamp = time.time() - 90000
os.utime(target, (stamp, stamp))
hard = root/"files"/(".tg-"+"d"*24+".part")
os.link(target, hard)
symlink = root/"files"/(".tg-"+"e"*24+".part")
symlink.symlink_to(saved)
os.utime(symlink, (stamp, stamp), follow_symlinks=False)
db.write("INSERT INTO sessions(token,csrf,expires) VALUES(?,?,?)", ("qa-session", "qa-csrf", time.time()+1000))
archives = Path(os.environ["TG_HUB_ARCHIVES"])
archive_file = archives/"keep.part"
archive_file.parent.mkdir(exist_ok=True, parents=True)
archive_file.write_bytes(b"archive")
summary=lm.maintenance_summary()
assert summary["temp_files"]==2 and summary["temp_bytes"]==18,summary
assert summary["system_logs"]==0 and summary["forward_logs"]==1 and summary["schedule_logs"]==3
r=lm.cleanup_orphans(busy="c"*24)
assert r["temp_files"]==1 and r["temp_bytes"]==9 and not orphan.exists(),r
assert busy.exists() and all(x.exists() for x in protected)
assert unrelated.exists() and saved.read_bytes()==b"saved" and target.exists() and hard.exists() and symlink.is_symlink()
assert archive_file.read_bytes()==b"archive" and db.rows("SELECT token FROM sessions WHERE token='qa-session'")

# Independent workspaces use their own imported db module and log cutoffs.
wid=registry.create("log maintenance QA")
pkgname="_log_qa_"+wid
pkg=types.ModuleType(pkgname);pkg.__path__=[str(Path(db.__file__).parent)];pkg.__package__=pkgname;pkg.WORKSPACE_ID=wid
sys.modules[pkgname]=pkg
otherdb=importlib.import_module(pkgname+".db")
otherlm=importlib.import_module(pkgname+".log_maintenance")
otherdb.init()
with otherdb.conn() as c:otherlm.init(c)
otherdb.log("account","secondary only")
assert otherlm.event_page("system")["total"]==1 and lm.event_page("system")["total"]==0
otherlm.prune_logs("all",0)
assert lm.event_page("forward")["total"]==1
assert not otherlm.event_page("system")["items"]
print("PASS: unified log stream, module/severity filters, 30-day default and 365-day explicit retention, legacy log tabs, historical snapshots and fallback names, deduplicated execution events, timezone date filters, 50-row server pagination, non-destructive retention, permanent dispatch keys, safe orphan cleanup, workspace isolation")
