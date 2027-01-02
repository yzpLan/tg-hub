"""Offline regression for volatile ordinary writes and authenticated API overlay."""
import importlib,os,sys,types,subprocess
from datetime import datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import patch
import json,threading,time,urllib.request,urllib.error,urllib.parse
from http.cookiejar import CookieJar
import uvicorn
from app import archive_store as a,db,web,log_maintenance as lm
from app import workspaces as registry
assert not db.DB.exists()
db.init()
chat="-1001234000001";now=datetime.now(timezone.utc);gen=(now-timedelta(hours=1)).isoformat()
db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat,"QA source",gen))
def add(mid,body,stamp=None,method="event",sender="Alice",reply=None):
    return a.put("live","",chat,"QA source",mid,stamp or now+timedelta(seconds=mid),sender,body,"texts",
                 require_enabled=True,generation=gen,ingest_method=method,replayable=method=="event",reply_id=reply)
def durable(table):
    with db.conn() as c:return c.execute("SELECT COUNT(*) FROM "+table).fetchone()[0]
def http(path,**kw):
    r=client.get(path,**kw);assert r.status_code==200,(path,r.status_code,r.text);return r.json()
class Response:
    def __init__(self,status,data):self.status_code=status;self.text=data.decode()
    def json(self):return json.loads(self.text)
class Client:
    def __init__(self):
        self.opener=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    def request(self,path,params=None,json=None,headers=None):
        if params:path+="?"+urllib.parse.urlencode(params)
        headers=dict(headers or {})
        if json is not None:headers["Content-Type"]="application/json"
        req=urllib.request.Request("http://127.0.0.1:8786"+path,__import__("json").dumps(json).encode() if json is not None else None,headers)
        try:
            with self.opener.open(req,timeout=10) as r:return Response(r.status,r.read())
        except urllib.error.HTTPError as e:return Response(e.code,e.read())
    get=request;post=request
server=uvicorn.Server(uvicorn.Config(web.app,host="127.0.0.1",port=8786,access_log=False,log_level="warning",lifespan="off"))
worker=threading.Thread(target=server.run,daemon=True);worker.start()
for _ in range(100):
    if server.started:break
    time.sleep(.05)
else:raise AssertionError("server startup")
client=Client()
assert client.get("/api/messages/search").status_code==401
r=client.post("/api/login",json={"username":"root","password":"qa-test-admin"});assert r.status_code==200,r.text
csrf={"X-CSRF-Token":r.json()["csrf"],"Origin":"http://127.0.0.1:8786"}
with db.runtime_wal():
    assert add(1,"persisted alpha")
    assert durable("archive_records")==0
    db.flush_pending()
    assert durable("archive_records")==1
    assert add(2,"buffered alpha",sender="Bob")
    assert add(3,"buffered beta",reply=2)
    assert a.find_reply("live","",chat,2)==("Bob","buffered alpha")
    db.log("archive","ordinary巡检成功",replayable=True)
    assert durable("archive_records")==1 and durable("events")==0
    assert len(db.pending_records)==2 and len(db.pending_events)==1
    assert http("/api/messages/search",params={"limit":2})["total"]==3
    assert [i["mid"] for i in http("/api/messages/search",params={"limit":2})["items"]]==[3,2]
    assert [i["mid"] for i in http("/api/messages/search",params={"limit":2,"offset":2})["items"]]==[1]
    assert [i["mid"] for i in http("/api/messages/search",params={"sort":"asc","q":"alpha"})["items"]]==[1,2]
    assert http("/api/messages/search",params={"sender":"Bob"})["total"]==1
    assert http("/api/messages/search",params={"start":"2000-01-01","end":"2000-01-02"})["total"]==0
    assert any(x["sender"]=="Bob" and x["n"]==1 for x in http("/api/messages/senders"))
    assert len(http("/api/archive/sources"))==1
    state=http("/api/archive/source-state")
    assert state["sources"][0]["live_count"]==3 and state["meta"]["pending_messages"]>=1
    assert http("/api/dashboard")["stats"]["messages"]==3
    assert http("/api/logs",params={"kind":"system","status":"info","page_size":2})["total"]==1
    assert http("/api/logs",params={"tab":"system","module":"archive"})["total"]==1
    assert len(http("/api/events")["events"])==1
    assert http("/api/maintenance")["visible_logs"]==1
    exported=client.get("/api/messages/export",params={"format":"txt"})
    assert exported.status_code==200 and "buffered alpha" in exported.text
    # Clear cursor is durable, not deletion. Existing pending IDs never
    # reappear after later commits, and new queued IDs stay identical.
    cur=http("/api/logs/cursor")
    assert durable("archive_records")==3 and durable("events")==1
    def live():return http("/api/logs",params={"kind":"all","live":"true","event_after":cur["event"],"dispatch_after":cur["dispatch"]})
    assert live()["total"]==0
    assert add(4,"new message")
    db.log("archive","new inspection",replayable=True)
    seen=live();assert seen["total"]==1
    ids={x["id"] for x in seen["items"]}
    db.flush_pending()
    assert {x["id"] for x in live()["items"]}==ids
    assert db.rows("SELECT count(*) n FROM events")[0]["n"]==2
    # A pending record and manual history of same message deduplicate in
    # merged page. Manual history is immediate and does not fake new events.
    job=a.create_task(chat,"QA source","","2000-01-01","2099-01-01",100)
    assert a.put("history",job["id"],chat,"QA source",4,now+timedelta(seconds=4),"Alice","manual","texts")
    assert http("/api/messages/search")["total"]==4
    assert http("/api/messages/search",params={"scope":"history","task":job["id"]})["total"]==1
    assert add(5,"to edit")
    assert not add(5,"edited",method="edit")
    assert durable("archive_records")==6
    assert http("/api/messages/search",params={"q":"edited"})["total"]==1
    assert add(6,"to remove")
    assert a.delete_live_message(chat,6)==1
    assert http("/api/messages/search",params={"q":"to remove"})["total"]==0
    assert add(7,"to clear")
    cleared=client.post("/api/archive/clear-live",headers=csrf,json={"chat":chat})
    assert cleared.status_code==200,cleared.text
    assert cleared.json()["deleted_records"]==6
    assert http("/api/messages/search",params={"scope":"live"})["total"]==0
    assert add(7,"duplicate suppressed") is False
    # Critical state stays FULL and independent from ordinary queued rows.
    assert add(8,"normal pending")
    before=durable("archive_records")
    assert db.reserve("sched:qa:1","schedule");db.finish("sched:qa:1","sent")
    assert durable("archive_records")==before
    assert db.rows("SELECT status FROM dispatch WHERE key='sched:qa:1'")[0]["status"]=="sent"
    with db.conn() as c:assert c.execute("PRAGMA synchronous").fetchone()[0]==2
    db.log("archive","urgent","warning")
    assert durable("archive_records")==before+1
    assert db.rows("SELECT level FROM events ORDER BY id DESC LIMIT 1")[0]["level"]=="warning"
    # Error leaves volatile rows intact and enforces bounded queue; retry
    # commits exactly once when the fault disappears.
    assert add(9,"retry normal")
    saved=list(db.pending_records)
    with patch.object(a,"commit_buffer",side_effect=OSError("synthetic disk failure")):
        try:db.flush_pending()
        except OSError:pass
        else:raise AssertionError("failed flush silently succeeded")
        assert list(db.pending_records)==saved
        assert http("/api/messages/search",params={"q":"retry normal"})["total"]==1
        with patch.object(db,"BATCH_MAX",len(db.pending_records)+len(db.pending_events)+1):
            try:add(10,"must not grow")
            except OSError:pass
            else:raise AssertionError("failed full buffer allowed growth")
            assert list(db.pending_records)==saved
    assert db.flush_pending()==1
    assert add(11,"shutdown")
    assert durable("archive_records")==before+2
assert not db.pending_records and not db.pending_events
assert durable("archive_records")==before+3
# Abrupt process exit is explicitly allowed to lose ordinary buffered rows,
# while an independent FULL dispatch write remains committed.
code="""
from app import db,archive_store as a
from datetime import datetime,timezone
import os
with db.runtime_wal():
 assert a.put('live','','%s','QA source',12,datetime.now(timezone.utc),'Alice','volatile crash','texts',require_enabled=True,generation=%r,ingest_method='event',replayable=True)
 assert db.reserve('sched:crash:1','schedule')
 os._exit(0)
"""%(chat,gen)
subprocess.run([sys.executable,"-c",code],check=True)
assert not a.has_live(chat,12)
assert db.rows("SELECT status FROM dispatch WHERE key='sched:crash:1'")[0]["status"]=="sending"
# Workspace-scoped modules own distinct queues and SQLite tables.
wid=registry.create("QA alternate")
pkgname="_batch_test_"+wid
pkg=types.ModuleType(pkgname);pkg.__path__=[str(Path(db.__file__).parent)];pkg.__package__=pkgname;pkg.WORKSPACE_ID=wid;sys.modules[pkgname]=pkg
other=importlib.import_module(pkgname+".db")
other_a=importlib.import_module(pkgname+".archive_store")
other.init()
with db.runtime_wal(),other.runtime_wal():
    assert add(13,"main only")
    other.log("archive","other only",replayable=True)
    assert not other_a.has_live(chat,13) and a.has_live(chat,13)
    assert len(other.pending_events)==1 and len(db.pending_events)==0
    assert not any(x["detail"]=="other only" for x in db.rows("SELECT * FROM events"))
    assert other.flush_pending()==1 and db.pending_records
    assert db.flush_pending()==1
server.should_exit=True;worker.join(10)
assert not worker.is_alive()
print("PASS ordinary batching: authenticated realtime search/filter/sort/pagination/count/export/log cursor, edits, deletes, retry bound, FULL critical result, graceful/abrupt exit and workspace isolation")
