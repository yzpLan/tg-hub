import asyncio, json, os, sys, time, subprocess, urllib.request, urllib.error, http.cookiejar
from types import SimpleNamespace
from pathlib import Path
from app import db, archive_store
from app.version import VERSION
from datetime import datetime
from app.engine import parse_link,safe_name,regex_match,UserError,publish,digest,Engine
assert parse_link("https://t.me/SenPlayerApp/677960")==("SenPlayerApp",677960)
assert parse_link("https://t.me/c/12345/67")==(-10012345,67)
assert parse_link("https://t.me/c/12345/99/67")==(-10012345,67)
assert parse_link("https://t.me/SenPlayerApp/99/67")==("SenPlayerApp",67)
for url in ("https://evil.example/foo/1","https://t.me/foo/x/2","https://t.me/foo/0"):
    try:parse_link(url)
    except UserError:pass
    else:raise AssertionError(url)
assert safe_name("../../x.apk")!="../../x.apk"
assert regex_match("abc","ABC")
db.init()
async def account_tests():
    configured={"api_id":123,"api_hash":"a"*32,"user_enabled":True,"bot_enabled":True,"bot_token":"456:"+"b"*30,"allowed_ids":[789,790]}
    db.save_settings(configured);e=Engine()
    sent=[]
    class Fake:
        def __init__(self,identity):self.identity=identity
        async def get_me(self):return self.identity
        async def send_message(self,peer,text,**kw):
            sent.append((peer.user_id,text));return SimpleNamespace(id=99)
    e.user=Fake(SimpleNamespace(id=789,bot=False,first_name="QA",username="qa_user"))
    e.bot=Fake(SimpleNamespace(id=456,bot=True,first_name="QA Bot",username="qa_bot"))
    e.user_status=e.bot_status="已连接"
    e.user_key=(123,"a"*32,"",True);e.bot_key=(123,"a"*32,"",True,configured["bot_token"])
    u=await e.test_user_connection()
    assert u["identity"]["id"]=="789" and e.state()["user_identity"]["username"]=="qa_user"
    try:await e.test_bot_connection(999)
    except UserError:pass
    else:raise AssertionError("unauthorized recipient accepted")
    assert not sent
    b=await e.test_bot_connection(789)
    assert b["recipient_id"]=="789" and b["message_id"]==99 and b["identity"]["id"]=="456"
    assert len(sent)==1 and sent[0][0]==789 and "连接测试成功" in sent[0][1]
    try:await e.test_bot_connection(790)
    except UserError:pass
    else:raise AssertionError("test cooldown bypassed")
    assert len(sent)==1
    e.bot_test_at=0;e.bot.identity.id=457
    try:await e.test_bot_connection(789)
    except UserError:pass
    else:raise AssertionError("mismatched bot accepted")
    assert len(sent)==1
    db.save_settings(db.DEFAULTS)
asyncio.run(account_tests())
p=db.DOWNLOADS/"files"/".test.part";p.write_bytes(b"hello")
dest=publish(p,p.parent,"test.apk",digest(p));assert dest.read_bytes()==b"hello"
p.write_bytes(b"hello");assert publish(p,p.parent,"test.apk",digest(p))==dest
a=db.enqueue("user","-100123",1,"files");b=db.enqueue("user","-100123",1,"files");assert a["id"]==b["id"]
e=Engine();e.batches["test"]={"items":[("123",1,"files","a.apk",5),("123",2,"photos","a.jpg",6)],"mask":0}
text,buttons=e.batch_ui("test");assert "共 2 项" in text and len(buttons)==2 and len(buttons[0])==2
e.batches["one"]={"items":[("123",1,"files","a.apk",5)],"mask":1}
text,buttons=e.batch_ui("one");assert "a.apk" in text and len(buttons)==1 and len(buttons[0])==2
archive_store.put("live","","-100123","测试频道",1,datetime.fromisoformat("2026-12-30T04:00:00+00:00"),"测试","<script>safe</script>","texts")
p=subprocess.Popen([sys.executable,"-m","uvicorn","app.web:app","--host","127.0.0.1","--port","8786","--no-access-log"],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
base="http://127.0.0.1:8786"
opener=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def request(path,data=None,csrf=None,origin=None,code=200,fetch_site=None):
    headers={}
    if data is not None:headers["Content-Type"]="application/json"
    if csrf:headers["X-CSRF-Token"]=csrf
    if origin:headers["Origin"]=origin
    if fetch_site:headers["Sec-Fetch-Site"]=fetch_site
    req=urllib.request.Request(base+path,json.dumps(data).encode() if data is not None else None,headers)
    try:
        with opener.open(req,timeout=4) as r:
            assert r.status==code,(path,r.status,code)
            return r.read()
    except urllib.error.HTTPError as e:
        assert e.code==code,(path,e.code,code,e.read())
        return e.read()
try:
    for _ in range(30):
        try:request("/healthz");break
        except Exception:
            if p.poll() is not None:raise RuntimeError(p.stderr.read().decode())
            time.sleep(.25)
    else:raise RuntimeError("server did not start")
    request("/api/dashboard",code=401)
    request("/api/login",{"username":"root","password":"wrong"},code=401)
    c=json.loads(request("/api/login",{"username":os.environ.get("TG_HUB_ADMIN_USERNAME","root"),"password":os.environ["TG_HUB_ADMIN_PASSWORD"]}))["csrf"]
    data=json.loads(request("/api/dashboard"));assert data["engine"]["user"]=="未配置"
    request("/api/settings",{"archive_default_retention":9},code=403)
    request("/api/settings",{"archive_default_retention":9},csrf=c,origin="https://evil.example",code=403)
    request("/api/settings",{"archive_default_retention":9},csrf=c,origin="https://evil.example",fetch_site="cross-site",code=403)
    request("/api/settings",{"archive_default_retention":9},csrf=c,origin="http://127.0.0.1:8786")
    request("/api/settings",{"archive_default_retention":9},csrf=c,origin="https://rewritten.example:10443",fetch_site="same-origin")
    if os.getenv("TG_HUB_PUBLIC_ORIGINS"):
        request("/api/settings",{"archive_default_retention":9},csrf=c,origin="https://hub.example.test:10443")
        request("/api/settings",{"archive_default_retention":9},csrf=c,origin="https://hub.example.test:10444",code=403)
    request("/api/account/test-user",{},code=403)
    request("/api/account/test-bot",{"user_id":789},code=403)
    request("/api/account/test-user",{},csrf=c,code=400)
    assert json.loads(request("/api/dialogs"))=={"items":[],"updated_at":None}
    request("/api/dialogs/refresh",{},code=403)
    request("/api/dialogs/refresh",{},csrf=c,code=400)
    request("/api/account/test-bot",{"user_id":789},csrf=c,code=400)
    request("/api/settings",{"bot_enabled":True},csrf=c,code=400)
    request("/api/settings",{"archive_default_retention":9},csrf=c)
    assert json.loads(request("/api/settings"))["archive_default_retention"]==9
    data=json.loads(request("/api/messages?q=safe"));assert len(data)==1
    results=json.loads(request("/api/messages/search?q=safe"));assert results["total"]==1 and len(results["items"])==1
    results=json.loads(request("/api/messages/search?q=not-found"));assert results["total"]==0 and not results["items"]
    request("/api/messages/export?q=not-found&format=txt",code=400)
    request("/api/messages/search?start=2026-12-31&end=2026-12-30",code=400)
    assert b"&lt;script&gt;" in request("/api/messages/export?format=html")
    assert json.loads(request("/api/rules/test",{"include":"abc","exclude":"bad","text":"ABC"},csrf=c))["matches"]
    assert b"TG Hub" in request("/")
    assert VERSION.encode() in request("/") and b"__TG_HUB_VERSION__" not in request("/")
    assert json.loads(request("/healthz"))["version"]==VERSION
    assert ("/static/archive.js?v="+VERSION).encode() in request("/")
    assert b"function navigate" in request("/static/app.js")
    assert b"function archiveSources" in request("/static/archive.js")
    assert json.loads(request("/api/archive/info"))["default_retention"]==9
    assert "missing_files" in json.loads(request("/api/archive/source-state"))["meta"]
    # Streaming state sends a snapshot immediately; opening without login is still forbidden.
    with opener.open(base+"/api/archive/source-events",timeout=4) as stream:
        assert stream.headers.get("X-Accel-Buffering")=="no"
        assert stream.readline().strip()==b"event: sources"
        assert b"data: " in stream.readline()
    assert json.loads(request("/api/messages/search?scope=live"))["total"]==1
    request("/api/archive/clear-live",{"chat":"-100123"},code=403)
    assert json.loads(request("/api/archive/check-files"))["total"]==0
    # Clear a non-matching date, then a specific source. The destructive APIs
    # are authenticated and do not touch unrelated data.
    assert json.loads(request("/api/archive/clear-live",{"chat":"-100123","start":"1900-01-01","end":"1900-01-01"},csrf=c))["deleted_records"]==0
    assert json.loads(request("/api/archive/clear-live",{"chat":"-100123"},csrf=c))["deleted_records"]==1
    assert json.loads(request("/api/messages/search?scope=live"))["total"]==0
    legacy="scheduled_messages:\n- chat_id: '@ExampleBot'\n  message: '/checkin'\n  time: '09:10'\ntransfer_message:\n- source_chat: -10012345\n  target_chat: '@ExampleBot'\n  include_keywords: [test]\n"
    # YAML parser receives normal line breaks rather than literal backslash-n.
    legacy=legacy.replace("\\n","\n")
    preview=json.loads(request("/api/config/import/preview",{"content":legacy},csrf=c));assert preview["schedules"]==1 and preview["rules"]==1,preview
    request("/api/config/import/apply",{"content":legacy},csrf=c)
    assert json.loads(request("/api/schedules"))[0]["enabled"]==0
    assert json.loads(request("/api/rules"))[0]["enabled"]==0
    request("/api/config/import/apply",{"content":legacy},csrf=c)
    assert len(json.loads(request("/api/schedules")))==1
    request("/api/jobs/clear",{"scope":"completed"},code=403)
    assert "directory" in json.loads(request("/api/download/info"))
    request("/api/jobs/clear",{"scope":"selected","ids":["bad"]},csrf=c,code=400)
    assert json.loads(request("/api/jobs/clear",{"scope":"completed"},csrf=c))["cleared"]==0
    request("/api/logout",{},csrf=c)
    request("/api/dashboard",code=401)
    print("PASS: parser, file dedup, durable jobs, bot selection, API authentication, CSRF, settings, archive search/export, rule preview, UI static assets, logout")
finally:
    p.terminate();p.wait(timeout=5)
