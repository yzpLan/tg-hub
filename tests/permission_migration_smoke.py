"""Synthetic 1.1.0 upgrade fixture. Optional real old source mount for exact schema."""
import hashlib,json,os,sqlite3,subprocess,sys,time
from pathlib import Path
from app import db,mcp_store,ai_store
assert not db.DB.exists()
old=os.getenv("TG_HUB_QA_OLD_SOURCE")
if old:
    # Separate old process initializes the actual released 1.1.0 schema.
    subprocess.run([sys.executable,"-c","from app import db;db.init()"],cwd=old,env={**os.environ,"PYTHONPATH":old},check=True)
else:
    db.DB.parent.mkdir(parents=True,exist_ok=True)
    with sqlite3.connect(db.DB) as c:
        c.executescript("""
        CREATE TABLE workspaces(id TEXT PRIMARY KEY,label TEXT NOT NULL DEFAULT '',folder TEXT NOT NULL DEFAULT '',user_id TEXT NOT NULL DEFAULT '',username TEXT NOT NULL DEFAULT '',name TEXT NOT NULL DEFAULT '',created TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'active',folder_pending TEXT NOT NULL DEFAULT '',folder_sync_status TEXT NOT NULL DEFAULT '');
        INSERT INTO workspaces(id,created) VALUES('main','2027-01-01');
        CREATE TABLE mcp_services(workspace TEXT PRIMARY KEY REFERENCES workspaces(id),enabled INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE mcp_keys(id TEXT PRIMARY KEY,workspace TEXT NOT NULL REFERENCES workspaces(id),name TEXT NOT NULL,role TEXT NOT NULL,key_hash TEXT NOT NULL,caps TEXT NOT NULL DEFAULT '',enabled INTEGER NOT NULL DEFAULT 1,revision INTEGER NOT NULL DEFAULT 1,created TEXT NOT NULL,updated TEXT NOT NULL,actor_kind TEXT NOT NULL DEFAULT 'mcp',standing_targets TEXT NOT NULL DEFAULT '[]');
        CREATE TABLE mcp_approvals(id TEXT PRIMARY KEY,workspace TEXT NOT NULL REFERENCES workspaces(id),key_id TEXT NOT NULL REFERENCES mcp_keys(id),key_revision INTEGER NOT NULL,action TEXT NOT NULL,payload TEXT NOT NULL,payload_hash TEXT NOT NULL,status TEXT NOT NULL,created REAL NOT NULL,expires REAL NOT NULL,updated REAL NOT NULL,result TEXT NOT NULL DEFAULT '',subject TEXT NOT NULL DEFAULT '',direct_id TEXT NOT NULL DEFAULT '');
        CREATE UNIQUE INDEX mcp_direct_id ON mcp_approvals(key_id,subject,direct_id) WHERE direct_id<>'';
        CREATE TABLE ai_services(workspace TEXT PRIMARY KEY REFERENCES workspaces(id),base_url TEXT NOT NULL DEFAULT '',api_key TEXT NOT NULL DEFAULT '',model TEXT NOT NULL DEFAULT '',updated TEXT NOT NULL DEFAULT '');
        """)
    # The remaining regular app tables are created by new startup.
kid="abcdef0123456789";readid="abcdef0123456788";token="tghub_mcp_"+kid+"_"+"A"*43
uid="abcdef0123456787";botid="abcdef0123456786";other="0000000000001111"
old_payload={"target":"-123","text":"already sent"}
encoded=json.dumps(old_payload,ensure_ascii=False,sort_keys=True,separators=(",",":"))
digest=hashlib.sha256(("send\x00"+encoded).encode()).hexdigest()
def k(c,id,workspace,name,role,kind,caps,enabled=1):
    c.execute("INSERT INTO mcp_keys(id,workspace,name,role,key_hash,caps,enabled,revision,created,updated,actor_kind,standing_targets) VALUES(?,?,?,?,?,?,?,4,?,?,?,?)",(id,workspace,name,role,mcp_store._hash(token) if id==kid else "qa",json.dumps(sorted(caps)),enabled,db.utcnow(),db.utcnow(),kind,'["-123"]' if role=="send" else "[]"))
with sqlite3.connect(db.DB) as c:
    c.execute("INSERT INTO workspaces(id,created) VALUES(?,?)",(other,db.utcnow()))
    c.execute("INSERT INTO mcp_services(workspace,enabled) VALUES('main',1)")
    k(c,kid,"main","legacy sender","send","mcp",mcp_store.SEND_CAPS|{"private_read"})
    k(c,readid,"main","legacy read","read","mcp",mcp_store.READ_CAPS)
    k(c,uid,"main","web","send","web_ai",mcp_store.SEND_CAPS|{"private_read"})
    k(c,botid,"main","bot","manage","bot_ai",{"archive_read","downloads"},0)
    k(c,"abcdef0123456785",other,"other web","send","web_ai",mcp_store.SEND_CAPS)
    k(c,"abcdef0123456784",other,"other bot","send","bot_ai",mcp_store.SEND_CAPS)
    for w in ("main",other):c.execute("INSERT INTO ai_services(workspace,base_url,api_key,model,updated) VALUES(?,?,?,?,?)",(w,"https://example.invalid/v1","test-provider-secret","qa",db.utcnow()))
    now=time.time()
    for idx,status,op in ((1,"done","old_direct_op_123"),(2,"executing","old_uncertain_123"),(3,"pending","")):
        c.execute("INSERT INTO mcp_approvals(id,workspace,key_id,key_revision,action,payload,payload_hash,status,created,expires,updated,result,subject,direct_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(str(idx)*32,"main",kid,4,"send",encoded if status!="done" else "",digest,status,now,now+300,now,"sent" if status=="done" else "","","" if status=="pending" else op))

db.init()
key=mcp_store.authenticate(token)
assert key["role"]=="manage" and key["reauthorize_required"] and key["revision"]==5
assert "message_send" not in key["capabilities"] and "private_read" in key["capabilities"]
assert {r["name"]:r["role"] for r in mcp_store.service_settings("main")["keys"]}=={"legacy sender":"manage","legacy read":"read"}
main=ai_store.settings("main")
assert main["role"]=="manage" and main["capabilities"]==["archive_read","downloads"]
assert main["max_output_tokens"]==0 and main["question_timeout_seconds"]==300
assert main["web_enabled"] and not main["bot_enabled"] and main["has_key"] and "重新授予" in main["migration_notice"]
assert ai_store.settings(other)["role"]=="manage" and "message_send" not in ai_store.settings(other)["capabilities"]
assert ai_store.provider("main")["api_key"]=="test-provider-secret"
with db.conn() as c:
    states={r["id"]:r["status"] for r in c.execute("SELECT id,status FROM mcp_approvals")}
assert list(states.values())==["done","uncertain","revoked"] or states=={"1"*32:"done","2"*32:"uncertain","3"*32:"revoked"}
# Repeated startup must not repeatedly downgrade a deliberately regranted role.
try:mcp_store.update_key("main",kid,role="send")
except mcp_store.AccessError:pass
else:raise AssertionError("unsafe inherited direct send")
mcp_store.update_key("main",kid,role="send",authorized_highest=True)
key=mcp_store.authenticate(token)
assert key["role"]=="send" and not key["reauthorize_required"]
same=mcp_store.reserve_direct(key,"send",old_payload,"old_direct_op_123")
assert same["previous"]["status"]=="done"
same=mcp_store.reserve_direct(key,"send",old_payload,"old_uncertain_123")
assert same["previous"]["status"]=="uncertain"
# Legacy executing and pending records cannot be executed as new operations.
try:mcp_store.operation_guard({"id":"2"*32,"workspace":"main","key_id":kid,"key_revision":4,"action":"send","payload":old_payload})
except mcp_store.AccessError:pass
else:raise AssertionError("old operation replay")
db.init();assert mcp_store.authenticate(token)["role"]=="send"
assert ai_store.settings("main")["role"]=="manage"
print("PASS 1.1.0 upgrade: old send downgraded, roles intersected, entry flags and provider preserved, no replay, admin regrant remains after restart")
