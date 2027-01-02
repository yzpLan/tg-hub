"""Offline test: first-install defaults, credential changes, session revocation and legacy migration."""
import os,json,sys,time,subprocess,urllib.request,urllib.error,http.cookiejar,stat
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
    secret_file=db.DATA/"initial-admin-password.txt"
    initial=secret_file.read_text().strip()
    assert len(initial)>=32 and initial!="admin" and stat.S_IMODE(secret_file.stat().st_mode)==0o600
    assert initial not in json.dumps(req(a,"/healthz"))
    req(a,"/api/login",{"username":"root","password":"admin"},code=401)
    req(a,"/api/login",{"username":"not-root","password":initial},code=401)
    marker="SYNTHETIC_SECRET_"+("x"*4096)
    e=req(a,"/api/login",{"username":"root","password":marker},code=422)
    assert marker not in json.dumps(e)
    e=req(a,"/api/login",{"username":"root","password":"z"*70000},code=413)
    assert "z"*32 not in json.dumps(e)
    login=req(a,"/api/login",{"username":"root","password":initial})
    assert login["password_is_default"] and login["username"]=="root" and initial not in json.dumps(login)
    c=login["csrf"]; c2=req(b,"/api/login",{"username":"root","password":initial})["csrf"]
    assert req(a,"/api/session")["password_is_default"]
    for path in ("/api/dashboard","/api/settings","/api/messages","/api/config/export","/api/account/state"):
        req(a,path)
    req(a,"/api/settings",{"archive_default_retention":9},code=403)
    import io,base64
    from PIL import Image
    out=io.BytesIO();Image.new("RGB",(60,40),"purple").save(out,format="PNG")
    encoded=base64.b64encode(out.getvalue()).decode()
    assert req(a,"/api/admin/profile")["avatar"]==""
    req(a,"/api/admin/profile",{"avatar":encoded},code=403)
    res=req(a,"/api/admin/profile",{"avatar":encoded},csrf=c)
    avatar=res["avatar"];assert avatar.startswith("data:image/png;base64,") and not res["reauth"]
    assert req(a,"/api/session")["username"]=="root"
    assert req(b,"/api/session")["username"]=="root"
    req(a,"/api/admin/profile",{"avatar":"bm90LWFuLWltYWdl","username":"bad-change","password":"x"},csrf=c,code=400)
    assert req(a,"/api/admin/profile")["username"]=="root"
    assert req(a,"/api/admin/profile")["avatar"]==avatar
    nochange=req(a,"/api/admin/profile",{},csrf=c)
    assert not nochange["changed"] and not nochange["reauth"]
    req(a,"/api/admin/profile",{"username":"bad name"},csrf=c,code=400)
    req(a,"/api/admin/profile",{"password":"admin"},csrf=c,code=400)
    assert secret_file.exists()
    res=req(a,"/api/admin/profile",{"username":"new-admin","password":"x","avatar":""},csrf=c)
    assert res["reauth"] and not secret_file.exists()
    req(a,"/api/login",{"username":"root","password":initial},code=401)
    req(a,"/api/session",code=401);req(b,"/api/session",code=401)
    req(a,"/api/login",{"username":"root","password":"admin"},code=401)
    req(a,"/api/login",{"username":"root","password":"x"},code=401)
    login=req(a,"/api/login",{"username":"new-admin","password":"x"})
    assert not login["password_is_default"]
    c=login["csrf"]
    config=req(a,"/api/settings");assert config["admin_username"]=="new-admin" and "password_hash" not in config
    exported=req(a,"/api/config/export");assert not any(k in exported["settings"] for k in ("admin_username","password_hash","password_is_default","admin_avatar"))
    assert req(a,"/api/admin/profile")["avatar"]==""
    req(a,"/api/admin/profile",{"username":"renamed"},csrf=c)
    req(a,"/api/session",code=401)
    req(a,"/api/login",{"username":"new-admin","password":"x"},code=401)
    c=req(a,"/api/login",{"username":"renamed","password":"x"})["csrf"]
    req(a,"/api/admin/profile",{"password":"第二个密码！"},csrf=c)
    req(a,"/api/login",{"username":"renamed","password":"x"},code=401)
    c=req(a,"/api/login",{"username":"renamed","password":"第二个密码！"})["csrf"]
    req(a,"/api/dashboard");req(a,"/api/logout",{},csrf=c);req(a,"/api/session",code=401)
finally:
    p.terminate();p.wait(timeout=5)
# Simulate an older database that stored only password_hash. Upgrade must preserve it.
db.write("DELETE FROM settings WHERE key IN ('admin_username','password_is_default')")
before=db.settings()["password_hash"]
db.init()
cfg=db.admin_credentials()
assert cfg["admin_username"]=="root" and not cfg["password_is_default"]
assert cfg["password_hash"]==before and db.verify_password("第二个密码！",before)
print("PASS: random 0600 bootstrap, fixed default blocked, bounded redacted validation, atomic avatar/profile save, CSRF, short and Unicode password change, revoked sessions, no credentials exported, legacy password preserved")
