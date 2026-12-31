"""Isolated event logs, independent dashboard activity and admin cleanup contracts."""
import json, os, sqlite3, subprocess, sys, time, urllib.request, urllib.error, http.cookiejar
from datetime import datetime,timedelta,timezone
from time import monotonic
from app import db,archive_store as store,log_maintenance as lm
from app.engine import Engine
assert not db.DB.exists()
db.init()
chat="-100123";title="QA source";stamp=datetime.now(timezone.utc);gen=(stamp-timedelta(seconds=5)).isoformat()
db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,30)",(chat,title,gen))
body="SYNTHETIC_PRIVATE_MESSAGE_BODY"
def put(mid,content,method="event",when=stamp):
    return store.put("live","",chat,title,mid,when,"fake sender",content,"texts",require_enabled=True,generation=gen,ingest_method=method,started_at=monotonic())
assert put(1,body) is True
assert put(1,body) is False
assert put(1,body+" edit","edit") is False
assert put(2,body,"catchup") is True
rows=db.rows("SELECT detail FROM events WHERE kind='archive' ORDER BY id")
assert len(rows)==2 and "实时归档成功" in rows[0]["detail"] and "消息 #1" in rows[0]["detail"] and "本地处理" in rows[0]["detail"]
assert "编辑已同步" in rows[1]["detail"] and body not in str(rows)
assert not lm.recent_activity()  # normal per-message rows are not dashboard activity
db.log("account","QA connection changed")
db.log("archive","QA warning","warning")
assert len(lm.recent_activity())==2
before=db.rows("SELECT * FROM events ORDER BY id")
assert lm.clear_recent_activity()==2
assert not lm.recent_activity() and db.rows("SELECT * FROM events ORDER BY id")[:len(before)]==before
db.init()
assert not lm.recent_activity() # never re-seed after physical clear
db.log("system","QA new activity")
assert len(lm.recent_activity())==1
e=Engine();e.user_status="已连接";e.log_connection_transitions()
before_n=len(db.rows("SELECT * FROM events"))
e.log_connection_transitions();assert len(db.rows("SELECT * FROM events"))==before_n
e.user_status="连接异常：ConnectionError";e.log_connection_transitions()
assert len(db.rows("SELECT * FROM events"))==before_n+1

task=store.create_task(chat,title,"","2026-12-31","2026-12-31",100)
assert store.put("history",task["id"],chat,title,8,stamp,"fake",body,"texts")
store.update_task(task["id"],store.STAT_DEFAULT,"complete")
assert store.flush(100)>0
assert list(store.ROOT.rglob("*.txt"))
# File download is unrelated to local archive cleanup.
file=db.DOWNLOADS/"files"/"keep.txt";file.write_text("do not remove")
j=db.enqueue("user",chat,777,"files","keep.txt",12)
db.set_job(j["id"],status="complete",path="files/keep.txt",bytes=12,total=12)
admin=os.environ["TG_HUB_ADMIN_PASSWORD"]
proc=subprocess.Popen([sys.executable,"-m","uvicorn","app.multi:app","--host","127.0.0.1","--port","8786","--no-access-log"],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
client=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def req(path,body=None,csrf="",code=200):
    h={}
    if body is not None:h["Content-Type"]="application/json"
    if csrf:h["X-CSRF-Token"]=csrf
    r=urllib.request.Request("http://127.0.0.1:8786"+path,json.dumps(body).encode() if body is not None else None,headers=h)
    try:
        with client.open(r,timeout=15) as a:
            assert a.status==code
            return json.loads(a.read())
    except urllib.error.HTTPError as exc:
        assert exc.code==code,(path,exc.code,code)
        return json.loads(exc.read())
try:
    for _ in range(60):
        try:req("/healthz");break
        except Exception:
            if proc.poll() is not None:raise RuntimeError(proc.stderr.read().decode())
            time.sleep(.2)
    else:raise RuntimeError("server startup failed")
    payload={"password":admin,"confirm":True}
    req("/api/settings/clear-messages",payload,code=401)
    csrf=req("/api/login",{"username":"root","password":admin})["csrf"]
    req("/api/settings/clear-messages",payload,code=403)
    req("/api/settings/clear-messages",{"password":admin,"confirm":False},csrf,400)
    req("/api/settings/clear-messages",{"password":"wrong","confirm":True},csrf,403)
    assert req("/api/settings/clear-summary")["messages"]==3
    other=req("/api/workspaces",{"label":"isolated QA"},csrf)["id"]
    otherdb=db.DATA/"accounts"/other/"hub.sqlite3"
    with sqlite3.connect(otherdb) as c:
        c.execute("INSERT INTO events(date,level,kind,detail) VALUES(?,?,?,?)",(db.utcnow(),"info","system","QA other activity"))
        c.commit()
    # Dashboard clear only purges copies, never runtime events or other workspace.
    events_before=db.rows("SELECT COUNT(*) n FROM events")[0]["n"]
    assert req("/api/dashboard/activity/clear",{},csrf)["cleared"]>0
    assert not lm.recent_activity()
    assert db.rows("SELECT COUNT(*) n FROM events")[0]["n"]>=events_before
    with sqlite3.connect(otherdb) as c:assert c.execute("SELECT COUNT(*) FROM recent_activity").fetchone()[0]>0
    busy=store.create_task(chat,title,"","2026-12-31","2026-12-31",100)
    req("/api/settings/clear-messages",payload,csrf,400)
    store.update_task(busy["id"],store.STAT_DEFAULT,"complete")
    r=req("/api/settings/clear-messages",payload,csrf)
    assert r["messages"]==3 and r["tasks"]==2
    for _ in range(60):
        if not store.pending():break
        time.sleep(.1)
    assert not store.pending() and not list(store.ROOT.rglob("*.txt"))
    assert not db.rows("SELECT * FROM archive_records") and not db.rows("SELECT * FROM archive_tasks")
    assert db.rows("SELECT enabled FROM sources")==[{"enabled":1}] and file.is_file() and db.rows("SELECT id FROM jobs")==[{"id":j["id"]}]
    assert put(1,body) is None # old generation cannot reappear
    new_gen=db.rows("SELECT archive_started_at FROM sources")[0]["archive_started_at"]
    assert store.put("live","",chat,title,99,datetime.now(timezone.utc),"fake","new","texts",require_enabled=True,generation=new_gen,ingest_method="event")
    assert db.reserve("sched:qa:1","schedule");db.finish("sched:qa:1","sent")
    count=req("/api/settings/clear-logs",payload,csrf)["total"]
    assert count>0 and db.rows("SELECT key FROM dispatch")==[{"key":"sched:qa:1"}]
    events=db.rows("SELECT detail FROM events")
    assert all("QA connection changed" not in r["detail"] and body not in r["detail"] for r in events)
    assert any("清空本机运行日志" in r["detail"] for r in events)
    assert db.rows("SELECT COUNT(*) n FROM archive_records")[0]["n"]==1 and file.is_file()
    assert lm.recent_activity() # independent copy store preserved
    with sqlite3.connect(otherdb) as c:assert c.execute("SELECT COUNT(*) FROM events WHERE detail='QA other activity'").fetchone()[0]==1
    print("PASS detailed message metadata, connection transitions, independent activity deletion, authenticated archive+log clear, real projected file cleanup, new-message continuity, isolated other workspace")
finally:
    proc.terminate();proc.wait(timeout=10)
