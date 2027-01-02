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

    if "active_profile" not in cols:c.execute("ALTER TABLE ai_services ADD COLUMN active_profile TEXT NOT NULL DEFAULT ''")
    c.execute("""CREATE TABLE IF NOT EXISTS ai_profiles(
        id TEXT PRIMARY KEY,workspace TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        base_url TEXT NOT NULL,model TEXT NOT NULL,api_key TEXT NOT NULL DEFAULT '',
        max_output_tokens INTEGER NOT NULL DEFAULT 0,question_timeout_seconds INTEGER NOT NULL DEFAULT 300,
        updated TEXT NOT NULL)""")
    c.execute("CREATE INDEX IF NOT EXISTS ai_profiles_workspace ON ai_profiles(workspace,id)")
    # Preserve the currently configured provider from single-model versions.
    for row in c.execute("SELECT * FROM ai_services WHERE base_url<>'' AND model<>''").fetchall():
        prior=c.execute("SELECT * FROM ai_profiles WHERE id=? AND workspace=?",(row["active_profile"],row["workspace"])).fetchone()
        values=tuple(row[k] for k in _PROFILE_FIELDS)
        if not prior:
            ident=secrets.token_hex(8)
            c.execute("INSERT INTO ai_profiles(id,workspace,base_url,model,api_key,max_output_tokens,question_timeout_seconds,updated) VALUES(?,?,?,?,?,?,?,?)",(ident,row["workspace"],*values,db.utcnow()))
            c.execute("UPDATE ai_services SET active_profile=? WHERE workspace=?",(ident,row["workspace"]))
        elif tuple(prior[k] for k in _PROFILE_FIELDS)!=values:
            # A rollback to an old version may have edited the active config.
            c.execute("UPDATE ai_profiles SET base_url=?,model=?,api_key=?,max_output_tokens=?,question_timeout_seconds=?,updated=? WHERE id=?",(*values,db.utcnow(),prior["id"]))

_PROFILE_FIELDS=("base_url","model","api_key","max_output_tokens","question_timeout_seconds")
MAX_PROFILES=20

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
    r=c.execute("SELECT base_url,api_key,model,role,caps,migration_notice,max_output_tokens,question_timeout_seconds,active_profile FROM ai_services WHERE workspace=?",(wid,)).fetchone()
    return dict(r) if r else {"base_url":"","api_key":"","model":"","role":"read","caps":"","migration_notice":"","max_output_tokens":0,"question_timeout_seconds":DEFAULT_QUESTION_TIMEOUT,"active_profile":""}

def _profile(c,wid,ident):
    row=c.execute("SELECT * FROM ai_profiles WHERE workspace=? AND id=?",(wid,ident)).fetchone()
    if not row:raise mcp_store.AccessError("模型配置不存在或不属于当前工作空间")
    return dict(row)

def _draft_config(c,wid,old,ident):
    if ident=="new":return {"base_url":"","api_key":"","model":"","max_output_tokens":0,"question_timeout_seconds":DEFAULT_QUESTION_TIMEOUT}
    if ident:return _profile(c,wid,ident)
    return old

def _profiles(c,wid):
    rows=c.execute("SELECT id,base_url,model,api_key,max_output_tokens,question_timeout_seconds FROM ai_profiles WHERE workspace=? ORDER BY updated DESC,id",(wid,)).fetchall()
    return [{**{k:r[k] for k in ("id","base_url","model","max_output_tokens","question_timeout_seconds")},"has_key":bool(r["api_key"])} for r in rows]

def _caps(cfg):
    try:return mcp_store.validate_caps(cfg["role"],json.loads(cfg["caps"]) if cfg["caps"] else None)
    except (ValueError,TypeError,mcp_store.AccessError):return []

def settings(wid):
    with db.conn() as c:
        mcp_store._active(c,wid)
        cfg=_cfg(c,wid);web=_entry(c,wid,"web_ai");bot=_entry(c,wid,"bot_ai");profiles=_profiles(c,wid)
    return {"profiles":profiles,"active_profile":cfg["active_profile"],"base_url":cfg["base_url"],"model":cfg["model"],"has_key":bool(cfg["api_key"]),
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
        mcp_store._active(c,wid);old=_cfg(c,wid);target=_draft_config(c,wid,old,body.get("profile_id"))
    return {"base_url":base,"model":model,"api_key":key_for(target,base,body.get("api_key"))}

def save(wid,body,*,authorized_highest=False):
    base=endpoint(body["base_url"]);model=body["model"].strip()
    key=body.get("api_key");validated_key(key)
    if len(model)>200 or any(ord(x)<32 or ord(x)==127 for x in model):raise mcp_store.AccessError("模型名称无效")
    role=body["role"];caps=mcp_store.validate_caps(role,body.get("capabilities"))
    entries={"web_ai":bool(body["web_enabled"]),"bot_ai":bool(body["bot_enabled"])}
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");mcp_store._active(c,wid)
        old=_cfg(c,wid);active=old["active_profile"];requested=body.get("profile_id")
        target=_draft_config(c,wid,old,requested)
        new_key=key_for(target,base,key) if base else ""
        current={kind:_entry(c,wid,kind) for kind in entries}
        elevates=role=="send" and old["role"]!="send"
        if elevates and not authorized_highest:raise mcp_store.AdminPasswordRequired("新增最高权限需要管理员密码")
        max_tokens=body.get("max_output_tokens",target["max_output_tokens"]);timeout=body.get("question_timeout_seconds",target["question_timeout_seconds"])
        if type(max_tokens) is not int or not (max_tokens==0 or 256<=max_tokens<=MAX_OUTPUT_TOKENS):raise mcp_store.AccessError("最大输出 Token 请输入 0（自动）或 256–16384")
        if type(timeout) is not int or not 30<=timeout<=900:raise mcp_store.AccessError("问答超时请输入 30–900 秒")
        if requested and not (base and model):raise mcp_store.AccessError("请先填写 API 地址和模型")
        values=(base,model,new_key,max_tokens,timeout)
        runtime=tuple(old[k] for k in _PROFILE_FIELDS)
        ident=active if not requested else requested
        if requested and requested!="new" and (base,model)!=(target["base_url"],target["model"]):
            ident="new"
        new_active=active
        if base and model:
            if not ident or ident=="new":
                if c.execute("SELECT count(*) FROM ai_profiles WHERE workspace=?",(wid,)).fetchone()[0]>=MAX_PROFILES:raise mcp_store.AccessError("最多保存 20 个模型配置")
                ident=secrets.token_hex(8)
                c.execute("INSERT INTO ai_profiles(id,workspace,base_url,model,api_key,max_output_tokens,question_timeout_seconds,updated) VALUES(?,?,?,?,?,?,?,?)",(ident,wid,*values,db.utcnow()))
            else:
                prior=_profile(c,wid,ident)
                if tuple(prior[k] for k in _PROFILE_FIELDS)!=values:
                    c.execute("UPDATE ai_profiles SET base_url=?,model=?,api_key=?,max_output_tokens=?,question_timeout_seconds=?,updated=? WHERE id=? AND workspace=?",(*values,db.utcnow(),ident,wid))
            if not active or ident==active:
                new_active=ident;runtime=values
        else:
            # Preserve legacy settings API semantics if disabled with no provider.
            new_active="";runtime=values
        if any(entries.values()) and not (runtime[0] and runtime[1]):raise mcp_store.AccessError("请先填写 API 地址和模型")
        provider_changed=runtime[:3]!=tuple(old[k] for k in _PROFILE_FIELDS[:3]) or new_active!=active
        advanced_changed=runtime[3:]!=tuple(old[k] for k in _PROFILE_FIELDS[3:])
        policy_changed=(role,caps)!=(old["role"],_caps(old))
        if provider_changed or policy_changed or advanced_changed or old["migration_notice"]:
            c.execute("""INSERT INTO ai_services(workspace,base_url,model,api_key,updated,role,caps,migration_notice,max_output_tokens,question_timeout_seconds,active_profile) VALUES(?,?,?,?,?,?,?,'',?,?,?)
                ON CONFLICT(workspace) DO UPDATE SET base_url=excluded.base_url,model=excluded.model,api_key=excluded.api_key,updated=excluded.updated,role=excluded.role,caps=excluded.caps,migration_notice='',max_output_tokens=excluded.max_output_tokens,question_timeout_seconds=excluded.question_timeout_seconds,active_profile=excluded.active_profile""",(wid,*runtime[:3],db.utcnow(),role,json.dumps(caps),*runtime[3:],new_active))
        for kind,enabled in entries.items():
            row=current[kind]
            if not row:
                if not enabled and role=="read" and caps==mcp_store.default_caps("read"):continue
                kid=secrets.token_hex(8);now=db.utcnow()
                c.execute("INSERT INTO mcp_keys(id,workspace,name,role,key_hash,caps,enabled,created,updated,actor_kind) VALUES(?,?,?,?,?,?,?,?,?,?)",(kid,wid,"网页 AI" if kind=="web_ai" else "Telegram Bot AI",role,secrets.token_hex(32),json.dumps(caps),int(enabled),now,now,kind))
            elif provider_changed or policy_changed or (int(enabled),role,caps)!=(row["enabled"],row["role"],mcp_store.resolved_caps(row)) or row["reauthorize_required"]:
                c.execute("UPDATE mcp_keys SET enabled=?,role=?,caps=?,standing_targets='[]',reauthorize_required=CASE WHEN ?=1 THEN 0 ELSE reauthorize_required END,revision=revision+1,updated=? WHERE id=?",(int(enabled),role,json.dumps(caps),int(role!="send" or old["role"]=="send" or authorized_highest),db.utcnow(),row["id"]))
                mcp_store._revoke(c,wid,row["id"])
    return settings(wid)

def save_profile(wid,body):
    """Explicit model editor only; never changes entry flags or shared permissions."""
    base=endpoint(body["base_url"]);model=body["model"].strip()
    if not base or not model:raise mcp_store.AccessError("请先填写 API 地址和模型")
    if len(model)>200 or any(ord(x)<32 or ord(x)==127 for x in model):raise mcp_store.AccessError("模型名称无效")
    ident=body["profile_id"]
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");mcp_store._active(c,wid)
        old=_cfg(c,wid);target=_draft_config(c,wid,old,ident)
        key=key_for(target,base,body.get("api_key"))
        limit=body.get("max_output_tokens",target["max_output_tokens"]);timeout=body.get("question_timeout_seconds",target["question_timeout_seconds"])
        if type(limit) is not int or not (limit==0 or 256<=limit<=MAX_OUTPUT_TOKENS):raise mcp_store.AccessError("最大输出 Token 请输入 0（自动）或 256–16384")
        if type(timeout) is not int or not 30<=timeout<=900:raise mcp_store.AccessError("问答超时请输入 30–900 秒")
        values=(base,model,key,limit,timeout)
        if ident=="new":
            if c.execute("SELECT count(*) FROM ai_profiles WHERE workspace=?",(wid,)).fetchone()[0]>=MAX_PROFILES:raise mcp_store.AccessError("最多保存 20 个模型配置")
            ident=secrets.token_hex(8)
            c.execute("INSERT INTO ai_profiles(id,workspace,base_url,model,api_key,max_output_tokens,question_timeout_seconds,updated) VALUES(?,?,?,?,?,?,?,?)",(ident,wid,*values,db.utcnow()))
        elif tuple(target[k] for k in _PROFILE_FIELDS)!=values:
            c.execute("UPDATE ai_profiles SET base_url=?,model=?,api_key=?,max_output_tokens=?,question_timeout_seconds=?,updated=? WHERE id=? AND workspace=?",(*values,db.utcnow(),ident,wid))
        if not old["active_profile"] or old["active_profile"]==ident:
            changed=tuple(old[k] for k in _PROFILE_FIELDS)!=values or old["active_profile"]!=ident
            if changed:
                c.execute("""INSERT INTO ai_services(workspace,base_url,model,api_key,max_output_tokens,question_timeout_seconds,active_profile,updated)
                    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(workspace) DO UPDATE SET base_url=excluded.base_url,model=excluded.model,api_key=excluded.api_key,max_output_tokens=excluded.max_output_tokens,question_timeout_seconds=excluded.question_timeout_seconds,active_profile=excluded.active_profile,updated=excluded.updated""",(wid,*values,ident,db.utcnow()))
                for kind in ("web_ai","bot_ai"):
                    row=_entry(c,wid,kind)
                    if row:
                        c.execute("UPDATE mcp_keys SET standing_targets='[]',revision=revision+1,updated=? WHERE id=?",(db.utcnow(),row["id"]))
                        mcp_store._revoke(c,wid,row["id"])
    return settings(wid)

def save_policy(wid,body,*,authorized_highest=False):
    """Shared AI entry switches and role, independent of every provider profile."""
    role=body["role"];caps=mcp_store.validate_caps(role,body.get("capabilities"))
    entries={"web_ai":bool(body["web_enabled"]),"bot_ai":bool(body["bot_enabled"])}
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");mcp_store._active(c,wid);old=_cfg(c,wid)
        if any(entries.values()) and not (old["base_url"] and old["model"]):raise mcp_store.AccessError("请先新增一个模型")
        if role=="send" and old["role"]!="send" and not authorized_highest:raise mcp_store.AdminPasswordRequired("新增最高权限需要管理员密码")
        policy_changed=(role,caps)!=(old["role"],_caps(old))
        if policy_changed or old["migration_notice"]:
            c.execute("""INSERT INTO ai_services(workspace,role,caps,migration_notice,updated) VALUES(?,?,?,'',?)
                ON CONFLICT(workspace) DO UPDATE SET role=excluded.role,caps=excluded.caps,migration_notice='',updated=excluded.updated""",(wid,role,json.dumps(caps),db.utcnow()))
        for kind,enabled in entries.items():
            row=_entry(c,wid,kind)
            if not row:
                if not enabled and role=="read" and caps==mcp_store.default_caps("read"):continue
                kid=secrets.token_hex(8);now=db.utcnow()
                c.execute("INSERT INTO mcp_keys(id,workspace,name,role,key_hash,caps,enabled,created,updated,actor_kind) VALUES(?,?,?,?,?,?,?,?,?,?)",(kid,wid,"网页 AI" if kind=="web_ai" else "Telegram Bot AI",role,secrets.token_hex(32),json.dumps(caps),int(enabled),now,now,kind))
            elif policy_changed or (int(enabled),role,caps)!=(row["enabled"],row["role"],mcp_store.resolved_caps(row)) or row["reauthorize_required"]:
                c.execute("UPDATE mcp_keys SET enabled=?,role=?,caps=?,standing_targets='[]',reauthorize_required=CASE WHEN ?=1 THEN 0 ELSE reauthorize_required END,revision=revision+1,updated=? WHERE id=?",(int(enabled),role,json.dumps(caps),int(role!="send" or old["role"]=="send" or authorized_highest),db.utcnow(),row["id"]))
                mcp_store._revoke(c,wid,row["id"])
    return settings(wid)

def activate(wid,ident):
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");mcp_store._active(c,wid)
        old=_cfg(c,wid);target=_profile(c,wid,ident)
        if ident!=old["active_profile"]:
            c.execute("UPDATE ai_services SET base_url=?,model=?,api_key=?,max_output_tokens=?,question_timeout_seconds=?,active_profile=?,updated=? WHERE workspace=?",(*(target[k] for k in _PROFILE_FIELDS),ident,db.utcnow(),wid))
            for kind in ("web_ai","bot_ai"):
                row=_entry(c,wid,kind)
                if row:
                    c.execute("UPDATE mcp_keys SET standing_targets='[]',revision=revision+1,updated=? WHERE id=?",(db.utcnow(),row["id"]))
                    mcp_store._revoke(c,wid,row["id"])
    return settings(wid)

def delete_profile(wid,ident):
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE");mcp_store._active(c,wid)
        _profile(c,wid,ident)
        if _cfg(c,wid)["active_profile"]==ident:raise mcp_store.AccessError("请先切换到其他模型，再删除当前模型")
        c.execute("DELETE FROM ai_profiles WHERE workspace=? AND id=?",(wid,ident))
    return settings(wid)

def model_menu(wid):
    s=settings(wid)
    return {"active_profile":s["active_profile"],"profiles":[{"id":x["id"],"model":x["model"],"provider":urlsplit(x["base_url"]).hostname or "自定义"} for x in s["profiles"]]}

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
