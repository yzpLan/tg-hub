"""Synthetic credential backup round-trip; never accesses Telegram or production data."""
import base64, json, os, sqlite3, subprocess, sys, time, urllib.request, urllib.error, http.cookiejar
from pathlib import Path
from app import db, workspaces as registry
from app import credential_backup as backup
from app.engine import UserError

assert not db.DB.exists()
db.init()
password="一"
api_hash="a"*32
bot_token="987654:"+("b"*30)
auth_key=base64.b64encode(bytes(range(256))).decode()
payload={"format":1,"credentials":{"api_id":12345,"api_hash":api_hash,"bot_token":bot_token,"allowed_ids":[98765],"proxy":""},
"personal":{"user_id":"98765","dc_id":2,"address":"149.154.167.51","port":443,"auth_key":auth_key},
"config":{"sources":[{"chat":"-100001","title":"QA","keyword":"","retention_days":30}],
"rules":[{"id":"rule1","name":"QA","source":"-100001","target":"-100002","include":"","exclude":"","prefix":"","source_title":"QA source","target_title":"QA target"}],
"schedules":[{"id":"task1","name":"QA","target":"-100002","message":"QA only","cron":"0 8 * * *","target_title":"QA target"}]}}
encrypted=backup.seal(payload,password)
assert all(x not in encrypted for x in (api_hash,bot_token,auth_key,password))
assert backup.seal(payload,password)!=encrypted
assert backup.unseal(encrypted,password)==payload
def reject(fn):
    try:fn()
    except UserError:return
    raise AssertionError("unsafe input accepted")
reject(lambda:backup.unseal(encrypted,"wrong passphrase"))
reject(lambda:backup.seal(payload,""))
raw=bytearray(base64.b64decode(encrypted));raw[-1]^=1
reject(lambda:backup.unseal(base64.b64encode(raw).decode(),password))
bad=json.loads(json.dumps(payload));bad["personal"]["address"]="127.0.0.1"
reject(lambda:backup.validate(bad))
bad=json.loads(json.dumps(payload));bad["credentials"]["admin_password"]="bad"
reject(lambda:backup.validate(bad))
assert backup.plain_import(json.dumps(backup.plain_export(payload)))==payload
reject(lambda:backup.plain_import(json.dumps(payload)))

# Direct restore and round-trip through the exact persisted database/session,
# without starting any Telegram connection or editing a production account.
r=backup.restore(payload)
assert r=={"sources":1,"rules":1,"schedules":1,"personal_session":True,"bot_configured":True}
cfg=db.settings()
assert cfg["api_hash"]==api_hash and cfg["bot_token"]==bot_token
assert all(not cfg[x] for x in ("user_enabled","bot_enabled","archive_enabled","forward_enabled","schedule_enabled"))
assert db.rows("select enabled from sources")==[{"enabled":0}]
assert db.rows("select enabled,source_title from rules")==[{"enabled":0,"source_title":"QA source"}]
assert db.rows("select enabled,target_title from schedules")==[{"enabled":0,"target_title":"QA target"}]
assert (db.DATA/"user.session").stat().st_mode&0o777==0o600
with sqlite3.connect(db.DATA/"user.session") as c:
    assert base64.b64encode(c.execute("select auth_key from sessions").fetchone()[0]).decode()==auth_key
reject(lambda:backup.restore(payload))
registry.claim_user("main",{"id":"98765","username":"qa_user","name":"QA"})
snapshot=backup.snapshot()
assert snapshot["credentials"]==payload["credentials"] and snapshot["personal"]==payload["personal"] and snapshot["config"]==payload["config"]
assert not any(x in snapshot["credentials"] for x in ("password_hash","admin_password","admin_username"))
# Endpoint smoke: synthetic backup, no actual Telegram connection because all disabled.
admin=os.environ["TG_HUB_ADMIN_PASSWORD"]
proc=subprocess.Popen([sys.executable,"-m","uvicorn","app.multi:app","--host","127.0.0.1","--port","8786","--no-access-log"],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
opener=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def req(path,body=None,csrf="",code=200,headers=None):
    h=headers or {}
    if body is not None:h={**h,"Content-Type":"application/json"}
    if csrf:h={**h,"X-CSRF-Token":csrf}
    q=urllib.request.Request("http://127.0.0.1:8786"+path,json.dumps(body).encode() if body is not None else None,headers=h)
    try:
        with opener.open(q,timeout=10) as response:
            assert response.status==code
            return json.loads(response.read())
    except urllib.error.HTTPError as e:
        assert e.code==code,(path,e.code,code)
        return json.loads(e.read())
try:
    for _ in range(60):
        try:req("/healthz");break
        except Exception:
            if proc.poll() is not None:raise RuntimeError(proc.stderr.read().decode())
            time.sleep(.2)
    else:raise RuntimeError("server not ready")
    data={"password":admin,"backup_password":password}
    req("/api/config/backup/export",data,code=401)
    csrf=req("/api/login",{"username":"root","password":admin})["csrf"]
    req("/api/config/backup/export",data,code=403)
    req("/api/config/backup/export",{**data,"password":"wrong"},csrf,403)
    result=req("/api/config/backup/export",data,csrf)
    assert result["personal_session"] and result["bot_configured"] and all(x not in json.dumps(result) for x in (api_hash,bot_token,auth_key,password))
    assert backup.unseal(result["content"],password)==payload
    # Occupied workspace: no overwrite.
    req("/api/config/backup/restore",{**data,"content":encrypted},csrf,400)
    confirm={"confirm":True,"password":admin}
    req("/api/config/credentials/export",confirm,code=403)
    req("/api/config/credentials/export",{"confirm":False,"password":admin},csrf,400)
    req("/api/config/credentials/export",{"confirm":True,"password":"wrong"},csrf,403)
    plain=req("/api/config/credentials/export",confirm,csrf)
    assert plain["format"]=="tg-hub-config-credentials" and plain["payload"]==payload
    assert "password_hash" not in json.dumps(plain)
    req("/api/config/credentials/restore",{"confirm":True,"content":json.dumps(plain)},csrf,400)
    wid=req("/api/workspaces",{"label":"empty QA"},csrf)["id"]
    path="/w/"+wid+"/api/config/backup/restore"
    req(path,{**data,"content":encrypted},csrf,400) # duplicate account refused
    alt=json.loads(json.dumps(payload));alt["personal"]["user_id"]="44455";alt["credentials"]["bot_token"]="123456:"+("c"*30)
    result=req(path,{**data,"content":backup.seal(alt,password)},csrf)
    assert result["personal_session"] and result["sources"]==1
    cfg=req("/w/"+wid+"/api/settings")
    assert not cfg["user_enabled"] and not cfg["bot_enabled"] and cfg["api_hash_configured"] and cfg["bot_token_configured"]
    wid2=req("/api/workspaces",{"label":"empty QA credential file"},csrf)["id"]
    path2="/w/"+wid2+"/api/config/credentials/restore"
    req(path2,{"confirm":True,"content":json.dumps(plain)},csrf,400) # existing account refused
    alt2=json.loads(json.dumps(payload));alt2["personal"]["user_id"]="55566";alt2["credentials"]["bot_token"]="123457:"+("d"*30)
    content=json.dumps(backup.plain_export(alt2))
    req(path2,{"confirm":False,"content":content},csrf,400)
    result=req(path2,{"confirm":True,"content":content},csrf)
    assert result["personal_session"] and result["sources"]==1
    cfg=req("/w/"+wid2+"/api/settings")
    assert not cfg["user_enabled"] and not cfg["bot_enabled"] and cfg["api_hash_configured"]
    print("PASS encrypted legacy backup and plaintext credential export with administrator password, tamper and CSRF, duplicate isolation, disabled restore")

finally:
    proc.terminate()
    proc.wait(timeout=10)
