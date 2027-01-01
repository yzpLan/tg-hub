"""Offline HTTP integration: real ASGI multi-workspace entry, no Telegram traffic."""
import asyncio,json,threading,time,urllib.request,urllib.error,http.cookiejar
import uvicorn
from app import db,multi,mcp_store
assert not db.DB.exists()
server=uvicorn.Server(uvicorn.Config(multi.app,host="127.0.0.1",port=8789,log_level="warning",access_log=False))
thread=threading.Thread(target=server.run,daemon=True);thread.start()
base="http://127.0.0.1:8789"
browser=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
csrf=""
def req(path,body=None,code=200,token=None,origin=None,csrf_header=True,method=None):
    h={"Accept":"application/json, text/event-stream"}
    if csrf and csrf_header:h["X-CSRF-Token"]=csrf
    if token:h["Authorization"]="Bearer "+token
    if origin:h["Origin"]=origin
    if body is not None:h["Content-Type"]="application/json"
    r=urllib.request.Request(base+path,json.dumps(body).encode() if body is not None else None,h,method=method)
    try:
        with browser.open(r,timeout=12) as x:
            assert x.status==code,(path,x.status,code)
            raw=x.read();return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raw=e.read();assert e.code==code,(path,e.code,code,raw)
        return json.loads(raw)
def rpc(token,method,params=None,code=200):
    return req("/mcp",{"jsonrpc":"2.0","id":1,"method":method,"params":params or {}},token=token,code=code)
def call(token,name,arguments=None,ok=True):
    result=rpc(token,"tools/call",{"name":name,"arguments":arguments or {}})["result"]
    assert bool(result.get("isError"))!=ok,(name,result)
    return result.get("structuredContent",{})
def names(token):
    return {x["name"] for x in rpc(token,"tools/list")["result"]["tools"]}
try:
    for _ in range(80):
        try:req("/healthz");break
        except OSError:time.sleep(.1)
    else:raise AssertionError("server unavailable")
    csrf=req("/api/login",{"username":"root","password":"admin"})["csrf"]
    assert req("/api/mcp/settings")=={"enabled":False,"keys":[],"approvals":[]}
    key=req("/api/mcp/keys",{"name":"client","role":"read"})
    token=key["token"];kid=key["id"]
    assert token not in json.dumps(req("/api/mcp/settings"))
    with db.conn() as c:
        assert c.execute("SELECT key_hash FROM mcp_keys").fetchone()[0]==mcp_store._hash(token)
    rpc(token,"tools/list",code=401)
    req("/api/mcp/settings",{"enabled":True},csrf_header=False,code=403)
    req("/api/mcp/settings",{"enabled":True})
    assert rpc(token,"initialize",{"protocolVersion":"2025-03-26","clientInfo":{"name":"test","version":"1"},"capabilities":{}})["result"]["protocolVersion"]=="2025-03-26"
    req("/mcp",{"jsonrpc":"2.0","method":"notifications/initialized"},token=token,code=202)
    req("/mcp",token=token,code=405)
    req("/mcp",{"jsonrpc":"2.0","id":1,"method":"ping"},token=token,origin="https://evil.example",code=403)
    assert "archive_search" in names(token) and "request_send_message" not in names(token)
    call(token,"request_send_message",{"chat":"-123","text":"test"},ok=False)
    assert call(token,"archive_search")["total"]==0
    assert call(token,"list_chats")["total"]==0
    call(token,"system_status")
    call(token,"logs_search")
    call(token,"archive_sources")
    call(token,"archive_history_tasks")
    call(token,"downloads_list")
    call(token,"automation_list",{"kind":"schedule"})
    call(token,"automation_schedule_preview",{"cron":"0 10 * * *"})
    # A stable WAL anchor prevents last-close checkpoints. Pure reads cannot
    # grow the main WAL or mutate the persisted MCP table.
    from pathlib import Path
    wal=Path(str(db.DB)+"-wal")
    before=wal.stat().st_size if wal.exists() else 0
    for _ in range(3):call(token,"archive_search");call(token,"system_status");names(token)
    assert (wal.stat().st_size if wal.exists() else 0)==before
    call(token,"archive_search",{"workspace":"other"},ok=False)
    call(token,"archive_search",{"chat":"123"},ok=False)
    secondary=req("/api/workspaces",{"label":"isolated"})["id"]
    prefix="/w/"+secondary
    req(prefix+"/api/mcp/settings",{"enabled":True})
    other=req(prefix+"/api/mcp/keys",{"name":"client","role":"read"})
    assert mcp_store.authenticate(other["token"])["workspace"]==secondary
    assert mcp_store.authenticate(token)["workspace"]=="main"
    req(prefix+"/api/mcp/keys/"+kid+"/delete",{},code=400)
    req(prefix+"/mcp",{"jsonrpc":"2.0","id":1,"method":"ping"},token=token,code=404)
    # Granular ACL, stale discovery, rotation and deletion.
    req("/api/mcp/keys/"+kid,{"name":"client","role":"send","enabled":True,"capabilities":["archive_read","message_send"]})
    assert "request_send_message" in names(token) and "system_status" not in names(token)
    call(token,"system_status",ok=False)
    req("/api/mcp/keys/"+kid,{"name":"client","role":"read","enabled":True,"capabilities":["message_send"]},code=400)
    actor=mcp_store.authenticate(token)
    approval=mcp_store.create_approval(actor,"send",{"target":"-123","text":"test"})
    aid=approval["id"];assert call(token,"approval_status",{"id":aid})["status"]=="pending"
    req(prefix+"/api/mcp/approvals/"+aid+"/reject",{},code=400)
    req("/api/mcp/approvals/"+aid+"/approve",{"password":"wrong"},code=403)
    # No connected Telegram: approved request fails rather than sends.
    assert req("/api/mcp/approvals/"+aid+"/approve",{"password":"admin"})["status"]=="failed"
    req("/api/mcp/approvals/"+aid+"/approve",{"password":"admin"},code=400)
    req("/api/mcp/keys/"+kid,{"name":"client","role":"read","enabled":True})
    assert "request_send_message" not in names(token)
    rotated=req("/api/mcp/keys/"+kid+"/rotate",{})["token"]
    rpc(token,"tools/list",code=401);names(rotated)
    req("/api/mcp/settings",{"enabled":False})
    rpc(rotated,"tools/list",code=401);names(other["token"])
    req("/api/mcp/settings",{"enabled":True})
    req("/api/mcp/keys/"+kid+"/delete",{})
    rpc(rotated,"tools/list",code=401)
    print("MCP HTTP smoke passed")
finally:
    server.should_exit=True;thread.join(20)
