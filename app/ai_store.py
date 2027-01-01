"""Workspace-local AI provider and shared AI policy with independent entry activation."""
import json,re,secrets,time
from urllib.parse import urlsplit,urlunsplit
from app import db,mcp_store

def init(c):
    c.execute("""CREATE TABLE IF NOT EXISTS ai_services(
        workspace TEXT PRIMARY KEY REFERENCES workspaces(id) ON DELETE CASCADE,
        base_url TEXT NOT NULL DEFAULT '',api_key TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',updated TEXT NOT NULL DEFAULT '')""")

    cols={r["name"] for r in c.execute("PRAGMA table_info(ai_services)")}
    for key,default in (("role","read"),("caps",""),("migration_notice","")):
        if key not in cols:c.execute("ALTER TABLE ai_services ADD COLUMN "+key+" TEXT NOT NULL DEFAULT '"+default+"'")

def endpoint(value):
    v=value.strip().rstrip("/")
    if not v:return ""
    try:
        u=urlsplit(v)
        if u.scheme not in ("https","http") or not u.hostname or u.username or u.password or u.query or u.fragment or not u.port is None and not 1<=u.port<=65535:raise ValueError
        if any(ord(ch)<=32 or ord(ch)==127 for ch in v) or len(v)>512:raise ValueError
        p=u.path.rstrip("/")
        if p.endswith("/chat/completions"):p=p[:-len("/chat/completions")]
        if any(x in (".","..") for x in p.split("/")):raise ValueError
        return urlunsplit((u.scheme,u.netloc,p,"",""))
    except (ValueError,TypeError):raise mcp_store.AccessError("请输入不含用户名、密码、查询参数的 HTTP(S) API 基础地址") from None


def _entry(c,wid,kind):
    return c.execute("SELECT * FROM mcp_keys WHERE workspace=? AND actor_kind=?",(wid,kind)).fetchone()

def _cfg(c,wid):
    r=c.execute("SELECT base_url,api_key,model,role,caps,migration_notice FROM ai_services WHERE workspace=?",(wid,)).fetchone()
    return dict(r) if r else {"base_url":"","api_key":"","model":"","role":"read","caps":"","migration_notice":""}

def _caps(cfg):
    try:return mcp_store.validate_caps(cfg["role"],json.loads(cfg["caps"]) if cfg["caps"] else None)
    except (ValueError,TypeError,mcp_store.AccessError):return []

def settings(wid):
    with db.conn() as c:
        mcp_store._active(c,wid)
        cfg=_cfg(c,wid);web=_entry(c,wid,"web_ai");bot=_entry(c,wid,"bot_ai")
    return {"base_url":cfg["base_url"],"model":cfg["model"],"has_key":bool(cfg["api_key"]),
            "role":cfg["role"],"capabilities":_caps(cfg),"web_enabled":bool(web and web["enabled"]),
            "bot_enabled":bool(bot and bot["enabled"]),"migration_notice":cfg["migration_notice"]}

def save(wid,body,*,authorized_highest=False):
    base=endpoint(body["base_url"]);model=body["model"].strip()
    key=body.get("api_key")
    if key and (len(key)>2048 or any(ord(x)<33 or ord(x)>126 for x in key)):raise mcp_store.AccessError("API 密钥格式无效")
    if len(model)>200 or any(ord(x)<32 or ord(x)==127 for x in model):raise mcp_store.AccessError("模型名称无效")
    role=body["role"];caps=mcp_store.validate_caps(role,body.get("capabilities"))
    if role=="send" and not authorized_highest:raise mcp_store.AccessError("授予消息发送权限需要管理员密码")
    entries={"web_ai":bool(body["web_enabled"]),"bot_ai":bool(body["bot_enabled"])}
    if any(entries.values()) and not (base and model):raise mcp_store.AccessError("请先填写 API 地址和模型")
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");mcp_store._active(c,wid)
        old=_cfg(c,wid);new_key="" if body.get("clear_key") else (key or old["api_key"])
        provider_changed=(base,model,new_key)!=(old["base_url"],old["model"],old["api_key"])
        policy_changed=(role,caps)!=(old["role"],_caps(old))
        if provider_changed or policy_changed or old["migration_notice"]:
            c.execute("""INSERT INTO ai_services(workspace,base_url,model,api_key,updated,role,caps,migration_notice) VALUES(?,?,?,?,?,?,?,'')
                ON CONFLICT(workspace) DO UPDATE SET base_url=excluded.base_url,model=excluded.model,api_key=excluded.api_key,updated=excluded.updated,role=excluded.role,caps=excluded.caps,migration_notice=''""",(wid,base,model,new_key,db.utcnow(),role,json.dumps(caps)))
        for kind,enabled in entries.items():
            row=_entry(c,wid,kind)
            if not row:
                if not enabled and role=="read" and caps==mcp_store.default_caps("read"):continue
                kid=secrets.token_hex(8);now=db.utcnow()
                c.execute("INSERT INTO mcp_keys(id,workspace,name,role,key_hash,caps,enabled,created,updated,actor_kind) VALUES(?,?,?,?,?,?,?,?,?,?)",(kid,wid,"网页 AI" if kind=="web_ai" else "Telegram Bot AI",role,secrets.token_hex(32),json.dumps(caps),int(enabled),now,now,kind))
            elif provider_changed or policy_changed or (int(enabled),role,caps)!=(row["enabled"],row["role"],mcp_store.resolved_caps(row)) or row["reauthorize_required"]:
                c.execute("UPDATE mcp_keys SET enabled=?,role=?,caps=?,standing_targets='[]',reauthorize_required=0,revision=revision+1,updated=? WHERE id=?",(int(enabled),role,json.dumps(caps),db.utcnow(),row["id"]))
                mcp_store._revoke(c,wid,row["id"])
    return settings(wid)

def provider(wid):
    with db.conn() as c:
        mcp_store._active(c,wid);cfg=_cfg(c,wid)
    if not (cfg["base_url"] and cfg["model"]):raise mcp_store.AccessError("请先保存 API 地址和模型")
    return {k:cfg[k] for k in ("base_url","api_key","model")}

def actor(wid,kind,subject):
    if kind not in ("web_ai","bot_ai"):return None
    with db.conn() as c:
        row=_entry(c,wid,kind)
        if not row:return None
        key=mcp_store._key(c,row["id"])
        if not key or not mcp_store._subject_allowed(c,key,subject):return None
        cfg=_cfg(c,wid)
        if not cfg["model"] or not cfg["base_url"] or key["role"]!=cfg["role"] or mcp_store.resolved_caps(key)!=_caps(cfg):return None
        return {**{k:key[k] for k in ("id","workspace","name","role","revision")},"capabilities":_caps(cfg),"reauthorize_required":bool(key["reauthorize_required"]),"subject":subject}

def web_subject(token):
    return mcp_store._hash(token) if token else ""
