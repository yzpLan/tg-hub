"""Password-encrypted, workspace-scoped configuration backups.
Never export Web administrator credentials, message history or downloaded files.
Restore only into an empty workspace; all connections/tasks remain disabled.
"""
import base64, binascii, hashlib, ipaddress, json, os, re, secrets, sqlite3
from contextlib import closing
from urllib.parse import urlsplit
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag
from telethon.sessions import SQLiteSession
from telethon.crypto import AuthKey
from . import db, migration
from .engine import UserError
from app import workspaces as registry
from app import db as shared_db

MAGIC=b"TGHUB-BACKUP\x01"
PLAIN_FORMAT="tg-hub-config-credentials"
MAX_CONFIG=120000
MAX_FILE=190000
KEYS=("api_id","api_hash","bot_token","allowed_ids","proxy")
DC_NETWORKS=tuple(ipaddress.ip_network(x) for x in ("149.154.160.0/20","91.108.0.0/16","2001:b28:f23d::/48","2001:b28:f23f::/48","2001:67c:4e8::/48"))
def key(password,salt):
    if not isinstance(password,str) or not password or len(password)>4096:raise UserError("请输入有效的备份密码")
    return hashlib.scrypt(password.encode("utf-8"),salt=salt,n=65536,r=8,p=1,maxmem=128*1024*1024,dklen=32)
def seal(payload,password):
    plain=json.dumps(payload,ensure_ascii=False,separators=(",",":")).encode()
    if len(plain)>MAX_CONFIG:raise UserError("备份内容超过 120 KB，请先精简配置")
    salt,nonce=secrets.token_bytes(16),secrets.token_bytes(12)
    header=MAGIC+salt+nonce
    return base64.b64encode(header+AESGCM(key(password,salt)).encrypt(nonce,plain,header)).decode()
def unseal(encoded,password):
    if not isinstance(encoded,str) or not 1<=len(encoded)<=MAX_FILE:raise UserError("备份文件大小无效")
    try:
        raw=base64.b64decode(encoded.strip(),validate=True)
        pos=len(MAGIC);header=raw[:pos+28]
        if not raw.startswith(MAGIC) or len(raw)<pos+44:raise ValueError()
        salt,nonce=raw[pos:pos+16],raw[pos+16:pos+28]
        plain=AESGCM(key(password,salt)).decrypt(nonce,raw[pos+28:],header)
        if len(plain)>MAX_CONFIG:raise ValueError()
        return json.loads(plain)
    except (ValueError,TypeError,InvalidTag,binascii.Error,UnicodeDecodeError):
        raise UserError("备份密码错误、文件损坏或格式不支持") from None

def personal_session():
    p=db.DATA/"user.session"
    row=registry.get(db.WORKSPACE_ID)
    if not row or not row["user_id"] or not p.is_file():return None
    if p.is_symlink():raise UserError("登录会话文件路径异常")
    # Read a committed snapshot, not live client internals or cached entities.
    try:
        with closing(sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True)) as c:
            value=c.execute("SELECT dc_id,server_address,port,auth_key FROM sessions LIMIT 1").fetchone()
    except sqlite3.Error:
        raise UserError("无法读取登录会话，请稍候再试") from None
    if not value or not value[3]:return None
    return {"user_id":row["user_id"],"dc_id":value[0],"address":value[1],"port":value[2],"auth_key":base64.b64encode(value[3]).decode()}

def snapshot():
    with db.conn() as c:
        values={r["key"]:json.loads(r["value"]) for r in c.execute("SELECT key,value FROM settings") if r["key"] in KEYS}
        config={}
        for table,cols in (("sources","chat,title,keyword,retention_days"),("rules","id,name,source,target,include,exclude,prefix,source_title,target_title"),("schedules","id,name,target,message,cron,target_title")):
            config[table]=[dict(r) for r in c.execute("SELECT "+cols+" FROM "+table+" ORDER BY "+("chat" if table=="sources" else "id"))]
    return {"format":1,"credentials":values,"personal":personal_session(),"config":config}

def plain_export(payload):
    validate(payload)
    envelope={"format":PLAIN_FORMAT,"version":1,"payload":payload}
    if len(json.dumps(envelope,ensure_ascii=False).encode("utf-8"))>MAX_CONFIG:
        raise UserError("配置文件超过 120 KB，请先精简配置")
    return envelope

def plain_import(content):
    if not isinstance(content,str) or not 1<=len(content.encode("utf-8"))<=MAX_CONFIG:
        raise UserError("配置文件大小无效")
    try:
        envelope=json.loads(content)
        if not isinstance(envelope,dict) or set(envelope)!={"format","version","payload"} or envelope["format"]!=PLAIN_FORMAT or envelope["version"]!=1:
            raise ValueError()
    except (TypeError,ValueError,KeyError):
        raise UserError("含登录凭证的配置文件格式无效") from None
    validate(envelope["payload"])
    return envelope["payload"]

def validate(payload):
    try:
        if not isinstance(payload,dict) or payload.get("format")!=1 or set(payload)!={"format","credentials","personal","config"}:raise ValueError()
        cfg=payload["credentials"]
        if not isinstance(cfg,dict) or set(cfg)!=set(KEYS):raise ValueError()
        if type(cfg["api_id"]) is not int or not 0<=cfg["api_id"]<2**31:raise ValueError()
        if not isinstance(cfg["api_hash"],str) or (cfg["api_hash"] and not re.fullmatch(r"[0-9a-fA-F]{32}",cfg["api_hash"])):raise ValueError()
        if bool(cfg["api_id"])!=bool(cfg["api_hash"]):raise ValueError()
        token=cfg["bot_token"]
        if not isinstance(token,str) or len(token)>256 or (token and not re.fullmatch(r"\d+:[A-Za-z0-9_-]{20,}",token)):raise ValueError()
        ids=cfg["allowed_ids"]
        if not isinstance(ids,list) or len(ids)>1000 or any(type(i) is not int or not 0<i<2**52 for i in ids):raise ValueError()
        proxy=cfg["proxy"]
        if not isinstance(proxy,str) or len(proxy)>512:raise ValueError()
        if proxy:
            u=urlsplit(proxy)
            if u.scheme not in ("http","socks4","socks5") or not u.hostname or not u.port:raise ValueError()
        s=payload["personal"]
        if s is not None:
            if not isinstance(s,dict) or set(s)!={"user_id","dc_id","address","port","auth_key"}:raise ValueError()
            if not isinstance(s["user_id"],str) or not re.fullmatch(r"[1-9]\d{0,19}",s["user_id"]):raise ValueError()
            if type(s["dc_id"]) is not int or s["dc_id"] not in range(1,6) or s["port"]!=443:raise ValueError()
            addr=ipaddress.ip_address(s["address"])
            if not any(addr in n for n in DC_NETWORKS):raise ValueError()
            if len(base64.b64decode(s["auth_key"],validate=True))!=256 or not cfg["api_id"]:raise ValueError()
        config=payload["config"]
        if not isinstance(config,dict) or set(config)!={"sources","rules","schedules"} or any(not isinstance(v,list) or len(v)>300 for v in config.values()):raise ValueError()
        source,rules,tasks,skipped=migration.parse(json.dumps(config,ensure_ascii=False))
        if skipped or [len(source),len(rules),len(tasks)]!=[len(config[k]) for k in ("sources","rules","schedules")]:raise ValueError()
        if len({x[0] for x in source})!=len(source):raise ValueError()
        for table in ("rules","schedules"):
            ids=[v.get("id") for v in config[table]]
            if any(not isinstance(i,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",i) for i in ids) or len(set(ids))!=len(ids):raise ValueError()
        def title(v,k):
            x=v.get(k,"")
            if not isinstance(x,str) or len(x)>300:raise ValueError()
            return x
        rules=[(v["id"],*parsed[1:],title(v,"source_title"),title(v,"target_title")) for v,parsed in zip(config["rules"],rules)]
        tasks=[(v["id"],*parsed[1:],title(v,"target_title")) for v,parsed in zip(config["schedules"],tasks)]
        return cfg,s,source,rules,tasks
    except (ValueError,KeyError,TypeError,AttributeError,UserError,binascii.Error):
        raise UserError("备份内容不完整或含无效配置，无法安全恢复") from None

def empty_workspace():
    row=registry.get(db.WORKSPACE_ID)
    if not row or row["user_id"] or row["state"]!="active":return False
    if any(db.DATA.glob("*.session*")):return False
    with db.conn() as c:
        if any(c.execute("SELECT 1 FROM "+t+" LIMIT 1").fetchone() for t in ("sources","rules","schedules","jobs","messages","dispatch")):return False
        settings={r[0]:json.loads(r[1]) for r in c.execute("SELECT key,value FROM settings") if r[0] in KEYS or r[0].endswith("_enabled")}
        return not any(settings.values())

def restore(payload):
    cfg,s,source,rules,tasks=validate(payload)
    if not empty_workspace():raise UserError("为避免覆盖现有账号，请选择未配置的新工作空间恢复")
    if s and any(r["user_id"]==s["user_id"] for r in registry.rows()):raise UserError("该 Telegram 账号已存在，请在另一实例中迁移，避免重复登录")
    if cfg["bot_token"]:
        with shared_db.conn() as c:
            if c.execute("SELECT 1 FROM workspace_bots WHERE bot_id=?",(cfg["bot_token"].split(":")[0],)).fetchone():raise UserError("该机器人已分配给现有工作空间")
    default_days=db.settings()["archive_default_retention"]
    temp=None;final=db.DATA/"user.session";installed=False
    try:
        if s:
            temp=db.DATA/(".restore-"+secrets.token_hex(16)+".session")
            session=SQLiteSession(str(temp))
            try:
                session.set_dc(s["dc_id"],s["address"],s["port"])
                session.auth_key=AuthKey(base64.b64decode(s["auth_key"],validate=True))
                session.save()
            finally:session.close()
            os.chmod(temp,0o600)
        with db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            # No connection can start because all switches stay false.
            if any(c.execute("SELECT 1 FROM "+t+" LIMIT 1").fetchone() for t in ("sources","rules","schedules","jobs","messages","dispatch")):raise UserError("工作空间已改变，停止恢复")
            existing={r[0]:json.loads(r[1]) for r in c.execute("SELECT key,value FROM settings") if r[0] in KEYS or r[0].endswith("_enabled")}
            if any(existing.values()):raise UserError("工作空间已改变，停止恢复")
            c.executemany("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",[(k,json.dumps(v)) for k,v in cfg.items()])
            c.executemany("INSERT INTO sources(chat,title,keyword,retention_days,enabled) VALUES(?,?,?,?,0)",[(a,b,d,default_days if e is None else e) for a,b,d,e in source])
            c.executemany("INSERT INTO rules(id,name,source,target,include,exclude,prefix,source_title,target_title,enabled) VALUES(?,?,?,?,?,?,?,?,?,0)",rules)
            c.executemany("INSERT INTO schedules(id,name,target,message,cron,target_title,enabled) VALUES(?,?,?,?,?,?,0)",tasks)
            if temp:
                os.link(temp,final);installed=True
        return {"sources":len(source),"rules":len(rules),"schedules":len(tasks),"personal_session":bool(s),"bot_configured":bool(cfg["bot_token"])}
    except BaseException:
        if installed:final.unlink(missing_ok=True)
        raise
    finally:
        if temp:temp.unlink(missing_ok=True)
