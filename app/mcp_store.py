"""Global registry for scoped MCP credentials and durable direct-operation reservations.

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
    optional={"private_read"}|({"private_send"} if role=="send" else set())
    if not values<=PRESETS[role]|optional:raise AccessError("能力范围超出所选权限级别")
    if "private_send" in values and "message_send" not in values:raise AccessError("私聊发送必须同时授予消息发送权限")
    return sorted(values)
def resolved_caps(row):
    try:return validate_caps(row["role"],json.loads(row["caps"]) if row["caps"] else None)
    except (TypeError,ValueError,AccessError):return []
TOKEN_RE=re.compile(r"tghub_mcp_([0-9a-f]{16})_[A-Za-z0-9_-]{43}")
MAX_KEYS=20
APPROVAL_SECONDS=300
MAX_PENDING=5
MAX_REQUESTS_PER_MINUTE=6000

class AccessError(Exception):pass
class AdminPasswordRequired(AccessError):pass

def init(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS mcp_services(
        workspace TEXT PRIMARY KEY REFERENCES workspaces(id) ON DELETE CASCADE,
        enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0,1)),
        requests_per_minute INTEGER NOT NULL DEFAULT 0 CHECK(requests_per_minute BETWEEN 0 AND 6000),
        rate_revision INTEGER NOT NULL DEFAULT 0);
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
    service_columns={r["name"] for r in c.execute("PRAGMA table_info(mcp_services)")}
    if "requests_per_minute" not in service_columns:
        c.execute("ALTER TABLE mcp_services ADD COLUMN requests_per_minute INTEGER NOT NULL DEFAULT 0 CHECK(requests_per_minute BETWEEN 0 AND 6000)")
    if "rate_revision" not in service_columns:
        c.execute("ALTER TABLE mcp_services ADD COLUMN rate_revision INTEGER NOT NULL DEFAULT 0")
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
    if "reauthorize_required" not in {r["name"] for r in c.execute("PRAGMA table_info(mcp_keys)")} :
        c.execute("ALTER TABLE mcp_keys ADD COLUMN reauthorize_required INTEGER NOT NULL DEFAULT 0")
    migrate_permissions(c)
    migrate_private_send(c)

def purge(c,wid):
    c.execute("DELETE FROM ai_profiles WHERE workspace=?",(wid,))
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
    return {**{k:row[k] for k in ("id","name","role","enabled","created","updated")},"capabilities":resolved_caps(row),"reauthorize_required":bool(row["reauthorize_required"])}

def _revoke(c,wid,kid=None):
    sql="UPDATE mcp_approvals SET status='revoked',payload='',updated=? WHERE workspace=? AND status='pending'"
    args=(time.time(),wid)
    if kid:sql+=" AND key_id=?";args+=(kid,)
    c.execute(sql,args)

def service_settings(wid):
    with db.conn() as c:
        _active(c,wid)
        row=c.execute("SELECT enabled,requests_per_minute FROM mcp_services WHERE workspace=?",(wid,)).fetchone()
        keys=[_public(r) for r in c.execute("SELECT * FROM mcp_keys WHERE workspace=? AND actor_kind='mcp' ORDER BY created DESC,id",(wid,))]
    return {"enabled":bool(row and row["enabled"]),"requests_per_minute":row["requests_per_minute"] if row else 0,"keys":keys}

def set_service(wid,enabled=None,requests_per_minute=None):
    if enabled is not None and type(enabled) is not bool:raise AccessError("无效的启用状态")
    if requests_per_minute is not None and (type(requests_per_minute) is not int or not 0<=requests_per_minute<=MAX_REQUESTS_PER_MINUTE):
        raise AccessError("请求速率须为0–6000的整数")
    if enabled is None and requests_per_minute is None:raise AccessError("没有需要保存的设置")
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");_active(c,wid)
        row=c.execute("SELECT enabled,requests_per_minute,rate_revision FROM mcp_services WHERE workspace=?",(wid,)).fetchone()
        old_enabled=bool(row and row["enabled"]);old_rate=row["requests_per_minute"] if row else 0
        new_enabled=old_enabled if enabled is None else enabled
        new_rate=old_rate if requests_per_minute is None else requests_per_minute
        revision=(row["rate_revision"] if row else 0)+int(new_rate!=old_rate)
        if not row or (new_enabled,new_rate)!=(old_enabled,old_rate):
            c.execute("""INSERT INTO mcp_services(workspace,enabled,requests_per_minute,rate_revision) VALUES(?,?,?,?)
                ON CONFLICT(workspace) DO UPDATE SET enabled=excluded.enabled,requests_per_minute=excluded.requests_per_minute,rate_revision=excluded.rate_revision""",
                (wid,int(new_enabled),new_rate,revision))
        # Rate changes never modify capability permissions, reservations or key revisions.
        if enabled is False:
            c.execute("UPDATE mcp_keys SET standing_targets='[]',revision=revision+1 WHERE workspace=? AND actor_kind='mcp'",(wid,))
            c.execute("UPDATE mcp_approvals SET status='revoked',payload='',updated=? WHERE workspace=? AND status='pending' AND key_id IN(SELECT id FROM mcp_keys WHERE actor_kind='mcp' AND workspace=?)",(time.time(),wid,wid))
    return {"enabled":new_enabled,"requests_per_minute":new_rate}

def set_enabled(wid,enabled):
    return set_service(wid,enabled=enabled)

def create_key(wid,name,role="read",capabilities=None,*,authorized_highest=False):
    if role=="send" and not authorized_highest:raise AdminPasswordRequired("新增最高权限需要管理员密码")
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

def update_key(wid,kid,name=None,role=None,enabled=None,capabilities=None,*,authorized_highest=False):
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");_active(c,wid)
        row=c.execute("SELECT * FROM mcp_keys WHERE workspace=? AND actor_kind='mcp' AND id=?",(wid,kid)).fetchone()
        if not row:raise AccessError("密钥不存在")
        name=_name(name) if name is not None else row["name"]
        role=role if role is not None else row["role"]
        enabled=int(enabled) if enabled is not None else row["enabled"]
        caps=validate_caps(role,capabilities if capabilities is not None else (resolved_caps(row) if role==row["role"] else None))
        # Compare against the current row under the same write lock. A stale
        # browser cannot silently restore permissions that another session revoked.
        expands=role=="send" and (row["role"]!="send" or bool(set(caps)-set(resolved_caps(row))) or (enabled and (not row["enabled"] or row["reauthorize_required"])))
        if expands and not authorized_highest:raise AdminPasswordRequired("新增最高权限需要管理员密码")
        if c.execute("SELECT 1 FROM mcp_keys WHERE workspace=? AND actor_kind='mcp' AND name=? AND id<>?",(wid,name,kid)).fetchone():raise AccessError("已有同名密钥")
        changed=(name,role,enabled,caps)!=(row["name"],row["role"],row["enabled"],resolved_caps(row))
        auth_changed=(role,enabled,caps)!=(row["role"],row["enabled"],resolved_caps(row))
        if changed:
            c.execute("UPDATE mcp_keys SET name=?,role=?,enabled=?,caps=?,reauthorize_required=CASE WHEN ?=1 THEN 0 ELSE reauthorize_required END,revision=revision+?,updated=? WHERE id=?",(name,role,enabled,json.dumps(caps),int(role=="send" and authorized_highest),int(auth_changed),db.utcnow(),kid))
            if auth_changed:
                if not enabled or role!="send" or "message_send" not in caps:c.execute("UPDATE mcp_keys SET standing_targets='[]' WHERE id=?",(kid,))
                _revoke(c,wid,kid)
        return _public(c.execute("SELECT * FROM mcp_keys WHERE id=?",(kid,)).fetchone())

def rotate_key(wid,kid,*,authorized_highest=False):
    token=_secret(kid)
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");_active(c,wid)
        row=c.execute("SELECT * FROM mcp_keys WHERE workspace=? AND id=? AND actor_kind='mcp'",(wid,kid)).fetchone()
        if not row:raise AccessError("密钥不存在")
        if row["role"]=="send" and not authorized_highest:raise AccessError("轮换消息发送密钥需要管理员密码")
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
    return c.execute("""SELECT k.*,COALESCE(s.requests_per_minute,0) AS requests_per_minute,COALESCE(s.rate_revision,0) AS rate_revision FROM mcp_keys k LEFT JOIN mcp_services s ON s.workspace=k.workspace
        JOIN workspaces w ON w.id=k.workspace AND w.state='active' WHERE k.id=? AND k.enabled=1 AND (k.actor_kind<>'mcp' OR s.enabled=1)""",(kid,)).fetchone()

def authenticate(token):
    if not isinstance(token,str) or len(token)>100:return None
    match=TOKEN_RE.fullmatch(token)
    if not match:return None
    with db.conn() as c:row=_key(c,match[1])
    if not row or row["actor_kind"]!="mcp" or not secrets.compare_digest(row["key_hash"],_hash(token)):return None
    return {**{k:row[k] for k in ("id","workspace","name","role","revision","requests_per_minute","rate_revision")},"capabilities":resolved_caps(row),"reauthorize_required":bool(row["reauthorize_required"])}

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


def migrate_permissions(c):
    """One-time 1.1.0 -> 1.1.1 migration, never infer direct-send consent."""
    c.execute("CREATE TABLE IF NOT EXISTS mcp_policy(version INTEGER PRIMARY KEY)")
    if c.execute("SELECT 1 FROM mcp_policy WHERE version=111").fetchone():return
    # The previous send role required per-operation approval or a limited
    # allowlist. Broad direct send is a NEW permission, not inherited.
    for row in c.execute("SELECT * FROM mcp_keys WHERE role='send' AND actor_kind='mcp'").fetchall():
        caps=sorted(set(resolved_caps(row))&(MANAGE_CAPS|{"private_read"}))
        c.execute("UPDATE mcp_keys SET role='manage',caps=?,standing_targets='[]',reauthorize_required=1,revision=revision+1 WHERE id=?",(json.dumps(caps),row["id"]))
    # AI entry enablement stays independent. Merge both old role/capability
    # sets conservatively, treating an absent entry as the default read role.
    for wid, in c.execute("SELECT DISTINCT workspace FROM mcp_keys WHERE actor_kind IN ('web_ai','bot_ai')").fetchall():
        rows={r["actor_kind"]:r for r in c.execute("SELECT * FROM mcp_keys WHERE workspace=? AND actor_kind IN ('web_ai','bot_ai')",(wid,))}
        roles=[rows[k]["role"] if k in rows else "read" for k in ("web_ai","bot_ai")]
        caps=[set(resolved_caps(rows[k])) if k in rows else set(READ_CAPS) for k in ("web_ai","bot_ai")]
        role=min(roles,key=lambda r:ROLES[r])
        needs_send="send" in roles
        if role=="send":role="manage"
        common=sorted(caps[0]&caps[1]&(PRESETS[role]|{"private_read"}))
        notice="旧版网页与机器人权限已按共同范围合并。"
        if needs_send:notice+="旧消息发送权限需管理员重新授予。"
        c.execute("INSERT INTO ai_services(workspace,role,caps,migration_notice) VALUES(?,?,?,?) ON CONFLICT(workspace) DO UPDATE SET role=excluded.role,caps=excluded.caps,migration_notice=excluded.migration_notice",(wid,role,json.dumps(common),notice))
        for row in rows.values():
            c.execute("UPDATE mcp_keys SET role=?,caps=?,standing_targets='[]',reauthorize_required=?,revision=revision+1 WHERE id=?",(role,json.dumps(common),int(needs_send),row["id"]))
    c.execute("UPDATE mcp_approvals SET status='revoked',payload='',updated=? WHERE status='pending'",(time.time(),))
    c.execute("UPDATE mcp_approvals SET status='uncertain',payload='',updated=? WHERE status='executing'",(time.time(),))
    c.execute("INSERT INTO mcp_policy VALUES(111)")

def migrate_private_send(c):
    """New optional capability must never be inherited from old config."""
    if c.execute("SELECT 1 FROM mcp_policy WHERE version=11511").fetchone():return
    for row in c.execute("SELECT id,workspace,caps FROM mcp_keys").fetchall():
        try:caps=json.loads(row["caps"] or "[]")
        except (ValueError,TypeError):continue
        if isinstance(caps,list) and "private_send" in caps:
            c.execute("UPDATE mcp_keys SET caps=?,revision=revision+1 WHERE id=?",(json.dumps([x for x in caps if x!="private_send"]),row["id"]))
            _revoke(c,row["workspace"],row["id"])
    for row in c.execute("SELECT workspace,caps FROM ai_services").fetchall():
        try:caps=json.loads(row["caps"] or "[]")
        except (ValueError,TypeError):continue
        if isinstance(caps,list) and "private_send" in caps:
            c.execute("UPDATE ai_services SET caps=? WHERE workspace=?",(json.dumps([x for x in caps if x!="private_send"]),row["workspace"]))
    c.execute("INSERT INTO mcp_policy VALUES(11511)")

def _operation_caps(action,payload):
    # Direct text only may target a positive private user/Bot. Forward and
    # existing automation activation remain restricted to negative group IDs.
    group=lambda value:isinstance(value,str) and bool(re.fullmatch(r"-[1-9]\d{0,18}",value))
    private=lambda value:isinstance(value,str) and bool(re.fullmatch(r"[1-9]\d{0,18}",value))
    if action=="send":
        target=payload.get("target")
        if private(target):return {"message_send","private_send"}
        if group(target):return {"message_send"}
    elif action=="forward" and group(payload.get("source")) and group(payload.get("target")):return {"message_send"}
    elif action=="enable":
        snapshot=payload.get("snapshot")
        if isinstance(snapshot,dict) and group(snapshot.get("target")) and (payload.get("kind")=="schedule" or (payload.get("kind")=="forward" and group(snapshot.get("source")))):
            return {"message_send"}
    raise AccessError("操作目标未获授权")

def reserve_direct(key,action,payload,operation_id):
    """Commit a unique operation reservation before effects; never retry uncertain delivery."""
    if action not in ("send","forward","enable") or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}",operation_id):raise AccessError("操作编号无效")
    required=_operation_caps(action,payload)
    wid=key["workspace"];kid=key["id"];subject=key.get("subject","");now=time.time()
    encoded=json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    if len(encoded.encode())>20000:raise AccessError("操作内容过大")
    digest=_hash(action+"\x00"+encoded);aid=secrets.token_hex(16)
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");current=_key(c,kid)
        if not current or not _subject_allowed(c,current,subject) or current["workspace"]!=wid or current["revision"]!=key["revision"] or current["role"]!="send" or not required<=set(resolved_caps(current)) or current["reauthorize_required"]:
            raise AccessError("消息发送权限已变化")
        old=c.execute("SELECT * FROM mcp_approvals WHERE key_id=? AND subject=? AND direct_id=?",(kid,subject,operation_id)).fetchone()
        if old:
            if old["payload_hash"]!=digest:raise AccessError("操作编号已用于其他内容")
            return {"previous":_operation_public(old)}
        # Preserve original durable ledger, including old completed sends.
        c.execute("DELETE FROM mcp_approvals WHERE workspace=? AND updated<? AND status<>'pending'",(wid,now-30*86400))
        c.execute("""INSERT INTO mcp_approvals(id,workspace,key_id,key_revision,action,payload,payload_hash,status,created,expires,updated,subject,direct_id)
            VALUES(?,?,?,?,?,?,?,'executing',?,?,?,?,?)""",(aid,wid,kid,key["revision"],action,encoded,digest,now,now+300,now,subject,operation_id))
    return {"claim":{"id":aid,"workspace":wid,"key_id":kid,"key_revision":key["revision"],"action":action,"payload":payload}}

def _operation_public(row):
    state=row["status"]
    if state=="executing" and row["expires"]<time.time():state="uncertain"
    return {"id":row["id"],"status":state,"result":row["result"]}

def operation_status(key,aid):
    with db.conn() as c:
        row=c.execute("SELECT * FROM mcp_approvals WHERE id=? AND workspace=? AND key_id=? AND subject=? AND direct_id<>''",(aid,key["workspace"],key["id"],key.get("subject",""))).fetchone()
    if not row:raise AccessError("操作不存在")
    return _operation_public(row)

def operation_guard(claim):
    required=_operation_caps(claim["action"],claim["payload"])
    encoded=json.dumps(claim["payload"],ensure_ascii=False,sort_keys=True,separators=(",",":"))
    with db.conn() as c:
        key=_key(c,claim["key_id"])
        row=c.execute("SELECT * FROM mcp_approvals WHERE id=? AND workspace=?",(claim["id"],claim["workspace"])).fetchone()
        valid=bool(row and key and _subject_allowed(c,key,row["subject"]))
    if not valid or row["status"]!="executing" or not row["direct_id"] or row["expires"]<=time.time() or row["key_id"]!=claim["key_id"] or row["key_revision"]!=claim["key_revision"] or row["action"]!=claim["action"] or row["payload_hash"]!=_hash(claim["action"]+"\x00"+encoded) or key["workspace"]!=claim["workspace"] or key["role"]!="send" or not required<=set(resolved_caps(key)) or key["reauthorize_required"] or key["revision"]!=claim["key_revision"]:
        raise AccessError("操作或权限已变化，不会继续执行")
    return {"role":key["role"],"capabilities":resolved_caps(key),"workspace":key["workspace"],"reauthorize_required":bool(key["reauthorize_required"])}

def finish_operation(claim,status,result):
    if status not in ("done","failed","uncertain"):raise ValueError("invalid operation state")
    with db.conn() as c:
        c.execute("UPDATE mcp_approvals SET status=?,result=?,payload='',updated=? WHERE id=? AND workspace=? AND status='executing'",(status,str(result)[:300],time.time(),claim["id"],claim["workspace"]))
    return {"id":claim["id"],"status":status,"result":str(result)[:300]}
