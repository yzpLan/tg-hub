"""Global registry for scoped MCP credentials and one-use human approvals.

Only key hashes are persisted. Every lookup is scoped by the server's immutable
workspace ID; no caller-provided workspace selector is accepted on /mcp.
"""
import hashlib,json,re,secrets,time,sys
from app import db

ROLES={"read":1,"manage":2,"send":3}
READ_CAPS={"archive_read","telegram_read","status_read"}
MANAGE_CAPS=READ_CAPS|{"downloads","archive_manage","automation_manage"}
SEND_CAPS=MANAGE_CAPS|{"message_send"}
PRESETS={"read":READ_CAPS,"manage":MANAGE_CAPS,"send":SEND_CAPS}
def default_caps(role):return sorted(PRESETS[role])
def validate_caps(role,caps):
    if role not in PRESETS:raise AccessError("无效的权限")
    if caps is None:return default_caps(role)
    if not isinstance(caps,list) or any(not isinstance(x,str) for x in caps):raise AccessError("无效的能力范围")
    values=set(caps)
    if not values<=PRESETS[role]|{"private_read"}:raise AccessError("能力范围超出所选权限级别")
    return sorted(values)
def resolved_caps(row):
    try:return validate_caps(row["role"],json.loads(row["caps"]) if row["caps"] else None)
    except (TypeError,ValueError,AccessError):return []
TOKEN_RE=re.compile(r"tghub_mcp_([0-9a-f]{16})_[A-Za-z0-9_-]{43}")
MAX_KEYS=20
APPROVAL_SECONDS=300
MAX_PENDING=5

class AccessError(Exception):pass

def init(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS mcp_services(
        workspace TEXT PRIMARY KEY REFERENCES workspaces(id) ON DELETE CASCADE,
        enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0,1)));
    CREATE TABLE IF NOT EXISTS mcp_keys(
        id TEXT PRIMARY KEY,workspace TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        name TEXT NOT NULL,role TEXT NOT NULL CHECK(role IN ('read','manage','send')),
        key_hash TEXT NOT NULL,caps TEXT NOT NULL DEFAULT '',enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
        revision INTEGER NOT NULL DEFAULT 1,created TEXT NOT NULL,updated TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS mcp_key_workspace ON mcp_keys(workspace);
    CREATE TABLE IF NOT EXISTS mcp_approvals(
        id TEXT PRIMARY KEY,workspace TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        key_id TEXT NOT NULL REFERENCES mcp_keys(id) ON DELETE CASCADE,key_revision INTEGER NOT NULL,
        action TEXT NOT NULL,payload TEXT NOT NULL,payload_hash TEXT NOT NULL,
        status TEXT NOT NULL,created REAL NOT NULL,expires REAL NOT NULL,updated REAL NOT NULL,
        result TEXT NOT NULL DEFAULT '');
    CREATE INDEX IF NOT EXISTS mcp_approval_workspace ON mcp_approvals(workspace,created);
    """)
    if "caps" not in {r["name"] for r in c.execute("PRAGMA table_info(mcp_keys)")}:
        c.execute("ALTER TABLE mcp_keys ADD COLUMN caps TEXT NOT NULL DEFAULT ''")

    if "actor_kind" not in {r["name"] for r in c.execute("PRAGMA table_info(mcp_keys)")} :
        c.execute("ALTER TABLE mcp_keys ADD COLUMN actor_kind TEXT NOT NULL DEFAULT 'mcp'")
    if "subject" not in {r["name"] for r in c.execute("PRAGMA table_info(mcp_approvals)")} :
        c.execute("ALTER TABLE mcp_approvals ADD COLUMN subject TEXT NOT NULL DEFAULT ''")
    if "standing_targets" not in {r["name"] for r in c.execute("PRAGMA table_info(mcp_keys)")} :
        c.execute("ALTER TABLE mcp_keys ADD COLUMN standing_targets TEXT NOT NULL DEFAULT '[]'")
    if "direct_id" not in {r["name"] for r in c.execute("PRAGMA table_info(mcp_approvals)")} :
        c.execute("ALTER TABLE mcp_approvals ADD COLUMN direct_id TEXT NOT NULL DEFAULT ''")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS mcp_direct_id ON mcp_approvals(key_id,subject,direct_id) WHERE direct_id<>''")
    from app import ai_store
    ai_store.init(c)

def purge(c,wid):
    c.execute("DELETE FROM ai_services WHERE workspace=?",(wid,))
    c.execute("DELETE FROM mcp_approvals WHERE workspace=?",(wid,))
    c.execute("DELETE FROM mcp_keys WHERE workspace=?",(wid,))
    c.execute("DELETE FROM mcp_services WHERE workspace=?",(wid,))
    c.execute("DELETE FROM mcp_approvals WHERE workspace=?",(wid,))

def _active(c,wid):
    if not c.execute("SELECT 1 FROM workspaces WHERE id=? AND state='active'",(wid,)).fetchone():
        raise AccessError("工作空间不存在或未启用")

def _name(name):
    name=name.strip()
    if not name or len(name)>60 or any(ord(ch)<32 or ord(ch)==127 for ch in name):
        raise AccessError("密钥名称须为1–60个可见字符")
    return name

def _secret(kid):
    return "tghub_mcp_"+kid+"_"+secrets.token_urlsafe(32)

def _hash(token):return hashlib.sha256(token.encode()).hexdigest()

def _public(row):
    return {**{k:row[k] for k in ("id","name","role","enabled","created","updated")},"capabilities":resolved_caps(row),"standing_targets":standing_targets(row)}

def _revoke(c,wid,kid=None):
    sql="UPDATE mcp_approvals SET status='revoked',payload='',updated=? WHERE workspace=? AND status='pending'"
    args=(time.time(),wid)
    if kid:sql+=" AND key_id=?";args+=(kid,)
    c.execute(sql,args)

def service_settings(wid):
    with db.conn() as c:
        _active(c,wid)
        row=c.execute("SELECT enabled FROM mcp_services WHERE workspace=?",(wid,)).fetchone()
        keys=[_public(r) for r in c.execute("SELECT * FROM mcp_keys WHERE workspace=? AND actor_kind='mcp' ORDER BY created DESC,id",(wid,))]
    return {"enabled":bool(row and row["enabled"]),"keys":keys,"approvals":list_approvals(wid)}

def set_enabled(wid,enabled):
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");_active(c,wid)
        c.execute("INSERT INTO mcp_services(workspace,enabled) VALUES(?,?) ON CONFLICT(workspace) DO UPDATE SET enabled=excluded.enabled",(wid,int(enabled)))
        if not enabled:
            c.execute("UPDATE mcp_keys SET standing_targets='[]',revision=revision+1 WHERE workspace=? AND actor_kind='mcp'",(wid,))
            c.execute("UPDATE mcp_approvals SET status='revoked',payload='',updated=? WHERE workspace=? AND status='pending' AND key_id IN(SELECT id FROM mcp_keys WHERE actor_kind='mcp' AND workspace=?)",(time.time(),wid,wid))
    return {"enabled":enabled}

def create_key(wid,name,role="read",capabilities=None):
    name=_name(name)
    caps=validate_caps(role,capabilities)
    kid=secrets.token_hex(8);token=_secret(kid);now=db.utcnow()
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");_active(c,wid)
        if c.execute("SELECT COUNT(*) FROM mcp_keys WHERE workspace=? AND actor_kind='mcp'",(wid,)).fetchone()[0]>=MAX_KEYS:raise AccessError("密钥数量已达上限")
        if c.execute("SELECT 1 FROM mcp_keys WHERE workspace=? AND actor_kind='mcp' AND name=?",(wid,name)).fetchone():raise AccessError("已有同名密钥")
        c.execute("INSERT INTO mcp_keys(id,workspace,name,role,key_hash,caps,created,updated) VALUES(?,?,?,?,?,?,?,?)",(kid,wid,name,role,_hash(token),json.dumps(caps),now,now))
        row=c.execute("SELECT * FROM mcp_keys WHERE id=?",(kid,)).fetchone()
    return {**_public(row),"token":token}

def update_key(wid,kid,name=None,role=None,enabled=None,capabilities=None):
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");_active(c,wid)
        row=c.execute("SELECT * FROM mcp_keys WHERE workspace=? AND actor_kind='mcp' AND id=?",(wid,kid)).fetchone()
        if not row:raise AccessError("密钥不存在")
        name=_name(name) if name is not None else row["name"]
        role=role if role is not None else row["role"]
        enabled=int(enabled) if enabled is not None else row["enabled"]
        caps=validate_caps(role,capabilities if capabilities is not None else (resolved_caps(row) if role==row["role"] else None))
        if c.execute("SELECT 1 FROM mcp_keys WHERE workspace=? AND actor_kind='mcp' AND name=? AND id<>?",(wid,name,kid)).fetchone():raise AccessError("已有同名密钥")
        changed=(name,role,enabled,caps)!=(row["name"],row["role"],row["enabled"],resolved_caps(row))
        auth_changed=(role,enabled,caps)!=(row["role"],row["enabled"],resolved_caps(row))
        if changed:
            c.execute("UPDATE mcp_keys SET name=?,role=?,enabled=?,caps=?,revision=revision+?,updated=? WHERE id=?",(name,role,enabled,json.dumps(caps),int(auth_changed),db.utcnow(),kid))
            if auth_changed:
                if not enabled or role!="send" or "message_send" not in caps:c.execute("UPDATE mcp_keys SET standing_targets='[]' WHERE id=?",(kid,))
                _revoke(c,wid,kid)
        return _public(c.execute("SELECT * FROM mcp_keys WHERE id=?",(kid,)).fetchone())

def rotate_key(wid,kid):
    token=_secret(kid)
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");_active(c,wid)
        if not c.execute("UPDATE mcp_keys SET key_hash=?,standing_targets='[]',revision=revision+1,updated=? WHERE workspace=? AND actor_kind='mcp' AND id=?",(_hash(token),db.utcnow(),wid,kid)).rowcount:
            raise AccessError("密钥不存在")
        _revoke(c,wid,kid)
        row=c.execute("SELECT * FROM mcp_keys WHERE id=?",(kid,)).fetchone()
    return {**_public(row),"token":token}

def delete_key(wid,kid):
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");_active(c,wid)
        if not c.execute("SELECT 1 FROM mcp_keys WHERE workspace=? AND id=? AND actor_kind='mcp'",(wid,kid)).fetchone():raise AccessError("密钥不存在")
        c.execute("DELETE FROM mcp_approvals WHERE workspace=? AND key_id=?",(wid,kid))
        if not c.execute("DELETE FROM mcp_keys WHERE workspace=? AND id=?",(wid,kid)).rowcount:raise AccessError("密钥不存在")
    return {"ok":True}

def _key(c,kid):
    return c.execute("""SELECT k.* FROM mcp_keys k LEFT JOIN mcp_services s ON s.workspace=k.workspace
        JOIN workspaces w ON w.id=k.workspace AND w.state='active' WHERE k.id=? AND k.enabled=1 AND (k.actor_kind<>'mcp' OR s.enabled=1)""",(kid,)).fetchone()

def authenticate(token):
    if not isinstance(token,str) or len(token)>100:return None
    match=TOKEN_RE.fullmatch(token)
    if not match:return None
    with db.conn() as c:row=_key(c,match[1])
    if not row or row["actor_kind"]!="mcp" or not secrets.compare_digest(row["key_hash"],_hash(token)):return None
    return {**{k:row[k] for k in ("id","workspace","name","role","revision")},"capabilities":resolved_caps(row),"standing_targets":standing_targets(row)}

def _subject_allowed(c,key,subject):
    kind=key["actor_kind"]
    if kind=="mcp":return subject==""
    if kind=="web_ai":
        return bool(re.fullmatch(r"[0-9a-f]{64}",subject) and c.execute("SELECT 1 FROM sessions WHERE token=? AND expires>?",(subject,time.time())).fetchone())
    if kind=="bot_ai":
        module=sys.modules.get("app.db" if key["workspace"]=="main" else "_tghub_workspace_"+key["workspace"]+".db")
        if not module:return False
        cfg=module.settings()
        return cfg["bot_enabled"] and subject.isdigit() and int(subject) in cfg["allowed_ids"]
    return False

def _state(row):
    status=row["status"]
    if row["expires"]<time.time():
        if status=="pending":status="expired"
        elif status=="executing":status="uncertain"
    return status

def _approval_public(row,review=False):
    state=_state(row)
    out={k:row[k] for k in ("id","action","created","expires","updated","key_id")}
    out["status"]=state
    out["standing_authorization"]=bool(row["direct_id"])
    out["result"]=row["result"]
    if review:
        out["key_name"]=row["key_name"] if "key_name" in row.keys() else ""
        if row["subject"] and row["subject"].isdigit():out["key_name"]+=" · 用户 "+row["subject"]
        if state=="pending":out["preview"]=json.loads(row["payload"])
    return out

def list_approvals(wid):
    with db.conn() as c:
        rows=c.execute("""SELECT a.*,k.name key_name FROM mcp_approvals a JOIN mcp_keys k ON k.id=a.key_id
            WHERE a.workspace=? ORDER BY a.created DESC LIMIT 30""",(wid,)).fetchall()
    return [_approval_public(r,True) for r in rows]

def approval_status(key,aid):
    with db.conn() as c:
        row=c.execute("SELECT * FROM mcp_approvals WHERE id=? AND workspace=? AND key_id=? AND subject=?",(aid,key["workspace"],key["id"],key.get("subject",""))).fetchone()
    if not row:raise AccessError("审批请求不存在")
    return _approval_public(row)

def create_approval(key,action,payload):
    wid=key["workspace"];kid=key["id"];subject=key.get("subject","");now=time.time()
    payload=json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    if len(payload.encode())>20000:raise AccessError("审批内容过大")
    digest=_hash(action+"\x00"+payload);aid=secrets.token_hex(16)
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");current=_key(c,kid)
        if not current or not _subject_allowed(c,current,subject) or current["workspace"]!=wid or current["revision"]!=key["revision"] or (current["role"]!="send" or "message_send" not in resolved_caps(current)):raise AccessError("权限已变化")
        # Lazy retention only on actual approval submission, never background.
        c.execute("UPDATE mcp_approvals SET status='expired',payload='',updated=? WHERE key_id=? AND status='pending' AND expires<=?",(now,kid,now))
        c.execute("DELETE FROM mcp_approvals WHERE workspace=? AND updated<? AND status<>'pending'",(wid,now-30*86400))
        existing=c.execute("SELECT * FROM mcp_approvals WHERE key_id=? AND status='pending' AND payload_hash=? AND expires>? AND subject=?",(kid,digest,now,subject)).fetchone()
        if existing:return _approval_public(existing)
        if c.execute("SELECT COUNT(*) FROM mcp_approvals WHERE key_id=? AND status='pending' AND expires>?",(kid,now)).fetchone()[0]>=MAX_PENDING:
            raise AccessError("待审批请求过多，请先处理")
        c.execute("INSERT INTO mcp_approvals(id,workspace,key_id,key_revision,action,payload,payload_hash,status,created,expires,updated,subject) VALUES(?,?,?,?,?,?,?,'pending',?,?,?,?)",(aid,wid,kid,key["revision"],action,payload,digest,now,now+APPROVAL_SECONDS,now,subject))
        return _approval_public(c.execute("SELECT * FROM mcp_approvals WHERE id=?",(aid,)).fetchone())

def claim_approval(wid,aid):
    now=time.time()
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        row=c.execute("SELECT * FROM mcp_approvals WHERE workspace=? AND id=?",(wid,aid)).fetchone()
        if not row or row["status"]!="pending" or row["expires"]<=now:raise AccessError("审批已处理、过期或不存在")
        current=_key(c,row["key_id"])
        if not current or not _subject_allowed(c,current,row["subject"]) or current["workspace"]!=wid or (current["role"]!="send" or "message_send" not in resolved_caps(current)) or current["revision"]!=row["key_revision"]:raise AccessError("密钥权限已变化")
        if not secrets.compare_digest(row["payload_hash"],_hash(row["action"]+"\x00"+row["payload"])):raise AccessError("审批内容已变化")
        if not c.execute("UPDATE mcp_approvals SET status='executing',updated=? WHERE id=? AND status='pending'",(now,aid)).rowcount:raise AccessError("审批已处理")
    return {"id":aid,"workspace":wid,"key_id":row["key_id"],"key_revision":row["key_revision"],"action":row["action"],"payload":json.loads(row["payload"])}

def approval_guard(claim):
    with db.conn() as c:
        key=_key(c,claim["key_id"])
        row=c.execute("SELECT status,expires,subject,direct_id FROM mcp_approvals WHERE id=? AND workspace=?",(claim["id"],claim["workspace"])).fetchone()
        valid_subject=bool(row and key and _subject_allowed(c,key,row["subject"]) and (not row["direct_id"] or claim["payload"].get("target") in standing_targets(key)))
    if not valid_subject or not row or row["status"]!="executing" or row["expires"]<=time.time() or not key or key["workspace"]!=claim["workspace"] or (key["role"]!="send" or "message_send" not in resolved_caps(key)) or key["revision"]!=claim["key_revision"]:
        raise AccessError("审批或权限已变化，请重新申请")

def finish_approval(claim,status,result):
    if status not in ("done","failed","uncertain"):raise ValueError("invalid approval state")
    with db.conn() as c:
        c.execute("UPDATE mcp_approvals SET status=?,result=?,payload='',updated=? WHERE id=? AND workspace=? AND status='executing'",(status,str(result)[:300],time.time(),claim["id"],claim["workspace"]))
    return {"id":claim["id"],"status":status,"result":str(result)[:300]}

def reject_approval(wid,aid):
    with db.conn() as c:
        if not c.execute("UPDATE mcp_approvals SET status='rejected',payload='',updated=? WHERE id=? AND workspace=? AND status='pending'",(time.time(),aid,wid)).rowcount:
            raise AccessError("审批已处理或不存在")
    return {"ok":True}

def standing_targets(row):
    try:
        if row["role"]!="send" or "message_send" not in resolved_caps(row) or not row["enabled"]:return []
        values=json.loads(row["standing_targets"])
        return _validate_targets(values)
    except (ValueError,TypeError,AccessError,KeyError,IndexError):return []

def _validate_targets(values):
    if not isinstance(values,list) or len(values)>20 or any(not isinstance(x,str) or not re.fullmatch(r"-[1-9]\d{0,18}",x) for x in values):
        raise AccessError("仅允许最多20个明确的群组/频道数字ID，不支持私聊或通配符")
    return sorted(set(values))

def set_standing(wid,kind,kid,targets):
    targets=_validate_targets(targets)
    if kind not in ("mcp","web_ai","bot_ai"):raise AccessError("入口无效")
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");_active(c,wid)
        if kind=="mcp":row=c.execute("SELECT * FROM mcp_keys WHERE workspace=? AND id=? AND actor_kind='mcp'",(wid,kid)).fetchone()
        else:row=c.execute("SELECT * FROM mcp_keys WHERE workspace=? AND actor_kind=?",(wid,kind)).fetchone()
        if not row:raise AccessError("入口或密钥不存在")
        if targets and (not _key(c,row["id"]) or row["role"]!="send" or "message_send" not in resolved_caps(row)):
            raise AccessError("需先启用消息发送权限")
        if targets!=standing_targets(row):
            c.execute("UPDATE mcp_keys SET standing_targets=?,revision=revision+1,updated=? WHERE id=?",(json.dumps(targets),db.utcnow(),row["id"]))
            _revoke(c,wid,row["id"])
        return {"standing_targets":targets}

def reserve_direct(key,action,payload,operation_id):
    """Durable reservation first; never retry a possibly executed operation.
    If the target is not currently allowlisted, return None for human review."""
    if action not in ("send","forward") or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}",operation_id):raise AccessError("直接操作编号无效")
    wid=key["workspace"];kid=key["id"];subject=key.get("subject","");now=time.time()
    target=payload.get("target");encoded=json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    if len(encoded.encode())>20000:raise AccessError("发送内容过大")
    digest=_hash(action+"\x00"+encoded);aid=secrets.token_hex(16)
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");current=_key(c,kid)
        if not current or not _subject_allowed(c,current,subject) or current["workspace"]!=wid or current["revision"]!=key["revision"] or current["role"]!="send" or "message_send" not in resolved_caps(current):
            raise AccessError("权限已变化")
        old=c.execute("SELECT * FROM mcp_approvals WHERE key_id=? AND subject=? AND direct_id=?",(kid,subject,operation_id)).fetchone()
        if old:
            if old["payload_hash"]!=digest:raise AccessError("操作编号已用于其他内容")
            return {"previous":_approval_public(old)}
        if target not in standing_targets(current):return None
        # Keep the same conservative 30-day idempotency history as approvals.
        c.execute("DELETE FROM mcp_approvals WHERE workspace=? AND updated<? AND status<>'pending'",(wid,now-30*86400))
        c.execute("""INSERT INTO mcp_approvals(id,workspace,key_id,key_revision,action,payload,payload_hash,status,created,expires,updated,subject,direct_id)
            VALUES(?,?,?,?,?,?,?,'executing',?,?,?,?,?)""",(aid,wid,kid,key["revision"],action,encoded,digest,now,now+APPROVAL_SECONDS,now,subject,operation_id))
    return {"claim":{"id":aid,"workspace":wid,"key_id":kid,"key_revision":key["revision"],"action":action,"payload":payload}}
