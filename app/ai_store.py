"""Workspace-local AI provider and shared AI policy with independent entry activation."""
import json,re,secrets,time
from urllib.parse import urlsplit,urlunsplit
from app import db,mcp_store

DEFAULT_QUESTION_TIMEOUT=300
MAX_OUTPUT_TOKENS=16384

def init(c):
    c.execute("""CREATE TABLE IF NOT EXISTS ai_services(
        workspace TEXT PRIMARY KEY REFERENCES workspaces(id) ON DELETE CASCADE,
        base_url TEXT NOT NULL DEFAULT '',api_key TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',updated TEXT NOT NULL DEFAULT '')""")

    cols={r["name"] for r in c.execute("PRAGMA table_info(ai_services)")}
    for key,default in (("role","read"),("caps",""),("migration_notice","")):
        if key not in cols:c.execute("ALTER TABLE ai_services ADD COLUMN "+key+" TEXT NOT NULL DEFAULT '"+default+"'")

    for key,default in (("max_output_tokens",0),("question_timeout_seconds",DEFAULT_QUESTION_TIMEOUT)):
        if key not in cols:c.execute("ALTER TABLE ai_services ADD COLUMN "+key+" INTEGER NOT NULL DEFAULT "+str(default))

def endpoint(value):
    v=value.strip().rstrip("/")
    if not v:return ""
    try:
        u=urlsplit(v)
        if u.scheme not in ("https","http") or not u.hostname or u.username or u.password or u.query or u.fragment or not u.port is None and not 1<=u.port<=65535:raise ValueError
        if "\\" in v or any(ord(ch)<=32 or ord(ch)==127 for ch in v) or len(v)>512:raise ValueError
        p=u.path.rstrip("/")
        if p.endswith("/chat/completions"):p=p[:-len("/chat/completions")]
        if any(x in (".","..") for x in p.split("/")):raise ValueError
        host=u.hostname.lower();host="["+host+"]" if ":" in host else host
        port=u.port;netloc=host+((":"+str(port)) if port and port!={"http":80,"https":443}[u.scheme] else "")
        return urlunsplit((u.scheme,netloc,p,"",""))
    except (ValueError,TypeError):raise mcp_store.AccessError("请输入不含用户名、密码、查询参数的 HTTP(S) API 基础地址") from None


def _entry(c,wid,kind):
    return c.execute("SELECT * FROM mcp_keys WHERE workspace=? AND actor_kind=?",(wid,kind)).fetchone()

def _cfg(c,wid):
    r=c.execute("SELECT base_url,api_key,model,role,caps,migration_notice,max_output_tokens,question_timeout_seconds FROM ai_services WHERE workspace=?",(wid,)).fetchone()
    return dict(r) if r else {"base_url":"","api_key":"","model":"","role":"read","caps":"","migration_notice":"","max_output_tokens":0,"question_timeout_seconds":DEFAULT_QUESTION_TIMEOUT}

def _caps(cfg):
    try:return mcp_store.validate_caps(cfg["role"],json.loads(cfg["caps"]) if cfg["caps"] else None)
    except (ValueError,TypeError,mcp_store.AccessError):return []

def settings(wid):
    with db.conn() as c:
        mcp_store._active(c,wid)
        cfg=_cfg(c,wid);web=_entry(c,wid,"web_ai");bot=_entry(c,wid,"bot_ai")
    return {"base_url":cfg["base_url"],"model":cfg["model"],"has_key":bool(cfg["api_key"]),
            "max_output_tokens":cfg["max_output_tokens"],"question_timeout_seconds":cfg["question_timeout_seconds"],"role":cfg["role"],"capabilities":_caps(cfg),"web_enabled":bool(web and web["enabled"]),
            "bot_enabled":bool(bot and bot["enabled"]),"migration_notice":cfg["migration_notice"],"reauthorize_required":bool(cfg["role"]=="send" and any(r and r["enabled"] and r["reauthorize_required"] for r in (web,bot)))}

def validated_key(key):
    if key and (len(key)>2048 or any(ord(x)<33 or ord(x)>126 for x in key)):raise mcp_store.AccessError("API 密钥格式无效")
    return key or ""

def key_for(old,base,key):
    # A saved credential is bound to the complete normalized endpoint.
    return validated_key(key) or (old["api_key"] if base and endpoint(old["base_url"])==base else "")

def draft_provider(wid,body,*,require_model=False):
    base=endpoint(body["base_url"]);model=body.get("model","").strip()
    if not base:raise mcp_store.AccessError("请先填写 API 地址")
    if require_model and not model:raise mcp_store.AccessError("请选择或填写模型")
    if len(model)>200 or any(ord(x)<32 or ord(x)==127 for x in model):raise mcp_store.AccessError("模型名称无效")
    with db.conn() as c:
        mcp_store._active(c,wid);old=_cfg(c,wid)
    return {"base_url":base,"model":model,"api_key":key_for(old,base,body.get("api_key"))}

def save(wid,body,*,authorized_highest=False):
    base=endpoint(body["base_url"]);model=body["model"].strip()
    key=body.get("api_key")
    validated_key(key)
    if len(model)>200 or any(ord(x)<32 or ord(x)==127 for x in model):raise mcp_store.AccessError("模型名称无效")
    role=body["role"];caps=mcp_store.validate_caps(role,body.get("capabilities"))
    entries={"web_ai":bool(body["web_enabled"]),"bot_ai":bool(body["bot_enabled"])}
    if any(entries.values()) and not (base and model):raise mcp_store.AccessError("请先填写 API 地址和模型")
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");mcp_store._active(c,wid)
        old=_cfg(c,wid);new_key=key_for(old,base,key) if base else ""
        current={kind:_entry(c,wid,kind) for kind in entries}
        # Privilege changes and entry activation are checked atomically against
        # the latest stored policy, not against client-provided former settings.
        expands=role=="send" and (old["role"]!="send" or bool(set(caps)-set(_caps(old))) or any(
            enabled and (not current[kind] or not current[kind]["enabled"] or current[kind]["role"]!="send" or
                current[kind]["reauthorize_required"] or bool(set(caps)-set(mcp_store.resolved_caps(current[kind]))))
            for kind,enabled in entries.items()))
        if expands and not authorized_highest:raise mcp_store.AdminPasswordRequired("新增最高权限需要管理员密码")
        max_tokens=body.get("max_output_tokens",old["max_output_tokens"]);timeout=body.get("question_timeout_seconds",old["question_timeout_seconds"])
        if type(max_tokens) is not int or not (max_tokens==0 or 256<=max_tokens<=MAX_OUTPUT_TOKENS):raise mcp_store.AccessError("最大输出 Token 请输入 0（自动）或 256–16384")
        if type(timeout) is not int or not 30<=timeout<=900:raise mcp_store.AccessError("问答超时请输入 30–900 秒")
        advanced_changed=(max_tokens,timeout)!=(old["max_output_tokens"],old["question_timeout_seconds"])
        provider_changed=(base,model,new_key)!=(old["base_url"],old["model"],old["api_key"])
        policy_changed=(role,caps)!=(old["role"],_caps(old))
        if provider_changed or policy_changed or advanced_changed or old["migration_notice"]:
            c.execute("""INSERT INTO ai_services(workspace,base_url,model,api_key,updated,role,caps,migration_notice,max_output_tokens,question_timeout_seconds) VALUES(?,?,?,?,?,?,?,'',?,?)
                ON CONFLICT(workspace) DO UPDATE SET base_url=excluded.base_url,model=excluded.model,api_key=excluded.api_key,updated=excluded.updated,role=excluded.role,caps=excluded.caps,migration_notice='',max_output_tokens=excluded.max_output_tokens,question_timeout_seconds=excluded.question_timeout_seconds""",(wid,base,model,new_key,db.utcnow(),role,json.dumps(caps),max_tokens,timeout))
        for kind,enabled in entries.items():
            row=current[kind]
            if not row:
                if not enabled and role=="read" and caps==mcp_store.default_caps("read"):continue
                kid=secrets.token_hex(8);now=db.utcnow()
                c.execute("INSERT INTO mcp_keys(id,workspace,name,role,key_hash,caps,enabled,created,updated,actor_kind) VALUES(?,?,?,?,?,?,?,?,?,?)",(kid,wid,"网页 AI" if kind=="web_ai" else "Telegram Bot AI",role,secrets.token_hex(32),json.dumps(caps),int(enabled),now,now,kind))
            elif provider_changed or policy_changed or (int(enabled),role,caps)!=(row["enabled"],row["role"],mcp_store.resolved_caps(row)) or row["reauthorize_required"]:
                c.execute("UPDATE mcp_keys SET enabled=?,role=?,caps=?,standing_targets='[]',reauthorize_required=CASE WHEN ?=1 THEN 0 ELSE reauthorize_required END,revision=revision+1,updated=? WHERE id=?",(int(enabled),role,json.dumps(caps),int(role!="send" or authorized_highest),db.utcnow(),row["id"]))
                mcp_store._revoke(c,wid,row["id"])
    return settings(wid)

def provider(wid):
    with db.conn() as c:
        mcp_store._active(c,wid);cfg=_cfg(c,wid)
    if not (cfg["base_url"] and cfg["model"]):raise mcp_store.AccessError("请先保存 API 地址和模型")
    return {k:cfg[k] for k in ("base_url","api_key","model","max_output_tokens","question_timeout_seconds")}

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
