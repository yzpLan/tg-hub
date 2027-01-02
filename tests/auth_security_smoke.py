"""Security regression: bootstrap migration, bounded login bodies and atomic concurrent verification."""
import asyncio,json,os,re,stat,threading,time,tempfile
from pathlib import Path
from unittest.mock import patch
from fastapi import HTTPException
from starlette.requests import Request
from app import db,web

assert not db.DB.exists()
assert not os.getenv("TG_HUB_ADMIN_PASSWORD")
def isolated_db(folder):
    db.DATA=Path(folder)
    db.DB=db.DATA/"hub.sqlite3"
    db.DOWNLOADS=db.DATA/"downloads"
    db.init(storage=False)

with tempfile.TemporaryDirectory(prefix="tghub-auth-legacy-") as folder:
    isolated_db(folder)
    initial=(db.DATA/db.INITIAL_PASSWORD_FILE).read_text().strip()
    original=db.admin_credentials()
    with patch.object(db,"verify_password",side_effect=AssertionError("repeat bootstrap scrypt")):
        db.init(storage=False)
    assert original==db.admin_credentials()
    assert initial==(db.DATA/db.INITIAL_PASSWORD_FILE).read_text().strip()
    assert stat.S_IMODE((db.DATA/db.INITIAL_PASSWORD_FILE).stat().st_mode)==0o600
    # A pre-flag database may still contain the old public default.
    db.write("UPDATE settings SET value=? WHERE key='password_hash'",(json.dumps(db.hash_password("admin")),))
    db.write("DELETE FROM settings WHERE key='password_is_default'")
    token,_=db.new_session()
    db.init(storage=False)
    current=db.admin_credentials()
    new=(db.DATA/db.INITIAL_PASSWORD_FILE).read_text().strip()
    assert new!=initial and current["password_is_default"] and db.verify_password(new,current["password_hash"])
    assert not db.verify_password("admin",current["password_hash"]) and not db.session(token)
    with patch.object(db,"verify_password",side_effect=AssertionError("repeat migrated scrypt")):
        db.init(storage=False)
    assert current==db.admin_credentials() and new==(db.DATA/db.INITIAL_PASSWORD_FILE).read_text().strip()
    # A configured strong password can replace ONLY the known old default.
    db.write("UPDATE settings SET value=? WHERE key='password_hash'",(json.dumps(db.hash_password("admin")),))
    db.write("UPDATE settings SET value=? WHERE key='password_is_default'",(json.dumps(False),))
    with patch.dict(os.environ,{"TG_HUB_ADMIN_PASSWORD":"qa-migrated-strong-password"}):
        db.init(storage=False)
        saved=db.admin_credentials()
        assert not saved["password_is_default"] and db.verify_password("qa-migrated-strong-password",saved["password_hash"])
        assert not (db.DATA/db.INITIAL_PASSWORD_FILE).exists()
    with patch.dict(os.environ,{"TG_HUB_ADMIN_PASSWORD":"qa-other-install-password"}):
        db.init(storage=False)
        assert saved==db.admin_credentials()
with tempfile.TemporaryDirectory(prefix="tghub-auth-fresh-") as folder:
    with patch.dict(os.environ,{"TG_HUB_ADMIN_PASSWORD":"admin"}):
        try:isolated_db(folder)
        except RuntimeError as e:assert "old fixed default" in str(e)
        else:raise AssertionError("known default allowed on fresh install")
    with patch.dict(os.environ,{"TG_HUB_ADMIN_PASSWORD":"qa-test-admin"}):
        isolated_db(folder)
        assert db.verify_password("qa-test-admin",db.admin_credentials()["password_hash"])
        assert not (db.DATA/db.INITIAL_PASSWORD_FILE).exists()

# Explicit custom credentials have no minimum length or character-type policy.
# The fixed public default and the existing technical input bound still apply.
for custom in ("7","aaaa","密码","1234","simple"):
    with tempfile.TemporaryDirectory(prefix="tghub-auth-custom-") as folder:
        with patch.dict(os.environ,{"TG_HUB_ADMIN_PASSWORD":custom}):
            isolated_db(folder)
            saved=db.admin_credentials()
            assert not saved["password_is_default"] and db.verify_password(custom,saved["password_hash"])
            assert not (db.DATA/db.INITIAL_PASSWORD_FILE).exists()
        with patch.dict(os.environ,{"TG_HUB_ADMIN_PASSWORD":"other"}):
            db.init(storage=False)
            assert db.admin_credentials()==saved
for forbidden in ("ADMIN"," admin ","x"*(db.MAX_ADMIN_PASSWORD+1)):
    with tempfile.TemporaryDirectory(prefix="tghub-auth-blocked-") as folder:
        with patch.dict(os.environ,{"TG_HUB_ADMIN_PASSWORD":forbidden}):
            try:isolated_db(folder)
            except RuntimeError as e:assert "old fixed default" in str(e)
            else:raise AssertionError("unsafe default or oversized input accepted")

def request(ip):
    return Request({"type":"http","method":"POST","scheme":"https","path":"/api/login","root_path":"",
                    "headers":[(b"host",b"public.invalid")],"client":(ip,23456),"server":("public.invalid",443),"query_string":b""})
async def attempt(ip):
    try:await web.login(web.Login(username="root",password="wrong-password"),request(ip))
    except HTTPException as exc:return exc.status_code
    raise AssertionError("wrong password accepted")
def reset():
    assert web._login_active_total==0
    web.attempts.clear();web._login_global.clear();web._login_active.clear()
async def main():
    with tempfile.TemporaryDirectory(prefix="tghub-auth-rate-") as folder:
        with patch.dict(os.environ,{"TG_HUB_ADMIN_PASSWORD":"qa-test-admin"}):isolated_db(folder)
        reset();count=0
        def slow(p,h):
            nonlocal count
            count+=1
            time.sleep(.08)
            return False
        with patch.object(db,"verify_password",slow):
            statuses=await asyncio.gather(*(attempt("203.0.113.7") for _ in range(12)))
            assert statuses.count(401)==2 and statuses.count(429)==10 and count==2
            for _ in range(6):assert await attempt("203.0.113.7")==401
            assert len(web.attempts["203.0.113.7"])==8 and await attempt("203.0.113.7")==429 and count==8
            reset()
            statuses=await asyncio.gather(*(attempt("198.51.100."+str(i)) for i in range(1,17)))
            assert statuses.count(401)==4 and statuses.count(429)==12
            reset()
            # Distributed attack is also bounded by a global rolling budget.
            with patch.object(web,"LOGIN_GLOBAL",3):
                for i in range(3):assert await attempt("198.51.100."+str(i+1))==401
                assert await attempt("198.51.100.9")==429
            reset()
        # Cancellation does not release a worker reservation before scrypt finishes.
        gate=threading.Event();started=threading.Event()
        def blocked(p,h):
            started.set()
            assert gate.wait(3)
            return False
        with patch.object(db,"verify_password",blocked):
            first=asyncio.create_task(attempt("192.0.2.1"))
            while not started.is_set():await asyncio.sleep(.01)
            first.cancel()
            try:await first
            except asyncio.CancelledError:pass
            assert web._login_active_total==1
            gate.set()
            for _ in range(100):
                if not web._login_active_total:break
                await asyncio.sleep(.01)
            assert web._login_active_total==0
        reset()
    # An overlong body must be rejected even without Content-Length.
    invoked=False
    async def app(scope,receive,send):
        nonlocal invoked
        invoked=True
    scope={"type":"http","method":"POST","path":"/api/login","headers":[]}
    items=iter([{"type":"http.request","body":b"X"*40000,"more_body":True},{"type":"http.request","body":b"Y"*40000,"more_body":False}])
    messages=[]
    async def receive():return next(items)
    async def send(message):messages.append(message)
    await web.RequestBodyLimit(app)(scope,receive,send)
    assert not invoked and messages[0]["status"]==413
asyncio.run(main())
print("PASS: old default migration + session revocation, stable random bootstrap, explicit install and unchanged saved passwords, per-IP/global atomic rate and concurrency limits, cancel keeps worker slot, chunked body bound")
