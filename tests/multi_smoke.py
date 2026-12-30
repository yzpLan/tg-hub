"""Offline end-to-end workspace isolation, directory migration and restart."""
import asyncio,http.cookiejar,importlib,json,os,subprocess,sys,time,types,urllib.request,urllib.error
from pathlib import Path
from datetime import datetime,timezone
from app import db,archive_store
from app import workspaces as reg

assert not db.DB.exists(),"fresh isolated data required"
base="http://127.0.0.1:8786"
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def request(path,body=None,csrf=None,status=200,raw=False,client=op):
    headers={}
    if body is not None:headers["Content-Type"]="application/json"
    if csrf:headers["X-CSRF-Token"]=csrf
    req=urllib.request.Request(base+path,json.dumps(body).encode() if body is not None else None,headers)
    try:
        with client.open(req,timeout=5) as r:
            assert r.status==status,(path,r.status,status)
            data=r.read()
    except urllib.error.HTTPError as e:
        data=e.read()
        assert e.code==status,(path,e.code,status,data)
    return data if raw else json.loads(data)
def start():
    p=subprocess.Popen([sys.executable,"-m","uvicorn","app.multi:app","--host","127.0.0.1","--port","8786","--no-access-log"],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    for _ in range(80):
        try:request("/healthz");return p
        except OSError:
            if p.poll() is not None:raise RuntimeError(p.stderr.read().decode())
            time.sleep(.2)
    raise RuntimeError("startup timeout")
def stop(p):
    p.terminate();p.wait(timeout=10)
def modules(wid):
    name="_test_"+wid
    pkg=types.ModuleType(name);pkg.__path__=[str(Path(db.__file__).parent)];pkg.__package__=name;pkg.WORKSPACE_ID=wid
    sys.modules[name]=pkg
    return importlib.import_module(name+".db"),importlib.import_module(name+".archive_store")
p=start()
try:
    request("/api/workspaces",status=401)
    csrf=request("/api/login",{"username":"root","password":"admin"})["csrf"]
    assert len(request("/api/workspaces"))==1
    request("/api/workspaces",{"label":"QA二"},status=403)
    wid=request("/api/workspaces",{"label":"QA二"},csrf)["id"]
    path="/w/"+wid+"/api"
    assert len(request("/api/workspaces"))==2
    request(path+"/dashboard",status=401,client=urllib.request.build_opener())
    request("/w/invalid/api/dashboard",status=404)
    request(path+"/settings",{"archive_default_retention":19},csrf)
    assert request("/api/settings")["archive_default_retention"]==19
    request(path+"/settings",{"api_id":222,"api_hash":"b"*32},csrf)
    assert request("/api/settings")["api_id"]==0
    assert request(path+"/settings")["api_id"]==222
    token="456:"+"a"*32
    request("/api/settings",{"bot_token":token},csrf)
    request(path+"/settings",{"bot_token":token},csrf,status=400)
    for prefix,name in (("/api","main"),(path,"second")):
        config={"sources":[{"chat":"-100123","title":name}],"rules":[{"source":"-100123","target":"-100456","name":name}],"schedules":[{"chat_id":"-100123","message":name,"time":"09:30","name":name}]}
        request(prefix+"/config/import/apply",{"content":json.dumps(config)},csrf)
        assert request(prefix+"/sources")[0]["title"]==name
        assert request(prefix+"/rules")[0]["name"]==name
        assert request(prefix+"/schedules")[0]["name"]==name
    dm,am=modules(wid)
    for d,a,msg in ((db,archive_store,"PRIMARY_ONLY"),(dm,am,"SECONDARY_ONLY")):
        a.put("live","","-100123","test",1,datetime.now(timezone.utc),"QA",msg,"texts")
        a.flush(100)
        d.enqueue("user","-100123",1,"files",msg)
        d.log("qa",msg)
        (d.DOWNLOADS/"files"/"existing.txt").write_text(msg)
    for prefix,msg,other in (("/api","PRIMARY_ONLY","SECONDARY_ONLY"),(path,"SECONDARY_ONLY","PRIMARY_ONLY")):
        r=request(prefix+"/messages/search")
        assert r["total"]==1 and r["items"][0]["body"]==msg,r
        exported=request(prefix+"/messages/export?format=txt",raw=True)
        assert msg.encode() in exported and other.encode() not in exported
        assert request(prefix+"/jobs")[0]["name"]==msg
        assert any(x["detail"]==msg for x in request(prefix+"/events")["events"])
        with op.open(base+prefix+"/archive/source-events",timeout=4) as stream:
            assert stream.readline().strip()==b"event: sources"
            assert b"data:" in stream.readline()
    request("/api/workspaces/"+wid+"/rename",{"label":"第二账号"},csrf)
    assert request("/api/workspaces")[1]["label"]=="第二账号"
finally:stop(p)
# Offline migration of preexisting logs and downloads, then launch as on upgrade.
reg.claim_user("main",{"id":"1001","username":"firstuser","name":"First"})
reg.claim_user(wid,{"id":"1002","username":"seconduser","name":"Second"})
for bad,identity in ((wid,{"id":"1001","username":"firstuser"}),("main",{"id":"1003","username":"other"})):
    try:reg.claim_user(bad,identity)
    except reg.WorkspaceError:pass
    else:raise AssertionError("incorrect account accepted")
for d,a in ((db,archive_store),(dm,am)):
    reg.move_storage(d.WORKSPACE_ID,d,a)
    reg.move_storage(d.WORKSPACE_ID,d,a)
    assert (d.DOWNLOADS/"files"/"existing.txt").is_file()
    assert len(list((a.ROOT/"live").rglob("*.txt")))==1
    assert a.refresh_file_presence()==0
assert "firstuser [1001]" in str(archive_store.ROOT) and "seconduser [1002]" in str(am.ROOT)
p=start()
try:
    assert request("/api/session")["csrf"]==csrf
    assert request("/api/workspaces")[1]["user_id"]=="1002"
    assert request("/api/archive/info")["directory"].endswith("firstuser [1001]")
    assert request(path+"/archive/info")["directory"].endswith("seconduser [1002]")
    assert request("/api/messages/search")["total"]==1
    assert request(path+"/messages/search")["total"]==1
    request(path+"/archive/clear-live",{"chat":"-100123"},csrf)
    assert request(path+"/messages/search")["total"]==0
    assert request("/api/messages/search")["total"]==1
    request(path+"/logout",{},csrf)
    request("/api/dashboard",status=401)
    request(path+"/dashboard",status=401)
finally:stop(p)
print("PASS: independent SQLite/archives/downloads/rules/schedules, SSE, exports, shared authentication and settings, duplicate protection, directory migration, restart and cross-workspace deletion isolation")
