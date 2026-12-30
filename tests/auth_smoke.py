"""Offline test: first-install defaults, credential changes, session revocation and legacy migration."""
import os,json,sys,time,subprocess,urllib.request,urllib.error,http.cookiejar
from app import db
# This test must run in a new isolated data directory, never against real credentials.
assert not db.DB.exists(), "auth smoke requires a fresh database"
assert not os.getenv("TG_HUB_ADMIN_PASSWORD"), "auth smoke tests the default bootstrap"
p=subprocess.Popen([sys.executable,"-m","uvicorn","app.web:app","--host","127.0.0.1","--port","8786","--no-access-log"],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
base="http://127.0.0.1:8786"
def browser():return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
a,b=browser(),browser()
def req(op,path,data=None,csrf=None,code=200):
    h={}
    if data is not None:h["Content-Type"]="application/json"
    if csrf:h["X-CSRF-Token"]=csrf
    r=urllib.request.Request(base+path,json.dumps(data).encode() if data is not None else None,h)
    try:
        with op.open(r,timeout=4) as x:
            assert x.status==code,(path,x.status,code)
            return json.loads(x.read())
    except urllib.error.HTTPError as x:
        assert x.code==code,(path,x.code,code,x.read())
        return json.loads(x.read())
try:
    for _ in range(40):
        try:req(a,"/healthz");break
        except OSError:time.sleep(.2)
    else:raise RuntimeError("server failed")
    assert db.admin_credentials()["admin_username"]=="root"
    assert not (db.DATA/"initial-admin-password.txt").exists()
    req(a,"/api/login",{"username":"not-root","password":"admin"},code=401)
    login=req(a,"/api/login",{"username":"root","password":"admin"})
    assert login["password_is_default"] and login["username"]=="root"
    c=login["csrf"]; c2=req(b,"/api/login",{"username":"root","password":"admin"})["csrf"]
    assert req(a,"/api/session")["password_is_default"]
    for path in ("/api/dashboard","/api/settings","/api/messages","/api/config/export","/api/account/state"):
        req(a,path)
    req(a,"/api/settings",{"archive_enabled":True},code=403)
    import io,base64
    from PIL import Image
    out=io.BytesIO();Image.new("RGB",(60,40),"purple").save(out,format="PNG")
    avatar=req(a,"/api/admin/profile/avatar",{"content":base64.b64encode(out.getvalue()).decode()},csrf=c)["avatar"]
    assert avatar.startswith("data:image/png;base64,")
    assert req(a,"/api/admin/profile")["avatar"]==avatar
    req(a,"/api/admin/profile/avatar",{"content":"bm90LWFuLWltYWdl"},csrf=c,code=400)
    req(a,"/api/admin/profile/avatar",{"content":""},csrf=c)
    assert req(a,"/api/admin/profile")["avatar"]==""
    req(a,"/api/admin/credentials",{"username":"new-admin","old":"admin","new":"safe-test-password-123"},code=403)
    req(a,"/api/admin/credentials",{"username":"bad name","old":"admin","new":"safe-test-password-123"},csrf=c,code=400)
    req(a,"/api/admin/credentials",{"username":"new-admin","old":"wrong","new":"safe-test-password-123"},csrf=c,code=400)
    req(a,"/api/admin/credentials",{"username":"new-admin","old":"admin","new":"short"},csrf=c,code=400)
    req(a,"/api/admin/credentials",{"username":"new-admin","old":"admin","new":"safe-test-password-123"},csrf=c)
    req(a,"/api/session",code=401);req(b,"/api/session",code=401)
    req(a,"/api/login",{"username":"root","password":"admin"},code=401)
    req(a,"/api/login",{"username":"root","password":"safe-test-password-123"},code=401)
    login=req(a,"/api/login",{"username":"new-admin","password":"safe-test-password-123"})
    assert not login["password_is_default"]
    c=login["csrf"]
    config=req(a,"/api/settings");assert config["admin_username"]=="new-admin" and "password_hash" not in config
    exported=req(a,"/api/config/export");assert not any(k in exported["settings"] for k in ("admin_username","password_hash","password_is_default","admin_avatar"))
    req(a,"/api/admin/credentials",{"username":"renamed","old":"safe-test-password-123","new":""},csrf=c)
    req(a,"/api/session",code=401)
    req(a,"/api/login",{"username":"new-admin","password":"safe-test-password-123"},code=401)
    c=req(a,"/api/login",{"username":"renamed","password":"safe-test-password-123"})["csrf"]
    req(a,"/api/admin/credentials",{"username":"renamed","old":"safe-test-password-123","new":"second-test-password-456"},csrf=c)
    req(a,"/api/login",{"username":"renamed","password":"safe-test-password-123"},code=401)
    c=req(a,"/api/login",{"username":"renamed","password":"second-test-password-456"})["csrf"]
    req(a,"/api/dashboard");req(a,"/api/logout",{},csrf=c);req(a,"/api/session",code=401)
finally:
    p.terminate();p.wait(timeout=5)
# Simulate an older database that stored only password_hash. Upgrade must preserve it.
db.write("DELETE FROM settings WHERE key IN ('admin_username','password_is_default')")
before=db.settings()["password_hash"]
db.init()
cfg=db.admin_credentials()
assert cfg["admin_username"]=="root" and not cfg["password_is_default"]
assert cfg["password_hash"]==before and db.verify_password("second-test-password-456",before)
print("PASS: initial root/admin, optional password warning, avatar validation, CSRF, username/password change, revoked sessions, no credentials exported, legacy password preserved")
