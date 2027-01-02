"""Real offline HTTP MCP request rate, workspace/key isolation and migration."""
import asyncio,concurrent.futures,http.cookiejar,json,sqlite3,threading,time,urllib.error,urllib.request
from pathlib import Path
import uvicorn
from app import db,multi,mcp_service,mcp_store,mcp_tools

# A pre-1.1.5 service table migrates without changing enabled or key policy.
with sqlite3.connect(":memory:") as old:
    old.row_factory=sqlite3.Row
    old.execute("CREATE TABLE workspaces(id TEXT PRIMARY KEY,state TEXT)")
    old.execute("INSERT INTO workspaces VALUES('legacy','active')")
    old.execute("CREATE TABLE mcp_services(workspace TEXT PRIMARY KEY,enabled INTEGER NOT NULL)")
    old.execute("INSERT INTO mcp_services VALUES('legacy',1)")
    mcp_store.init(old)
    row=old.execute("SELECT enabled,requests_per_minute,rate_revision FROM mcp_services WHERE workspace='legacy'").fetchone()
    assert tuple(row)==(1,0,0)
    mcp_store.init(old)
    assert tuple(old.execute("SELECT enabled,requests_per_minute,rate_revision FROM mcp_services WHERE workspace='legacy'").fetchone())==(1,0,0)

assert not db.DB.exists()
server=uvicorn.Server(uvicorn.Config(multi.app,host="127.0.0.1",port=8798,log_level="warning",access_log=False))
thread=threading.Thread(target=server.run,daemon=True);thread.start()
base="http://127.0.0.1:8798"
browser=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
csrf=""
def req(path,body=None,code=200,token=None,*,csrf_header=True,anonymous=False):
    headers={"Accept":"application/json, text/event-stream"}
    if csrf and csrf_header:headers["X-CSRF-Token"]=csrf
    if token:headers["Authorization"]="Bearer "+token
    if body is not None:headers["Content-Type"]="application/json"
    r=urllib.request.Request(base+path,json.dumps(body).encode() if body is not None else None,headers)
    opener=urllib.request.build_opener() if anonymous else browser
    try:
        with opener.open(r,timeout=12) as x:
            assert x.status==code,(path,x.status,code)
            raw=x.read();return (json.loads(raw) if raw else None,x.headers)
    except urllib.error.HTTPError as e:
        assert e.code==code,(path,e.code,code)
        raw=e.read();return (json.loads(raw) if raw else None,e.headers)
def api(path,body=None,code=200,**kw):return req(path,body,code,**kw)[0]
def rpc(token,method="ping",params=None,code=200):
    return req("/mcp",{"jsonrpc":"2.0","id":1,"method":method,"params":params or {}},code,token=token,anonymous=True)[0:2]
def read(token):
    result=rpc(token,"tools/call",{"name":"archive_search","arguments":{}})[0]["result"]
    assert not result.get("isError") and result["structuredContent"]["total"]==0
def limited(token):
    body,header=rpc(token,code=429)
    assert body["detail"]=="Rate limit" and 1<=int(header["Retry-After"])<=60

try:
    for _ in range(80):
        try:api("/healthz");break
        except OSError:time.sleep(.1)
    else:raise AssertionError("server unavailable")
    csrf=api("/api/login",{"username":"root","password":"qa-test-admin"})["csrf"]
    assert api("/api/mcp/settings")=={"enabled":False,"requests_per_minute":0,"keys":[]}
    api("/api/mcp/settings",{"enabled":True})
    a=api("/api/mcp/keys",{"name":"qa-a","role":"read"})
    b=api("/api/mcp/keys",{"name":"qa-b","role":"read"})
    wid=api("/api/workspaces",{"label":"rate isolated"})["id"];prefix="/w/"+wid
    api(prefix+"/api/mcp/settings",{"enabled":True})
    other=api(prefix+"/api/mcp/keys",{"name":"qa-other","role":"read"})
    assert api(prefix+"/api/mcp/settings")["requests_per_minute"]==0
    token=a["token"]
    wal=Path(str(db.DB)+"-wal");before=wal.stat().st_size if wal.exists() else 0
    for _ in range(65):read(token)
    assert not mcp_service.HTTP_WINDOWS
    assert (wal.stat().st_size if wal.exists() else 0)==before
    assert api("/api/mcp/settings",{"requests_per_minute":2},csrf_header=False,code=403)
    api("/api/mcp/settings",{"requests_per_minute":2},anonymous=True,code=401)
    for bad in (-1,6001,True,1.5,"60",None):
        api("/api/mcp/settings",{"requests_per_minute":bad},code=422)
    api("/api/mcp/settings",{},code=422)
    api("/api/mcp/settings",{"enabled":None},code=422)
    api("/api/mcp/settings",{"extra":1},code=422)
    assert api("/api/mcp/settings")["requests_per_minute"]==0
    # Existing keys keep their authorization revision and immediately use a new rate.
    revision=mcp_store.authenticate(token)["revision"]
    assert api("/api/mcp/settings",{"requests_per_minute":2})=={"enabled":True,"requests_per_minute":2}
    assert mcp_store.authenticate(token)["revision"]==revision
    read(token);read(token);limited(token)
    # Identical save does not bypass quota; other keys and workspace are independent.
    api("/api/mcp/settings",{"requests_per_minute":2});limited(token)
    read(b["token"]);read(b["token"]);limited(b["token"])
    for _ in range(4):read(other["token"])
    # Simulate rolling expiry of this key's accepted requests, then real HTTP succeeds.
    q=mcp_service.HTTP_WINDOWS[("main",a["id"])][1]
    for i in range(len(q)):q[i]-=61
    read(token)
    # 0→positive always starts fresh, even if no request was made at zero.
    api("/api/mcp/settings",{"requests_per_minute":0})
    api("/api/mcp/settings",{"requests_per_minute":1})
    read(token);limited(token)
    api("/api/mcp/settings",{"requests_per_minute":0})
    for _ in range(65):read(token)
    assert ("main",a["id"]) not in mcp_service.HTTP_WINDOWS
    api(prefix+"/api/mcp/settings",{"requests_per_minute":1})
    read(other["token"]);limited(other["token"]);read(token)
    # HTTP unlimited doesn't disable the separate network query throttle.
    # The executor is synthetic, so no Telegram or remote I/O occurs.
    original=mcp_tools.execute
    entered=threading.Event();release=threading.Event();active=0
    async def synthetic(ctx,name,args):
        global active
        if name=="system_status":
            active+=1
            if active==3:entered.set()
            while not release.is_set():await asyncio.sleep(.01)
        return {"synthetic":True}
    mcp_tools.execute=synthetic
    try:
        net={"name":"telegram_search","arguments":{}}
        for _ in range(15):assert not rpc(token,"tools/call",net)[0]["result"].get("isError")
        blocked=rpc(token,"tools/call",net)[0]["result"]
        assert blocked.get("isError") and "速率限制" in blocked["content"][0]["text"]
        # Real concurrent requests; fourth is HTTP 429 independently of the rolling rate.
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            running=[pool.submit(rpc,token,"tools/call",{"name":"system_status","arguments":{}}) for _ in range(3)]
            try:
                assert entered.wait(5)
                body,headers=rpc(token,code=429)
                assert body["detail"]=="Concurrency limit" and headers["Retry-After"]=="1"
            finally:release.set()
            for f in running:assert not f.result(timeout=5)[0]["result"].get("isError")
    finally:mcp_tools.execute=original
    api("/api/mcp/settings",{"enabled":False})
    rpc(token,code=401)
    assert api("/api/mcp/settings")["requests_per_minute"]==0
    print("PASS MCP migration, >60 real reads, dynamic per-key/workspace rate, strict validation, 429 Retry-After, no read writes, network/concurrency guards")
finally:
    server.should_exit=True;thread.join(20)
