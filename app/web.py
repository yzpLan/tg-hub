import asyncio, base64, binascii, html, io, json, os, re, time, secrets, sqlite3
from contextlib import asynccontextmanager
from collections import deque
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from fastapi import FastAPI, HTTPException, Request, Depends, Query
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import StreamingResponse, HTMLResponse, FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from croniter import croniter
from . import db, archive_store, download_queue, automation_store, archive_lists, log_maintenance
from .automation_test import AutomationTest
from app import db as shared_db
from app import workspaces as registry
from .version import VERSION
from .engine import Engine, UserError, KINDS, peer_ref, source_ref, parse_link, regex_match

engine=Engine(); automation_test=AutomationTest(engine); history_active={}; inspect_cache={}
COOKIE_SECURE=os.getenv("TG_HUB_SECURE_COOKIE","0")=="1"
def origin_key(value):
    try:
        u=urlsplit(value)
        if u.scheme not in ("http","https") or not u.hostname or u.username or u.password or u.path or u.query or u.fragment:return None
        return (u.scheme,u.hostname.lower(),u.port or (443 if u.scheme=="https" else 80))
    except (ValueError,TypeError):return None
def trusted_origins():
    values=set()
    for item in os.getenv("TG_HUB_PUBLIC_ORIGINS","").split(","):
        if not item.strip():continue
        key=origin_key(item.strip().rstrip("/"))
        if not key:raise RuntimeError("Invalid TG_HUB_PUBLIC_ORIGINS: use full HTTP(S) origins")
        values.add(key)
    return frozenset(values)
PUBLIC_ORIGINS=trusted_origins()
def origin_allowed(request):
    value=request.headers.get("origin")
    if not value:return True
    origin=origin_key(value)
    if not origin:return False
    # Compare the browser's origin authority to Host (including port). Do not trust
    # arbitrary X-Forwarded-Host/Port headers from untrusted peers.
    direct=origin_key(origin[0]+"://"+request.headers.get("host",""))
    if direct==origin or origin in PUBLIC_ORIGINS:return True
    # Modern browsers generate this restricted Fetch Metadata header themselves.
    # It preserves same-origin intent even behind proxies that rewrite Host.
    return request.headers.get("sec-fetch-site","").lower()=="same-origin"
def secure_login_cookie(request):
    origin=origin_key(request.headers.get("origin",""))
    return COOKIE_SECURE or request.url.scheme=="https" or bool(origin and origin[0]=="https" and origin_allowed(request))

@asynccontextmanager
async def life(app):
    old=os.umask(0o077)
    try:
        registry.recover_pending(db.WORKSPACE_ID)
        registry.upgrade_legacy_folder(db.WORKSPACE_ID)
        registry.move_storage(db.WORKSPACE_ID,db,archive_store)
        db.init(lazy_unbound=True)
        with db.runtime_wal():
            db.log("system",f"TG Hub {VERSION} 工作空间服务已启动")
            if os.getenv("TZ") and os.getenv("TZ").strip()!=db.settings()["timezone"]:
                db.log("system","Compose TZ 配置无效，已使用默认配置","warning")
            await engine.start()
            try:yield
            finally:
                active=list(history_active.values())
                for task in active:task.cancel()
                await asyncio.gather(*active,return_exceptions=True)
                await engine.stop()
    finally:os.umask(old)
app=FastAPI(title="TG Hub",version=VERSION,docs_url=None,redoc_url=None,openapi_url=None,lifespan=life)

@app.middleware("http")
async def security(request,call_next):
    if request.method not in ("GET","HEAD","OPTIONS") and not origin_allowed(request):
        return JSONResponse({"detail":"请求来源不一致，请检查反向代理或配置 TG_HUB_PUBLIC_ORIGINS"},status_code=403)
    response=await call_next(request)
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["X-Frame-Options"]="DENY"
    response.headers["Referrer-Policy"]="no-referrer"
    response.headers["Content-Security-Policy"]="default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    response.headers["Cache-Control"]="no-store, no-cache, must-revalidate"
    response.headers["X-TG-Hub-Version"]=VERSION
    return response
class RequestBodyLimit:
    """Bound Web request bodies before FastAPI JSON parsing (MCP has its own limit)."""
    def __init__(self,app):self.app=app
    async def __call__(self,scope,receive,send):
        if scope.get("type")!="http" or scope.get("method") in ("GET","HEAD","OPTIONS"):
            return await self.app(scope,receive,send)
        # Profile avatars may contain up to 2.8M base64 characters; login's
        # 4096 Unicode characters fit within 64 KiB even with JSON escaping.
        limit=65536 if scope.get("path")=="/api/login" else 3*1024*1024
        def error(code,detail):
            return JSONResponse({"detail":detail},status_code=code,headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})
        lengths=[v for k,v in scope.get("headers",[]) if k.lower()==b"content-length"]
        if len(lengths)>1 or any(not re.fullmatch(rb"[0-9]{1,20}",v) for v in lengths):
            return await error(400,"请求长度无效")(scope,receive,send)
        if lengths and int(lengths[0])>limit:
            return await error(413,"请求内容过大")(scope,receive,send)
        data=bytearray()
        try:
            async with asyncio.timeout(20):
                while True:
                    message=await receive()
                    if message["type"]=="http.disconnect":return
                    chunk=message.get("body",b"")
                    if len(data)+len(chunk)>limit:
                        return await error(413,"请求内容过大")(scope,receive,send)
                    data.extend(chunk)
                    if not message.get("more_body",False):break
        except TimeoutError:
            return await error(408,"请求接收超时")(scope,receive,send)
        buffered=bytes(data)
        sent=False
        async def replay():
            nonlocal sent
            if not sent:
                sent=True
                return {"type":"http.request","body":buffered,"more_body":False}
            return await receive()
        return await self.app(scope,replay,send)

app.add_middleware(RequestBodyLimit)

@app.exception_handler(RequestValidationError)
async def validation_error(request,e):
    if request.url.path in ("/api/login","/api/admin/profile","/api/settings","/api/account/2fa") or request.url.path.startswith("/api/workspaces/"):
        # Pydantic's default validation response includes the rejected input.
        # Keep submitted passwords, tokens and uploaded images out of errors.
        return JSONResponse({"detail":"请求内容无效，请检查输入长度与格式"},status_code=422)
    if request.url.path.startswith(("/api/mcp/","/api/ai/")):
        return JSONResponse({"detail":"MCP请求内容无效"},status_code=422)
    if request.url.path.startswith("/api/automation/test/"):
        return JSONResponse({"detail":"测试请求无效，请检查任务配置"},status_code=422)
    if request.url.path.startswith(("/api/config/backup/","/api/config/credentials/","/api/settings/clear-")):
        return JSONResponse({"detail":"备份请求内容无效，请检查密码和文件"},status_code=422)
    return await request_validation_exception_handler(request,e)
@app.exception_handler(UserError)
async def user_error(request,e):
    if request.method=="POST":
        route=getattr(request.scope.get("route"),"path","")
        kind=next((k for prefix,k in (("/api/sources","archive"),("/api/backfill","archive"),("/api/archive","archive"),("/api/download","download"),("/api/jobs","download"),("/api/rules","forward"),("/api/schedules","schedule"),("/api/account","account"),("/api/settings","config"),("/api/maintenance","maintenance")) if route.startswith(prefix)),None)
        if kind and route not in ("/api/download/inspect","/api/jobs/{jid}","/api/archive/flush-now"):
            try:db.log(kind,f"操作未完成 {route}：{e}","warning")
            except Exception:pass
    return JSONResponse({"detail":str(e)},status_code=400)
@app.get("/healthz")
async def health():return {"ok":True,"version":VERSION}
def auth_session(request:Request):
    token=request.cookies.get("tghub_session","")
    csrf=shared_db.session(token)
    if not csrf:raise HTTPException(401,"请先登录")
    if request.method not in ("GET","HEAD") and not secrets.compare_digest(request.headers.get("x-csrf-token",""),csrf):
        raise HTTPException(403,"无效的操作令牌")
    return csrf
def auth(csrf=Depends(auth_session)):
    return csrf

LOGIN_WINDOW=300
LOGIN_PER_IP=8
LOGIN_GLOBAL=120
LOGIN_MAX_ACTIVE_PER_IP=2
LOGIN_MAX_ACTIVE=4
attempts={}
_login_global=deque()
_login_active={}
_login_active_total=0

def _reserve_login(addr):
    # No await between observing and reserving: concurrent HTTP requests
    # cannot pass the same stale counter then overwrite each other's failures.
    now=time.monotonic()
    cutoff=now-LOGIN_WINDOW
    for host,q in list(attempts.items()):
        while q and q[0][0]<=cutoff:q.popleft()
        if not q:attempts.pop(host,None)
    while _login_global and _login_global[0][0]<=cutoff:_login_global.popleft()
    if len(attempts.get(addr,()))>=LOGIN_PER_IP or len(_login_global)>=LOGIN_GLOBAL:
        raise HTTPException(429,"尝试过多，请五分钟后重试",headers={"Retry-After":str(LOGIN_WINDOW)})
    global _login_active_total
    if _login_active_total>=LOGIN_MAX_ACTIVE or _login_active.get(addr,0)>=LOGIN_MAX_ACTIVE_PER_IP:
        raise HTTPException(429,"登录验证繁忙，请稍后重试",headers={"Retry-After":"1"})
    ticket=(now,object())
    attempts.setdefault(addr,deque()).append(ticket)
    _login_global.append(ticket)
    _login_active[addr]=_login_active.get(addr,0)+1
    _login_active_total+=1
    return ticket

def _release_login(addr,task=None):
    global _login_active_total
    _login_active_total-=1
    _login_active[addr]-=1
    if not _login_active[addr]:_login_active.pop(addr)
    # A disconnected HTTP caller does not cancel the password hashing thread;
    # retrieve any eventual error and release its slot only once it has exited.
    if task is not None and not task.cancelled():task.exception()

def _successful_login(addr,ticket):
    q=attempts.get(addr)
    if q is not None:
        try:q.remove(ticket)
        except ValueError:pass
        if not q:attempts.pop(addr,None)
    try:_login_global.remove(ticket)
    except ValueError:pass

class Login(BaseModel):
    username:str=Field(min_length=1,max_length=32)
    password:str=Field(min_length=1,max_length=db.MAX_ADMIN_PASSWORD)
def session_details(csrf):
    cfg=db.admin_credentials()
    return {"csrf":csrf,"username":cfg["admin_username"],"password_is_default":cfg["password_is_default"],"timezone":shared_db.settings()["timezone"]}
@app.post("/api/login")
async def login(body:Login,request:Request):
    addr=request.client.host if request.client else "unknown"
    ticket=_reserve_login(addr)
    try:
        cfg=db.admin_credentials()
        worker=asyncio.create_task(asyncio.to_thread(db.verify_password,body.password,cfg["password_hash"]))
    except BaseException:
        _release_login(addr)
        raise
    worker.add_done_callback(lambda task:_release_login(addr,task))
    ok=await asyncio.shield(worker)
    if not (ok and secrets.compare_digest(body.username.encode(),cfg["admin_username"].encode())):
        raise HTTPException(401,"用户名或密码错误")
    _successful_login(addr,ticket)
    created=db.new_session(cfg['password_hash'],cfg['admin_username'])
    if created is None:raise HTTPException(409,"管理员信息已变化，请重新登录")
    token,csrf=created
    r=JSONResponse(session_details(csrf))
    r.set_cookie("tghub_session",token,httponly=True,samesite="strict",secure=secure_login_cookie(request),max_age=604800,path="/")
    return r
@app.get("/api/session")
async def get_session(csrf=Depends(auth_session)):return session_details(csrf)
@app.post("/api/logout")
async def logout(request:Request,csrf=Depends(auth_session)):
    db.logout(request.cookies["tghub_session"])
    r=JSONResponse({"ok":True});r.delete_cookie("tghub_session",path="/");return r
@app.get("/api/admin/profile")
async def admin_profile(csrf=Depends(auth)):
    cfg=shared_db.settings()
    return {"username":cfg["admin_username"],"avatar":cfg.get("admin_avatar",""),"password_is_default":cfg["password_is_default"]}
def process_avatar(content):
    from PIL import Image,ImageOps
    if not content:return ""
    try:
        data=base64.b64decode(content,validate=True)
        if len(data)>2*1024*1024:raise ValueError("size")
        with Image.open(io.BytesIO(data)) as im:
            if im.format not in ("PNG","JPEG","WEBP") or im.width*im.height>16000000 or max(im.size)>4096:raise ValueError("format")
            im.load()
            clean=ImageOps.fit(ImageOps.exif_transpose(im).convert("RGB"),(192,192),method=Image.Resampling.LANCZOS)
            reencoded=Image.new("RGB",(192,192));reencoded.paste(clean)
            out=io.BytesIO();reencoded.save(out,format="PNG",optimize=True)
        return "data:image/png;base64,"+base64.b64encode(out.getvalue()).decode("ascii")
    except (ValueError,binascii.Error,OSError,Image.DecompressionBombError):raise UserError("请选择 2MB 以内的 PNG、JPEG 或 WebP 图片")
class ProfileChange(BaseModel):
    username:str|None=Field(default=None,max_length=32)
    password:str|None=Field(default=None,max_length=db.MAX_ADMIN_PASSWORD)
    avatar:str|None=Field(default=None,max_length=2800000)
@app.post("/api/admin/profile")
async def save_admin_profile(body:ProfileChange,request:Request,csrf=Depends(auth)):
    if body.username is not None and not db.valid_username(body.username):raise UserError("用户名仅支持字母、数字、点、下划线、横线，最多32位")
    if body.password and body.password.strip().casefold()=="admin":raise UserError("不能使用公开的旧默认密码，请选择其他密码")
    avatar=await asyncio.to_thread(process_avatar,body.avatar) if body.avatar is not None else None
    new_hash=await asyncio.to_thread(db.hash_password,body.password) if body.password else None
    result=db.update_admin_profile(request.cookies.get("tghub_session",""),csrf,username=body.username,new_hash=new_hash,new_default=False,avatar=avatar)
    if result is None:raise HTTPException(401,"登录已失效，请重新登录")
    if result["changed"]:db.log("auth","管理员个人信息已更新")
    if result["reauth"]:
        r=JSONResponse(result);r.delete_cookie("tghub_session",path="/");return r
    return {**result,**await admin_profile(csrf)}
def public_config():
    cfg=db.settings();cfg.pop("password_hash",None);cfg.pop("admin_avatar",None);cfg.pop("archive_enabled",None);cfg.pop("retention_days",None);cfg.pop("archive_schema_v2",None);cfg.pop("archive_file_stats_v1",None);cfg.pop("archive_db_only_v1",None);cfg.pop("log_maintenance_last_day",None)
    for key in ("api_hash","bot_token","proxy"):
        cfg[key+"_configured"]=bool(cfg.pop(key,None))
    return cfg
_dashboard_file_cache={}
def dashboard_file_bytes(root):
    # Count saved files in this account, not historical download records.
    # Cleared records and deduplicated paths do not distort disk usage.
    import stat
    try:
        if root.resolve()!=root or not stat.S_ISDIR(root.lstat().st_mode):return None
        seen=set();total=0
        for kind in ("files","photos","videos","audios","texts"):
            folder=root/kind
            if not folder.exists():continue
            if folder.is_symlink() or not folder.is_dir():continue
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.name.startswith(".tg-") and entry.name.endswith(".part"):continue
                    try:
                        info=entry.stat(follow_symlinks=False)
                        ident=(info.st_dev,info.st_ino)
                        if stat.S_ISREG(info.st_mode) and ident not in seen:
                            total+=info.st_size;seen.add(ident)
                    except OSError:continue
        return total
    except OSError:return None

# Limit parallel heavyweight reads for this workspace; the ordinary archive
# overlay lock still guarantees a consistent view and all write paths are unchanged.
_nav_slots=asyncio.Semaphore(3)
_nav_heavy_slots=asyncio.Semaphore(1)
async def _nav_read(fn,*args,heavy=False,request=None):
    slots=_nav_heavy_slots if heavy else _nav_slots
    if request is None:await slots.acquire()
    else:
        # Only queued reads check their own disconnect. No background timer:
        # an abandoned page is not worth starting another large DB query.
        while True:
            if await request.is_disconnected():raise HTTPException(499,"页面已切换")
            try:
                await asyncio.wait_for(slots.acquire(),.1)
                break
            except asyncio.TimeoutError:continue
        try:
            if await request.is_disconnected():raise HTTPException(499,"页面已切换")
        except BaseException:
            slots.release()
            raise
    # A disconnected browser cannot interrupt an in-flight SQLite query. Hold
    # its slot until the worker really finishes; queued callers can cancel.
    task=asyncio.create_task(asyncio.to_thread(fn,*args))
    def finished(done):
        slots.release()
        if not done.cancelled():done.exception()
    task.add_done_callback(finished)
    return await asyncio.shield(task)

def _dashboard_stats():
    queries={
        "messages":"SELECT count(*) n FROM (SELECT DISTINCT chat,mid FROM archive_records WHERE NOT EXISTS(SELECT 1 FROM archive_hidden h WHERE h.scope=archive_records.scope AND h.batch=archive_records.batch AND h.chat=archive_records.chat AND h.mid=archive_records.mid))","sources":"SELECT count(*) n FROM sources",
        "queued":"SELECT count(*) n FROM jobs WHERE status IN ('queued','running','finalizing','paused')",
        "completed":"SELECT count(*) n FROM jobs WHERE status='complete'","failed":"SELECT count(*) n FROM jobs WHERE status='failed'",
        "rules":"SELECT count(*) n FROM rules WHERE enabled=1","schedules":"SELECT count(*) n FROM schedules WHERE enabled=1",
        "bytes":"SELECT COALESCE(sum(bytes),0) n FROM jobs WHERE status='complete'"}
    with db.read_snapshot(visible=True) as c:
        return {key:c.execute(query).fetchone()["n"] for key,query in queries.items()}

_dashboard_file_task=None
async def _refresh_dashboard_files(root):
    global _dashboard_file_task
    try:
        try:value=await asyncio.to_thread(dashboard_file_bytes,root)
        except Exception:value=None
        if db.DOWNLOADS==root:
            _dashboard_file_cache.clear()
            _dashboard_file_cache[str(root)]=(time.monotonic(),value)
    finally:_dashboard_file_task=None

def _dashboard_read(root):
    import shutil
    stats=_dashboard_stats()
    try:disk=shutil.disk_usage(root)
    except OSError:disk=shutil.disk_usage(registry.download_root())
    return stats,disk,engine.state(),public_config(),log_maintenance.recent_activity()

@app.get("/api/dashboard")
async def dashboard(request:Request,csrf=Depends(auth)):
    global _dashboard_file_task
    root=db.DOWNLOADS
    stats,disk,state,config,events=await _nav_read(_dashboard_read,root,request=request)
    now=time.monotonic();cached=_dashboard_file_cache.get(str(root))
    if cached is None or now-cached[0]>=30:
        if _dashboard_file_task is None or _dashboard_file_task.done():
            _dashboard_file_task=asyncio.create_task(_refresh_dashboard_files(root))
    stats["files_bytes"]=cached[1] if cached else None
    stats["files_calculating"]=bool(_dashboard_file_task and not _dashboard_file_task.done())
    return {"stats":stats,"engine":state,"config":config,"disk":{"free":disk.free,"total":disk.total},"events":events}
@app.post("/api/dashboard/activity/clear")
async def clear_dashboard_activity(csrf=Depends(auth)):
    return {"cleared":log_maintenance.clear_recent_activity()}
class Settings(BaseModel):
    api_id:int|None=None
    api_hash:str|None=Field(default=None,max_length=64)
    bot_token:str|None=Field(default=None,max_length=256)
    allowed_ids:list[int]|None=None
    proxy:str|None=Field(default=None,max_length=512)
    user_enabled:bool|None=None;bot_enabled:bool|None=None;forward_enabled:bool|None=None;schedule_enabled:bool|None=None
    timezone:str|None=None;archive_default_retention:int|None=Field(default=None,ge=0,le=3650);archive_projection_minutes:int|None=Field(default=None,ge=1,le=60,strict=True)
@app.get("/api/settings")
async def get_settings(csrf=Depends(auth)):return await _nav_read(public_config)
@app.post("/api/settings")
async def save_settings(body:Settings,csrf=Depends(auth)):
    data=body.model_dump(exclude_none=True);old=db.settings()
    if "timezone" in data:
        if data["timezone"]!=old["timezone"]:raise UserError("执行时区由 Docker Compose 的 TZ 配置决定")
        data.pop("timezone")
    for secret in ("api_hash","bot_token","proxy"):
        if secret in data and not data[secret]:data.pop(secret)
    merged={**old,**data}
    if merged["api_id"] and not 1<=merged["api_id"]<2**31:raise UserError("API ID 无效")
    if merged["api_hash"] and not re.fullmatch(r"[0-9a-fA-F]{32}",merged["api_hash"]):raise UserError("API Hash 格式不正确")
    if merged["bot_token"] and not re.fullmatch(r"\d+:[A-Za-z0-9_-]{20,}",merged["bot_token"]):raise UserError("Bot Token 格式不正确")
    if merged["allowed_ids"] and any(i<=0 or i>=2**52 for i in merged["allowed_ids"]):raise UserError("仅接受有效的个人用户数字 ID")
    if "allowed_ids" in data:data["allowed_ids"]=list(dict.fromkeys(data["allowed_ids"]))
    if merged["bot_enabled"] and (not merged["bot_token"] or not merged["allowed_ids"] or not merged["api_id"] or not merged["api_hash"]):raise UserError("启用 Bot 前必须配置 API、Token 及允许使用的用户 ID")
    if merged["user_enabled"] and (not merged["api_id"] or not merged["api_hash"]):raise UserError("启用个人账号前请填写 API ID 和 Hash")
    try:ZoneInfo(merged["timezone"])
    except Exception:raise UserError("时区不正确")
    if merged["proxy"]:
        u=urlsplit(merged["proxy"])
        try:valid=u.scheme in ("socks5","socks4","http") and u.hostname and u.port
        except ValueError:valid=False
        if not valid:raise UserError("代理地址格式不正确")
    if merged["bot_token"]:
        try:registry.claim_bot(db.WORKSPACE_ID,merged["bot_token"])
        except registry.WorkspaceError as e:raise UserError(str(e))
    db.save_settings(data)
    for key,kind,label in (("forward_enabled","forward","自动转发总开关"),("schedule_enabled","schedule","定时任务总开关"),("user_enabled","account","个人账号开关"),("bot_enabled","account","机器人开关")):
        if key in data and old.get(key)!=data[key]:db.log(kind,label+"："+("已开启" if data[key] else "已关闭"))
    if "archive_projection_minutes" in data and old.get("archive_projection_minutes")!=data["archive_projection_minutes"]:db.log("config",f"消息归档间隔设置：{data['archive_projection_minutes']} 分钟")
    if any(k in data and old.get(k)!=data[k] for k in ("api_id","api_hash","bot_token","proxy","allowed_ids")):db.log("account","Telegram 账号或机器人连接配置已更新")
    return public_config()
@app.post("/api/account/logout-user")
async def logout_user(csrf=Depends(auth)):
    if history_active:raise UserError("历史同步正在运行，请稍后退出")
    return await engine.logout_personal()
@app.post("/api/account/qr")
async def start_qr(csrf=Depends(auth)):return await engine.begin_qr()
class Code(BaseModel):password:str=Field(max_length=256)
@app.post("/api/account/2fa")
async def account_2fa(body:Code,csrf=Depends(auth)):
    try:return await engine.password(body.password)
    except UserError:raise
    except Exception:raise UserError("两步验证失败")
@app.get("/api/account/state")
async def account_state(csrf=Depends(auth)):return await _nav_read(engine.state)
@app.post("/api/account/test-user")
async def test_user_connection(csrf=Depends(auth)):return await engine.test_user_connection()
class TestBot(BaseModel):
    user_id:int=Field(gt=0,lt=2**52)
@app.post("/api/account/test-bot")
async def test_bot_connection(body:TestBot,csrf=Depends(auth)):return await engine.test_bot_connection(body.user_id)
@app.get("/api/dialogs")
async def dialogs(csrf=Depends(auth)):return engine.cached_dialogs()
@app.post("/api/dialogs/refresh")
async def refresh_dialogs(csrf=Depends(auth)):
    try:return await engine.dialogs()
    except UserError as e:
        db.log("account",f"刷新会话缓存失败：{e}","warning")
        raise
class Source(BaseModel):
    ref:str=Field(min_length=1,max_length=512)
    title:str=Field(default="",max_length=150)
    keyword:str=Field(default="",max_length=200)
class ResolveSource(BaseModel):
    ref:str=Field(min_length=1,max_length=512)
class SourceEdit(BaseModel):
    title:str=Field(min_length=1,max_length=150)
    keyword:str=Field(default="",max_length=200)
    retention_days:int=Field(ge=0,le=3650)
class Toggle(BaseModel):enabled:bool
class RemoveSource(BaseModel):erase:bool=False
@app.get("/api/archive/info")
async def archive_info(check:bool=False,csrf=Depends(auth)):
    # The legacy check parameter is accepted but never accesses TXT files.
    return archive_metadata()
def archive_metadata():
    return {"storage":"database","default_retention":archive_store.default_days(),"pending_messages":archive_store.pending(),"projection_minutes":engine.archive_projection_minutes(),"projection_busy":engine.archive_projection_busy(),"connected":engine.user_status=="已连接"}
@app.post("/api/archive/flush-now")
async def archive_flush_now(csrf=Depends(auth)):
    # Deliberately independent of Telegram connection and history sync.
    return await engine.flush_archive_now()

class ClearLive(BaseModel):
    chat:str=Field(min_length=1,max_length=150)
    start:date|None=None
    end:date|None=None
@app.post("/api/archive/clear-live")
async def clear_live(body:ClearLive,csrf=Depends(auth)):
    if body.start and body.end and body.start>body.end:raise UserError("开始日期不能晚于结束日期")
    n=await asyncio.to_thread(archive_store.clear_live,body.chat,str(body.start or ""),str(body.end or ""))
    return {"deleted_records":n}
def source_snapshot():
    rows=archive_store.source_rows()
    for r in rows:
        heartbeat=engine.archive_checked.get(r["chat"])
        if r["enabled"] and engine.user_status=="已连接" and heartbeat and heartbeat[0]==r["archive_started_at"]:
            r["last_checked_at"]=heartbeat[1]
        r["status"]="已暂停" if not r["enabled"] else "账号未连接" if engine.user_status!="已连接" else "采集异常" if r["last_error"] else ("实时采集中" if r["live_count"] else "等待新消息")
    return rows
@app.get("/api/sources")
async def sources(request:Request,csrf=Depends(auth)):return await _nav_read(source_snapshot,heavy=True,request=request)
@app.get("/api/archive/source-state")
async def archive_source_state(request:Request,check:bool=False,csrf=Depends(auth),q:str="",status:str="",limit:int|None=None,offset:int=0):
    rows,meta=await _nav_read(_source_payload,heavy=True,request=request)
    if limit is None:return {"sources":rows,"meta":meta}
    try:return {**archive_lists.source_page(rows,q,status,limit,offset),"meta":meta}
    except ValueError as e:raise UserError(str(e))
def _source_payload():
    return source_snapshot(),archive_metadata()

# Only active SSE subscribers share a sub-second snapshot. Ordinary GET
# reads remain freshly queried, and no worker or polling survives idle clients.
_source_stream_lock=asyncio.Lock()
_source_stream_cache=(0,None)
async def _stream_payload():
    global _source_stream_cache
    async with _source_stream_lock:
        now=time.monotonic()
        stamp,value=_source_stream_cache
        if value is None or now-stamp>=.8:
            value=await _nav_read(_source_payload,heavy=True)
            _source_stream_cache=(time.monotonic(),value)
        return value

@app.get("/api/archive/source-events")
async def source_events(request:Request,csrf=Depends(auth),q:str="",status:str="",limit:int|None=None,offset:int=0):
    if limit is not None:
        try:archive_lists.source_page([],q,status,limit,offset)
        except ValueError as e:raise UserError(str(e))
    token=request.cookies.get("tghub_session","")
    async def stream():
        previous="";heartbeat=0;session_check=0
        while not await request.is_disconnected():
            row=await asyncio.to_thread(registry.get,db.WORKSPACE_ID)
            if not row or row["state"]!="active":break
            now=time.monotonic()
            if now>=session_check:
                if not await asyncio.to_thread(shared_db.session,token):break
                session_check=now+15
            rows,meta=await _stream_payload()
            payload={"sources":rows} if limit is None else archive_lists.source_page(rows,q,status,limit,offset)
            message=json.dumps({**payload,"meta":meta},ensure_ascii=False,separators=(",",":"))
            if message!=previous:
                previous=message;heartbeat=now+10
                yield "event: sources\ndata: "+message+"\n\n"
            elif now>=heartbeat:
                heartbeat=now+10;yield "event: heartbeat\ndata: {}\n\n"
            await asyncio.sleep(1)
    return StreamingResponse(stream(),media_type="text/event-stream",headers={"X-Accel-Buffering":"no","Cache-Control":"no-store"})
@app.get("/api/archive/sources")
async def archived_sources(csrf=Depends(auth)):return await _nav_read(archive_store.available_sources)
@app.post("/api/sources/resolve")
async def source_resolve(body:ResolveSource,csrf=Depends(auth)):return await engine.resolve(body.ref)
@app.post("/api/sources")
async def source_add(body:Source,csrf=Depends(auth)):
    v=await engine.resolve(body.ref)
    # Manual add is an explicit request to start collecting subsequent live
    # events. Resolve/check permission first; insert enabled + generation
    # atomically, and never change an existing or imported source on conflict.
    generation=db.utcnow()
    n=db.write("INSERT OR IGNORE INTO sources(chat,title,keyword,enabled,retention_days,archive_started_at) VALUES(?,?,?,1,?,?)",(v["chat"],body.title.strip() or v["title"],body.keyword,archive_store.default_days(),generation))
    if not n:raise UserError("该来源已存在，请在列表中编辑")
    db.log("archive",f"添加来源：{body.title.strip() or v['title']} ({v['chat']})，已开启实时归档，仅采集后续新消息")
    return v
@app.post("/api/sources/{chat}/edit")
async def source_edit(chat:str,body:SourceEdit,csrf=Depends(auth)):
    if not body.title.strip():raise UserError("显示名称不能为空")
    if not db.write("UPDATE sources SET title=?,keyword=?,retention_days=? WHERE chat=?",(body.title.strip(),body.keyword,body.retention_days,chat)):raise UserError("来源不存在")
    await asyncio.to_thread(archive_store.clean_retention)
    db.log("archive",f"来源设置已保存：{body.title.strip()} ({chat})，保留 {body.retention_days} 天")
    return {"ok":True}
@app.post("/api/sources/{chat}/toggle")
async def source_toggle(chat:str,body:Toggle,csrf=Depends(auth)):
    current=db.rows("SELECT * FROM sources WHERE chat=?",(chat,))
    if not current:raise UserError("来源不存在")
    if body.enabled and not current[0]["enabled"]:
        resolved=await engine.resolve(chat)
        generation=db.utcnow()
        with db.conn(barrier=True) as c:
            c.execute("BEGIN IMMEDIATE")
            if resolved["chat"]!=chat:
                if c.execute("SELECT 1 FROM sources WHERE chat=?",(resolved["chat"],)).fetchone():raise UserError("该会话已存在，请直接启用已有来源")
                c.execute("UPDATE sources SET chat=? WHERE chat=? AND enabled=0",(resolved["chat"],chat))
                chat=resolved["chat"]
            c.execute("UPDATE sources SET enabled=1,archive_started_at=?,last_error='',last_checked_at='' WHERE chat=? AND enabled=0",(generation,chat))
    elif not body.enabled:
        db.write("UPDATE sources SET enabled=0,last_error='' WHERE chat=?",(chat,))
    if bool(current[0]["enabled"])!=body.enabled:db.log("archive",f"来源{'已启用' if body.enabled else '已暂停'}：{current[0]['title']} ({chat})")
    return {"ok":True}
@app.post("/api/sources/{chat}/retry")
async def retry_source(chat:str,csrf=Depends(auth)):
    return await engine.retry_archive_source(chat)
@app.post("/api/sources/{chat}/remove")
async def source_remove(chat:str,body:RemoveSource,csrf=Depends(auth)):
    before=db.rows("SELECT title FROM sources WHERE chat=?",(chat,))
    n=archive_store.remove_source(chat,body.erase)
    if n is None:raise UserError("来源不存在")
    if n=="busy":raise UserError("此会话有正在运行的历史任务，请完成后再清理")
    db.log("archive",f"来源已移除：{before[0]['title'] if before else chat} ({chat})，{'清理本地记录 '+str(n)+' 条' if body.erase else '保留已有归档'}")
    return {"ok":True,"deleted_records":n}
class SourceBatch(BaseModel):
    chats:list[str]=Field(min_length=1,max_length=300)
    action:str
    retention_days:int|None=Field(default=None,ge=0,le=3650)
    start:date|None=None
    end:date|None=None
    erase:bool=False

@app.post("/api/sources/batch")
async def batch_sources(body:SourceBatch,csrf=Depends(auth)):
    if body.action not in ("enable","pause","retention","clear","remove"):raise UserError("无效批量操作")
    if body.action=="retention" and body.retention_days is None:raise UserError("请填写保留天数")
    if body.start and body.end and body.start>body.end:raise UserError("开始日期不能晚于结束日期")
    results=[]
    for chat in dict.fromkeys(body.chats):
        try:
            if not db.rows("SELECT 1 FROM sources WHERE chat=?",(chat,)):raise UserError("来源不存在")
            if body.action in ("enable","pause"):
                await source_toggle(chat,Toggle(enabled=body.action=="enable"),csrf)
            elif body.action=="retention":
                db.write("UPDATE sources SET retention_days=? WHERE chat=?",(body.retention_days,chat))
            elif body.action=="clear":
                await asyncio.to_thread(archive_store.clear_live,chat,str(body.start or ""),str(body.end or ""))
            elif body.action=="remove":
                n=await asyncio.to_thread(archive_store.remove_source,chat,body.erase)
                if n=="busy":raise UserError("存在运行中的历史任务")
                if n is None:raise UserError("来源不存在")
            results.append({"chat":chat,"ok":True})
        except UserError as ex:results.append({"chat":chat,"ok":False,"error":str(ex)})
        except Exception as ex:results.append({"chat":chat,"ok":False,"error":"操作失败："+type(ex).__name__})
    if body.action=="retention":await asyncio.to_thread(archive_store.clean_retention)
    success=sum(x["ok"] for x in results);failed=len(results)-success
    labels={"enable":"开启","pause":"暂停","retention":"设置保留期","clear":"清理实时归档","remove":"移除"}
    db.log("archive",f"批量{labels[body.action]}来源：成功 {success}，失败 {failed}","warning" if failed else "info")
    for x in results:
        if not x["ok"]:db.log("archive",f"批量操作失败 来源 {x['chat']}：{x.get('error','未知错误')}","warning")
    return {"results":results,"success":success,"failed":failed}

def message_filters(chat="",q="",start="",end="",scope="all",sender="",task=""):
    args=[];where=["NOT EXISTS(SELECT 1 FROM archive_hidden h WHERE h.scope=archive_records.scope AND h.batch=archive_records.batch AND h.chat=archive_records.chat AND h.mid=archive_records.mid)"]
    tz=ZoneInfo(db.settings()["timezone"])
    if scope not in ("all","live","history"):raise UserError("记录类型无效")
    if task and scope!="history":task=""
    try:
        lo=datetime.fromisoformat(start+"T00:00:00").replace(tzinfo=tz).astimezone(timezone.utc).isoformat() if start else ""
        hi=(datetime.fromisoformat(end+"T00:00:00").replace(tzinfo=tz)+timedelta(days=1)).astimezone(timezone.utc).isoformat() if end else ""
    except ValueError:raise UserError("日期格式无效")
    if lo and hi and lo>=hi:raise UserError("开始日期不能晚于结束日期")
    for field,value,op in (("chat",chat,"="),("date",lo,">="),("date",hi,"<"),("sender",sender,"="),("scope",scope if scope!="all" else "","="),("batch",task,"=")):
        if value:where.append(field+op+"?");args.append(value)
    if q:where.append("(body LIKE ? OR filename LIKE ? OR sender LIKE ? OR reply_sender LIKE ? OR reply_text LIKE ?)");args.extend(["%"+q[:300]+"%"]*5)
    return (" WHERE "+" AND ".join(where) if where else ""),args
def query_message_page(chat="",q="",start="",end="",limit=100,offset=0,scope="all",sender="",task="",sort="desc"):
    where,args=message_filters(chat,q,start,end,scope,sender,task)
    direction="ASC" if sort=="asc" else "DESC"
    order="date "+direction+",chat "+direction+",mid "+direction
    # Rank only the winner keys (never message bodies). All flags use the
    # same filtered partition and ordering; filter-before-dedup is unchanged.
    cte="""WITH filtered AS (SELECT scope,batch,chat,mid,date FROM archive_records"""+where+"""), ranked AS (
      SELECT scope,batch,chat,mid,date,ROW_NUMBER() OVER w AS rn,
      MAX(scope='live') OVER w AS has_live, MAX(scope='history') OVER w AS has_history
      FROM filtered WINDOW w AS (PARTITION BY chat,mid ORDER BY CASE scope WHEN 'live' THEN 0 ELSE 1 END,batch DESC
      ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)) """
    with db.read_snapshot(visible=True) as c:
        # The TEMP overlay is connection-private. Capture its bounded rows
        # once, so body lookups do not consult mutable global pending state.
        buffered={}
        if c.execute("SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='buffered_records'").fetchone():
            buffered={tuple(r)[:4]:dict(r) for r in c.execute("SELECT * FROM temp.buffered_records")}
        # A history task selects one scope/batch, unique by the primary key.
        # Ordinary live rows use batch=''; prove no legacy live batch and, for
        # all-scope, no history rows in the same snapshot before bypassing rank.
        single=scope=="history" and bool(task)
        live_only=scope=="live" or (scope=="all" and not any(k[0]=="history" for k in buffered)
            and not c.execute("SELECT 1 FROM main.archive_records WHERE scope='history' LIMIT 1").fetchone())
        if live_only and not any(k[0]=="live" and k[1] for k in buffered):
            single=not c.execute("SELECT 1 FROM main.archive_records WHERE scope='live' AND batch>'' LIMIT 1").fetchone()
        if single:
            total=c.execute("SELECT count(*) FROM archive_records"+where,args).fetchone()[0]
            flags="1 has_live,0 has_history" if live_only else "0 has_live,1 has_history"
            keys=c.execute("SELECT scope,batch,chat,mid,"+flags+" FROM archive_records"+where+" ORDER BY "+order+" LIMIT ? OFFSET ?",(*args,limit,offset)).fetchall()
        else:
            total=c.execute("SELECT count(*) FROM (SELECT chat,mid FROM archive_records"+where+" GROUP BY chat,mid)",args).fetchone()[0]
            keys=c.execute(cte+"SELECT scope,batch,chat,mid,has_live,has_history FROM ranked WHERE rn=1 ORDER BY "+order+" LIMIT ? OFFSET ?",(*args,limit,offset)).fetchall()
        # The visible TEMP overlay and pinned main SQLite read transaction
        # are one coherent snapshot, including edits/deletes and reply state.
        # Full values can therefore be loaded by indexed point lookups.
        rows=[]
        for key in keys:
            identity=tuple(key)[:4]
            pending=buffered.get(identity)
            if pending is not None:row=pending.copy()
            else:row=dict(c.execute("SELECT * FROM main.archive_records WHERE scope=? AND batch=? AND chat=? AND mid=?",identity).fetchone())
            row["has_live"]=key["has_live"];row["has_history"]=key["has_history"]
            rows.append(row)
    for row in rows:row["link"]=archive_store.record_link(row)
    return {"items":rows,"total":total}
def query_messages(chat="",q="",start="",end="",limit=100,offset=0,scope="all",sender="",task="",sort="desc"):
    return query_message_page(chat,q,start,end,limit,offset,scope,sender,task,sort)["items"]
@app.get("/api/messages")
async def messages(request:Request,chat:str="",q:str="",start:str="",end:str="",limit:int=100,offset:int=0,scope:str="all",sender:str="",task:str="",sort:str="desc",csrf=Depends(auth)):
    return await _nav_read(query_messages,chat,q,start,end,max(1,min(200,limit)),max(0,offset),scope,sender,task,sort,heavy=True,request=request)
@app.get("/api/messages/search")
async def search_messages(request:Request,chat:str="",q:str="",start:str="",end:str="",limit:int=100,offset:int=0,scope:str="all",sender:str="",task:str="",sort:str="desc",csrf=Depends(auth)):
    return await _nav_read(query_message_page,chat,q,start,end,max(1,min(200,limit)),max(0,offset),scope,sender,task,sort,heavy=True,request=request)
@app.get("/api/messages/senders")
async def message_senders(chat:str="",scope:str="all",task:str="",q:str="",csrf=Depends(auth)):
    where,args=message_filters(chat=chat,scope=scope,task=task)
    where+=(" AND " if where else " WHERE ")+"sender LIKE ?";args.append("%"+q[:100]+"%")
    return db.rows("SELECT sender,count(DISTINCT chat||':'||mid) n FROM archive_records"+where+" GROUP BY sender ORDER BY n DESC,sender LIMIT 200",args)
@app.get("/api/messages/export")
async def export(chat:str="",q:str="",start:str="",end:str="",format:str="txt",scope:str="all",sender:str="",task:str="",sort:str="desc",csrf=Depends(auth)):
    result=query_message_page(chat,q,start,end,50001,0,scope,sender,task,sort);data=result["items"]
    if not data:raise UserError("所选范围没有记录，请先同步或调整筛选条件")
    if result["total"]>50000:raise UserError("导出范围太大，请缩小筛选范围")
    tz=archive_store.zone()
    if format=="json":content=json.dumps(data,ensure_ascii=False,indent=2);typ="application/json"
    elif format=="html":content="<!doctype html><meta charset=utf-8><title>TG Hub</title><h1>归档聊天记录</h1>"+''.join("<article><p>"+html.escape(f'{datetime.fromisoformat(m["date"]).astimezone(tz).isoformat()} • {m["title"]} • {m["sender"]}')+"</p><pre>"+html.escape(archive_store.display_text(m))+"</pre>"+('<a href="'+html.escape(m["link"],quote=True)+'" rel="noopener noreferrer" target="_blank">打开 Telegram 原消息</a>' if m["link"] else "")+"</article>" for m in data);typ="text/html"
    elif format=="txt":content="".join(archive_store.log_text(m,tz) for m in data);typ="text/plain"
    else:raise UserError("格式仅支持 TXT、JSON、HTML")
    return Response(content,media_type=typ,headers={"Content-Disposition":f'attachment; filename="tg-hub-export.{format}"'})
class Backfill(BaseModel):
    chat:str;start:date;end:date;limit:int=Field(default=5000,ge=1,le=10000)
async def launch_history(task):
    jid=task["id"]
    label=f"历史同步任务 {jid[:12]} · {task['title']} ({task['chat']})"
    db.log("archive",f"{label} 开始，日期 {task['start']} 至 {task['end']}，扫描上限 {task['scan_limit']} 条")
    result=dict(archive_store.STAT_DEFAULT)
    last=0
    def progress(p):
        nonlocal last
        result.update(p)
        if p["scanned"]-last>=25:
            archive_store.update_task(jid,result)
            last=p["scanned"]
    try:
        result.update(await engine.backfill(task,progress))
        archive_store.update_task(jid,result,"complete")
        db.log("archive",f"{label} 完成：扫描 {result.get('scanned',0)} 条，新增 {result.get('new',0)}，已存在 {result.get('existing',0)}")
    except asyncio.CancelledError:
        archive_store.update_task(jid,result,"interrupted","同步已中断，可重新同步");db.log("archive",f"{label} 中断，可重新同步","warning");raise
    except Exception as ex:
        detail=db.safe_log_detail(str(ex) if isinstance(ex,UserError) else "同步失败（"+type(ex).__name__+"）")
        archive_store.update_task(jid,result,"failed",detail)
        db.log("archive",f"{label} 失败：{detail}；已扫描 {result.get('scanned',0)} 条","error")
    finally:
        history_active.pop(jid,None)
@app.post("/api/backfill")
async def backfill(body:Backfill,csrf=Depends(auth)):
    if body.end<body.start or (body.end-body.start).days>366:raise UserError("日期范围须在一年以内，开始日期不能晚于结束日期")
    if history_active:raise UserError("已有历史同步任务运行")
    engine.require_user()
    src=db.rows("SELECT title,keyword FROM sources WHERE chat=?",(body.chat,))
    if not src:raise UserError("请选择一个已添加的来源")
    task,created=archive_store.create_task_once(body.chat,src[0]["title"],src[0]["keyword"],str(body.start),str(body.end),body.limit)
    if not created:
        db.log("archive",f"历史同步复用既有任务 {task['id'][:12]}：{task['title']} ({task['chat']})")
        return {"id":task["id"],"reused":True}
    history_active[task["id"]]=asyncio.create_task(launch_history(task))
    return {"id":task["id"],"reused":False}
def _backfill_status(include_task):
    rows=archive_store.tasks()
    if include_task and not any(r["id"]==include_task for r in rows):
        task=archive_store.task(include_task)
        if task:rows.append(task)
    stored={r["batch"]:r["n"] for r in db.rows("SELECT batch,count(*) n FROM archive_records WHERE scope='history' AND NOT EXISTS(SELECT 1 FROM archive_hidden h WHERE h.scope=archive_records.scope AND h.batch=archive_records.batch AND h.chat=archive_records.chat AND h.mid=archive_records.mid) GROUP BY batch")}
    for row in rows:
        row["stored_count"]=stored.get(row["id"],0)
    return rows
@app.get("/api/backfill")
async def backfill_status(request:Request,csrf=Depends(auth),include_task:str=""):
    return await _nav_read(_backfill_status,include_task,heavy=True,request=request)
@app.get("/api/backfill/list")
async def backfill_list(request:Request,chat:str="",start:str="",end:str="",status:str="",limit:int=30,offset:int=0,csrf=Depends(auth)):
    try:return await _nav_read(archive_lists.history_page,chat,start,end,status,limit,offset,heavy=True,request=request)
    except ValueError as e:raise UserError(str(e))
@app.post("/api/backfill/{jid}/retry")
async def history_retry(jid:str,csrf=Depends(auth)):
    if history_active:raise UserError("已有历史同步任务运行")
    engine.require_user()
    if jid.startswith("legacy-"):raise UserError("旧版导入任务请通过新的历史同步重新读取")
    if history_active:raise UserError("已有历史同步任务运行")
    task=archive_store.retry_task(jid)
    if not task:raise UserError("任务不存在或正在运行")
    history_active[jid]=asyncio.create_task(launch_history(task))
    return {"id":jid}
@app.post("/api/backfill/{jid}/delete")
async def history_delete(jid:str,csrf=Depends(auth)):
    n=archive_store.delete_task(jid)
    if n is None:raise UserError("任务不存在")
    if n=="busy":raise UserError("正在同步的任务不能删除")
    db.log("archive",f"历史任务已删除 {jid[:12]}，移除记录 {n} 条")
    return {"ok":True,"deleted_records":n}
class Link(BaseModel):url:str=Field(min_length=1,max_length=4096)
@app.get("/api/download/engines")
async def download_engines(csrf=Depends(auth)):
    from . import link_tasks
    return link_tasks.engine_state()
@app.post("/api/download/inspect")
async def inspect_link(body:Link,csrf=Depends(auth)):
    v=await engine.inspect_download(body.url);key=secrets.token_hex(16)
    for k,x in list(inspect_cache.items()):
        if time.monotonic()-x["time"]>600:inspect_cache.pop(k,None)
    inspect_cache[key]={"time":time.monotonic(),"value":v}
    return {"id":key,**{k:x for k,x in v.items() if k!="external"}}
class DownloadRequest(BaseModel):id:str; kinds:list[str]
@app.post("/api/download/queue")
async def queue(body:DownloadRequest,csrf=Depends(auth)):
    p=inspect_cache.get(body.id)
    if not p or time.monotonic()-p["time"]>600:raise UserError("预览已过期，请重新解析")
    v=p["value"];chosen=set(body.kinds)
    jobs=await engine.queue_preview(v,chosen)
    return {"jobs":jobs}
@app.get("/api/jobs")
async def jobs(status:str="",page:int|None=None,page_size:int|None=None,csrf=Depends(auth)):
    if page is None and page_size is None:return await _nav_read(download_queue.list_jobs,status,engine.busy)
    return await _nav_read(download_queue.page_jobs,status,engine.busy,page or 1,page_size or 20)
@app.get("/api/download/info")
async def download_info(csrf=Depends(auth)):
    return await _nav_read(download_queue.info,engine.busy)
@app.get("/api/jobs/clear-preview")
async def preview_clear_jobs(scope:str="terminal",csrf=Depends(auth)):
    # Freeze the list displayed in the confirmation dialog, so a download
    # completing while the modal is open cannot silently join file deletion.
    conditions={"terminal":"status IN ('complete','failed','cancelled')","completed":"status='complete'"}
    if scope not in conditions:raise UserError("未知清除范围")
    rows=db.rows("SELECT id FROM jobs WHERE "+conditions[scope]+" AND id<>? ORDER BY created,id LIMIT 500",(engine.busy or "",))
    return {"ids":[r["id"] for r in rows],"count":len(rows)}
class ClearJobs(BaseModel):
    scope:str="selected"
    ids:list[str]=Field(default_factory=list,max_length=500)
    delete_files:bool=False
@app.post("/api/jobs/clear")
async def clear_download_jobs(body:ClearJobs,csrf=Depends(auth)):
    try:return download_queue.clear_jobs(body.scope,body.ids,engine.busy,body.delete_files)
    except ValueError as e:raise UserError(str(e))
class JobAction(BaseModel):action:str
@app.post("/api/jobs/{jid}")
async def job_action(jid:str,body:JobAction,csrf=Depends(auth)):
    mapping={"pause":("paused",("running","queued")),"resume":("queued",("paused","failed")),"cancel":("cancelled",("running","queued","paused","failed"))}
    if body.action not in mapping:raise UserError("不支持的操作")
    target,states=mapping[body.action]
    before=db.rows("SELECT * FROM jobs WHERE id=?",(jid,))
    count=db.write("UPDATE jobs SET status=?,updated=? WHERE id=? AND status IN ("+",".join("?" for _ in states)+")",(target,db.utcnow(),jid,*states))
    action_label={"pause":"暂停","resume":"继续或重试","cancel":"取消"}[body.action]
    if not count:
        if before:db.log("download",download_queue.job_log_label(before[0])+" · "+action_label+"未执行 · 当前状态 "+download_queue.STATUS_LABELS.get(before[0]["status"],"未知"),"warning")
        else:db.log("download","下载任务不存在，无法执行"+action_label,"warning")
        raise UserError("任务当前无法执行此操作")
    if before:db.log("download",download_queue.job_log_label(before[0])+" · "+action_label+" · "+download_queue.STATUS_LABELS.get(before[0]["status"],"未知")+" → "+download_queue.STATUS_LABELS.get(target,"未知")+" · 已保存 "+download_queue.file_size(before[0]["bytes"]))
    return {"ok":True}
class AutomationTestPrepare(BaseModel):
    kind:str=Field(min_length=1,max_length=20)
    name:str=Field(min_length=1,max_length=100)
    target:str=Field(min_length=1,max_length=512)
    source:str=Field(default="",max_length=512)
    include:str=Field(default="",max_length=200)
    exclude:str=Field(default="",max_length=200)
    prefix:str=Field(default="",max_length=300)
    message_ref:str=Field(default="",max_length=512)
    message:str=Field(default="",max_length=4096)
    cron:str=Field(default="",max_length=128)
class AutomationTestSend(BaseModel):
    token:str=Field(min_length=48,max_length=48,pattern=r"^[0-9a-f]{48}$")
    confirm:bool=False
@app.post("/api/automation/test/prepare")
async def automation_test_prepare(body:AutomationTestPrepare,csrf=Depends(auth)):
    try:return await automation_test.prepare(body.model_dump(),csrf)
    except UserError as e:
        from .engine import diagnostic_label
        kind=body.kind if body.kind in ("forward","schedule") else "system"
        db.log(kind,"手动测试预览未完成 · "+diagnostic_label(body.name,100)+"："+diagnostic_label(str(e),160),"warning")
        raise
    except Exception as e:
        from .engine import diagnostic_reason,diagnostic_type
        kind=body.kind if body.kind in ("forward","schedule") else "system"
        db.log(kind,"手动测试预览未完成："+diagnostic_reason(e)+"（"+diagnostic_type(e)+"）","warning")
        raise UserError("测试未发送："+diagnostic_reason(e)) from None
@app.post("/api/automation/test/send")
async def automation_test_send(body:AutomationTestSend,csrf=Depends(auth)):
    return await automation_test.send(body.token,csrf,body.confirm)
class Rule(BaseModel):
    id:str|None=None;name:str=Field(min_length=1,max_length=100);source:str;target:str;include:str=Field(default="",max_length=200);exclude:str=Field(default="",max_length=200);prefix:str=Field(default="",max_length=300);enabled:bool=False
@app.get("/api/rules")
async def rules(page:int|None=None,page_size:int|None=None,state:str="",q:str="",csrf=Depends(auth)):
    if page is None and page_size is None:return await _nav_read(db.rows,"SELECT * FROM rules ORDER BY name,id")
    return await _nav_read(automation_store.page,"forward",page or 1,page_size or 20,state,q,engine.user_status=="已连接")
@app.post("/api/rules")
async def rule_save(body:Rule,csrf=Depends(auth)):
    source_ref(body.source);source_ref(body.target)
    if not body.name.strip():raise UserError("请填写规则名称")
    if body.id and not db.rows("SELECT id FROM rules WHERE id=?",(body.id,)):raise UserError("规则不存在，请重新打开列表")
    if body.source.strip().lstrip("@").lower()==body.target.strip().lstrip("@").lower():raise UserError("来源与目标不能相同")
    for p in [body.include,body.exclude]:
        try:re.compile(p)
        except re.error:raise UserError("正则表达式格式错误")
    source=await engine.resolve(body.source)
    dest=await engine.resolve(body.target)
    if source["chat"]==dest["chat"]:raise UserError("来源与目标不能相同")
    rid=body.id or secrets.token_hex(8)
    db.write("INSERT INTO rules(id,name,source,target,include,exclude,prefix,enabled,source_title,target_title) VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,source=excluded.source,target=excluded.target,include=excluded.include,exclude=excluded.exclude,prefix=excluded.prefix,enabled=excluded.enabled,source_title=excluded.source_title,target_title=excluded.target_title",(rid,body.name.strip(),source["chat"],dest["chat"],body.include,body.exclude,body.prefix,int(body.enabled),source["title"],dest["title"]))
    db.log("forward",f"转发规则{'已更新' if body.id else '已创建'}：{body.name.strip()} ({rid[:12]}) · {source['title']} → {dest['title']} · {'启用' if body.enabled else '暂停'}")
    return {"id":rid}
class RuleTest(BaseModel):include:str=Field(default="",max_length=200);exclude:str=Field(default="",max_length=200);text:str=Field(max_length=20000)
@app.post("/api/rules/test")
async def rule_test(body:RuleTest,csrf=Depends(auth)):
    try:return {"matches":regex_match(body.include,body.text) and not (body.exclude and regex_match(body.exclude,body.text))}
    except re.error:raise UserError("正则表达式格式错误")
@app.post("/api/rules/{rid}/toggle")
async def rule_toggle(rid:str,body:Toggle,csrf=Depends(auth)):
    r=db.rows("SELECT * FROM rules WHERE id=?",(rid,))
    if not r:raise UserError("规则不存在")
    if body.enabled:
        a=await engine.resolve(r[0]["source"]);b=await engine.resolve(r[0]["target"])
        if a["chat"]==b["chat"]:raise UserError("来源与目标相同")
        db.write("UPDATE rules SET source=?,target=?,source_title=?,target_title=? WHERE id=?",(a["chat"],b["chat"],a["title"],b["title"],rid))
    db.write("UPDATE rules SET enabled=? WHERE id=?",(int(body.enabled),rid))
    db.log("forward",f"转发规则{'已启用' if body.enabled else '已暂停'}：{r[0]['name']} ({rid[:12]})")
    return {"ok":True}
class AutomationBatch(BaseModel):
    action:str
    ids:list[str]=Field(min_length=1,max_length=500)
@app.post("/api/rules/batch")
async def rule_batch(body:AutomationBatch,csrf=Depends(auth)):
    try:return await automation_store.batch("forward",body.action,body.ids,engine)
    except ValueError as e:raise UserError(str(e))
@app.post("/api/rules/{rid}/validate")
async def rule_validate(rid:str,csrf=Depends(auth)):
    rows=db.rows("SELECT * FROM rules WHERE id=?",(rid,))
    if not rows:raise UserError("规则不存在")
    r=rows[0]
    try:
        for pattern in (r["include"],r["exclude"]):re.compile(pattern)
    except re.error:raise UserError("匹配正则格式错误")
    a=await engine.resolve(r["source"]);b=await engine.resolve(r["target"])
    if a["chat"]==b["chat"]:raise UserError("来源与目标相同")
    db.log("forward",f"转发配置检查通过：{r['name']} ({rid[:12]})；未发送消息，未改变启停状态")
    return {"ok":True,"message":"配置检查通过，未发送消息"}
@app.post("/api/rules/{rid}/delete")
async def rule_delete(rid:str,csrf=Depends(auth)):
    try:automation_store.delete("forward",rid)
    except ValueError as e:raise UserError(str(e))
    return {"ok":True}
class Schedule(BaseModel):
    id:str|None=None;name:str=Field(min_length=1,max_length=100);target:str;message:str=Field(min_length=1,max_length=4096);cron:str;enabled:bool=False
@app.get("/api/schedules")
async def schedules(page:int|None=None,page_size:int|None=None,state:str="",q:str="",csrf=Depends(auth)):
    if page is None and page_size is None:
        connected=engine.user_status=="已连接"
        return await _nav_read(lambda:automation_store.decorate("schedule",db.rows("SELECT * FROM schedules ORDER BY name,id"),db.settings(),connected))
    return await _nav_read(automation_store.page,"schedule",page or 1,page_size or 20,state,q,engine.user_status=="已连接")
class CronPreview(BaseModel):cron:str=Field(min_length=1,max_length=128)
@app.post("/api/schedules/preview")
async def schedule_preview(body:CronPreview,csrf=Depends(auth)):
    tz=db.settings()["timezone"]
    try:return {"times":automation_store.next_runs(body.cron,tz),"timezone":tz}
    except ValueError as e:raise UserError(str(e))
@app.post("/api/schedules")
async def schedule_save(body:Schedule,csrf=Depends(auth)):
    source_ref(body.target)
    if not body.name.strip() or not body.message.strip():raise UserError("请填写任务名称和发送内容")
    if body.id and not db.rows("SELECT id FROM schedules WHERE id=?",(body.id,)):raise UserError("任务不存在，请重新打开列表")
    try:
        cron=automation_store.validate_cron(body.cron)
        automation_store.next_runs(cron,db.settings()["timezone"],1)
    except ValueError as e:raise UserError(str(e))
    dest=await engine.resolve(body.target);sid=body.id or secrets.token_hex(8)
    db.write("INSERT INTO schedules(id,name,target,message,cron,enabled,target_title) VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,target=excluded.target,message=excluded.message,cron=excluded.cron,enabled=excluded.enabled,target_title=excluded.target_title",(sid,body.name.strip(),dest["chat"],body.message,cron,int(body.enabled),dest["title"]))
    db.log("schedule",f"定时任务{'已更新' if body.id else '已创建'}：{body.name.strip()} ({sid[:12]}) · 目标 {dest['title']} · Cron {cron} · {'启用' if body.enabled else '暂停'}")
    return {"id":sid}
@app.post("/api/schedules/{sid}/toggle")
async def schedule_toggle(sid:str,body:Toggle,csrf=Depends(auth)):
    r=db.rows("SELECT * FROM schedules WHERE id=?",(sid,))
    if not r:raise UserError("任务不存在")
    if body.enabled:
        try:automation_store.next_runs(r[0]["cron"],db.settings()["timezone"],1)
        except ValueError as e:raise UserError(str(e))
        dest=await engine.resolve(r[0]["target"])
        db.write("UPDATE schedules SET target=?,target_title=? WHERE id=?",(dest["chat"],dest["title"],sid))
    db.write("UPDATE schedules SET enabled=? WHERE id=?",(int(body.enabled),sid))
    db.log("schedule",f"定时任务{'已启用' if body.enabled else '已暂停'}：{r[0]['name']} ({sid[:12]})")
    return {"ok":True}
@app.post("/api/schedules/batch")
async def schedule_batch(body:AutomationBatch,csrf=Depends(auth)):
    try:return await automation_store.batch("schedule",body.action,body.ids,engine)
    except ValueError as e:raise UserError(str(e))
@app.post("/api/schedules/{sid}/validate")
async def schedule_validate(sid:str,csrf=Depends(auth)):
    rows=db.rows("SELECT * FROM schedules WHERE id=?",(sid,))
    if not rows:raise UserError("任务不存在")
    r=rows[0]
    if not r["message"].strip():raise UserError("发送内容不能为空")
    try:automation_store.next_runs(r["cron"],db.settings()["timezone"],1)
    except ValueError as e:raise UserError(str(e))
    await engine.resolve(r["target"])
    db.log("schedule",f"定时配置检查通过：{r['name']} ({sid[:12]})；未发送消息，未改变启停状态")
    return {"ok":True,"message":"配置检查通过，未发送消息"}
@app.post("/api/schedules/{sid}/delete")
async def schedule_delete(sid:str,csrf=Depends(auth)):
    try:automation_store.delete("schedule",sid)
    except ValueError as e:raise UserError(str(e))
    return {"ok":True}
@app.get("/api/events")
async def events(csrf=Depends(auth)):
    return {"events":db.rows("SELECT * FROM events ORDER BY id DESC LIMIT 200"),"dispatch":db.rows("SELECT * FROM dispatch ORDER BY created DESC LIMIT 100")}
@app.get("/api/logs")
async def logs_page(request:Request=None,tab:str="system",start:str="",end:str="",status:str="",task:str="",page:int=1,page_size:int=50,module:str="",kind:str|None=None,live:bool=False,event_after:int|None=None,dispatch_after:int|None=None,csrf=Depends(auth)):
    try:
        data=await _nav_read(log_maintenance.unified_page,kind,start,end,status,task,page,page_size,live,event_after,dispatch_after,heavy=True,request=request) if kind is not None else await _nav_read(log_maintenance.event_page,tab,start,end,status,task,page,page_size,module,heavy=True,request=request)
        return data
    except ValueError as e:raise UserError(str(e))
@app.get("/api/logs/cursor")
async def logs_cursor(csrf=Depends(auth)):
    return await _nav_read(log_maintenance.live_cursor)
class LogPrune(BaseModel):
    tab:str="all"
    days:int=Field(default=30,ge=0,le=3650)
@app.post("/api/logs/prune")
async def log_prune(body:LogPrune,csrf=Depends(auth)):
    # Older open browser tabs must not erase history after the console redesign.
    raise UserError("清理日志已改为仅清空实时显示，请刷新页面")
@app.get("/api/maintenance")
async def maintenance_info(csrf=Depends(auth)):
    return await asyncio.to_thread(log_maintenance.maintenance_summary)
class MaintenanceAction(BaseModel):
    action:str
    days:int|None=Field(default=None,ge=1,le=3650)
@app.post("/api/maintenance")
async def run_maintenance(body:MaintenanceAction,csrf=Depends(auth)):
    try:
        if body.action=="prune":
            days=body.days
            if not days:raise UserError("请明确指定要保留的日志天数")
            return await asyncio.to_thread(log_maintenance.prune_logs,"all",days)
        if body.action=="temp":
            return await asyncio.to_thread(log_maintenance.cleanup_orphans,busy=engine.busy)
        raise UserError("未知存储维护操作")
    except ValueError as e:raise UserError(str(e))
@app.get("/api/config/export")
async def config_export(csrf=Depends(auth)):
    config=public_config()
    for k in list(config):
        if k.endswith("_configured") or k.endswith("_enabled") or k in ("api_id","allowed_ids","admin_username","password_is_default","admin_avatar"):config.pop(k)
    dump={"version":1,"settings":config,"sources":db.rows("SELECT chat,title,keyword,retention_days,0 as enabled FROM sources"),"rules":db.rows("SELECT id,name,source,target,include,exclude,prefix,0 AS enabled FROM rules"),"schedules":db.rows("SELECT id,name,target,message,cron,0 AS enabled FROM schedules")}
    return Response(json.dumps(dump,ensure_ascii=False,indent=2),media_type="application/json",headers={"Content-Disposition":'attachment; filename="tg-hub-config.json"'})
class ConfigImport(BaseModel):
    content:str=Field(max_length=120000)
@app.post("/api/config/import/preview")
async def import_preview(body:ConfigImport,csrf=Depends(auth)):
    from .migration import preview
    return preview(body.content)
@app.post("/api/config/import/apply")
async def import_apply(body:ConfigImport,csrf=Depends(auth)):
    from .migration import apply
    return apply(body.content)

class LocalClear(BaseModel):
    password:str=Field(min_length=1,max_length=4096)
    confirm:bool=False

@app.get("/api/settings/clear-summary")
async def clear_summary(csrf=Depends(auth)):
    return {"messages":db.rows("SELECT COUNT(*) n FROM archive_records")[0]["n"],
            "history_tasks":db.rows("SELECT COUNT(*) n FROM archive_tasks")[0]["n"],
            "logs":log_maintenance.unified_page(page_size=1)["total"]}

@app.post("/api/settings/clear-messages")
async def clear_local_messages(body:LocalClear,request:Request,csrf=Depends(auth)):
    if not body.confirm:raise UserError("请确认清空当前工作空间聊天归档")
    async with backup_lock:
        creds=await verify_backup_admin(body,request,maintenance=True)
        async with engine.archive_health_lock:
            recheck_backup_admin(creds,request)
            if history_active:raise UserError("历史同步正在运行，请等待完成后再清空")
            try:result=archive_store.clear_all_messages()
            except ValueError as e:raise UserError(str(e))
            # Clear transient backoff state from the previous source generation.
            engine.archive_retry.clear();engine.archive_failures.clear();engine.archive_manual_at.clear()
        db.log("archive",f"清空本地历史消息 · 实时归档 {result['live']} 条 · 历史同步 {result['history']} 条 · 历史任务 {result['tasks']} 个")
        return result

@app.post("/api/settings/clear-logs")
async def clear_local_logs(body:LocalClear,request:Request,csrf=Depends(auth)):
    if not body.confirm:raise UserError("请确认清空当前工作空间的历史日志")
    async with backup_lock:
        creds=await verify_backup_admin(body,request,maintenance=True)
        recheck_backup_admin(creds,request)
        result=await asyncio.to_thread(log_maintenance.prune_logs,"all",0)
        db.log("maintenance",f"清空本机运行日志：{result['total']} 条，保留任务防重记录")
        return result

class CredentialConfigExport(BaseModel):
    confirm:bool=False
    password:str=Field(min_length=1,max_length=4096)
class CredentialConfigRestore(BaseModel):
    confirm:bool=False
    content:str=Field(min_length=1,max_length=190000)
def verify_credential_config(body,request):
    # Require an authenticated administrator and explicit confirmation.
    # Never move credentials over cleartext LAN HTTP.
    if not body.confirm:raise HTTPException(400,"请确认登录凭证的敏感操作")
    if not secure_login_cookie(request) and request.url.hostname not in ("127.0.0.1","localhost","::1"):
        raise HTTPException(400,"请通过 HTTPS 页面操作含登录凭证的配置")
    creds=shared_db.admin_credentials()
    if creds["password_is_default"]:raise HTTPException(400,"请先在个人信息中修改默认管理员密码")
    if not shared_db.session(request.cookies.get("tghub_session","")):
        raise HTTPException(401,"请重新登录")
    return creds
@app.post("/api/config/credentials/export")
async def credential_config_export(body:CredentialConfigExport,request:Request,csrf=Depends(auth)):
    from . import credential_backup as backup
    async with backup_lock:
        verify_credential_config(body,request)
        creds=await verify_backup_admin(body,request)
        async with engine.lock:
            recheck_backup_admin(creds,request)
            result=backup.plain_export(backup.snapshot())
        db.log("config","导出含 Telegram 登录凭证的明文配置")
        return result
@app.post("/api/config/credentials/restore")
async def credential_config_restore(body:CredentialConfigRestore,request:Request,csrf=Depends(auth)):
    from . import credential_backup as backup
    async with backup_lock:
        creds=verify_credential_config(body,request)
        if not backup.empty_workspace():raise UserError("请新增一个未配置的 Telegram 工作空间，再导入含凭证的配置")
        payload=backup.plain_import(body.content)
        async with engine.lock:
            recheck_backup_admin(creds,request)
            try:result=backup.restore(payload)
            except (OSError,sqlite3.Error):
                raise UserError("导入未完成，请检查存储权限后重试") from None
        db.log("config","导入含登录凭证的配置，所有连接与任务保持关闭")
        return result

class CredentialBackupExport(BaseModel):
    password:str=Field(min_length=1,max_length=4096)
    backup_password:str=Field(min_length=1,max_length=4096)
class CredentialBackupRestore(CredentialBackupExport):
    content:str=Field(min_length=1,max_length=190000)
backup_attempts={}
backup_lock=asyncio.Lock()
async def verify_backup_admin(body,request,*,maintenance=False):
    # Passwords may only travel over HTTPS (or loopback during local setup).
    if not secure_login_cookie(request) and request.url.hostname not in ("127.0.0.1","localhost","::1"):
        raise HTTPException(400,"请输入管理员密码前请通过 HTTPS 页面操作" if maintenance else "凭据配置请通过 HTTPS 页面操作")
    addr=request.client.host;now=time.monotonic()
    for k in list(backup_attempts):
        backup_attempts[k]=[t for t in backup_attempts[k] if now-t<300]
        if not backup_attempts[k]:backup_attempts.pop(k,None)
    recent=backup_attempts.get(addr,[])
    if len(recent)>=5:raise HTTPException(429,"操作过于频繁，请五分钟后重试")
    backup_attempts[addr]=recent+[now]
    creds=shared_db.admin_credentials()
    if not maintenance and creds["password_is_default"]:raise HTTPException(400,"请先在个人信息中修改默认管理员密码")
    if not await asyncio.to_thread(shared_db.verify_password,body.password,creds["password_hash"]):
        raise HTTPException(403,"管理员密码错误")
    if creds!=shared_db.admin_credentials() or not shared_db.session(request.cookies.get("tghub_session","")):
        raise HTTPException(401,"登录已失效，请重新登录")
    return creds
def recheck_backup_admin(creds,request):
    if creds!=shared_db.admin_credentials() or not shared_db.session(request.cookies.get("tghub_session","")):
        raise HTTPException(401,"登录已失效，请重新登录")
@app.post("/api/config/backup/export")
async def credential_backup_export(body:CredentialBackupExport,request:Request,csrf=Depends(auth)):
    from . import credential_backup as backup
    async with backup_lock:
        creds=await verify_backup_admin(body,request)
        # Snapshot under the same account lock as login/connection changes.
        async with engine.lock:
            payload=backup.snapshot()
        backup.validate(payload)
        content=await asyncio.to_thread(backup.seal,payload,body.backup_password)
        recheck_backup_admin(creds,request)
        db.log("config","导出加密配置与登录凭据备份")
        return {"content":content,"personal_session":bool(payload["personal"]),"bot_configured":bool(payload["credentials"]["bot_token"])}
@app.post("/api/config/backup/restore")
async def credential_backup_restore(body:CredentialBackupRestore,request:Request,csrf=Depends(auth)):
    from . import credential_backup as backup
    async with backup_lock:
        creds=await verify_backup_admin(body,request)
        if not backup.empty_workspace():raise UserError("请新增一个未配置的 Telegram 工作空间，再恢复备份")
        payload=await asyncio.to_thread(backup.unseal,body.content,body.backup_password)
        async with engine.lock:
            recheck_backup_admin(creds,request)
            try:result=backup.restore(payload)
            except (OSError,sqlite3.Error):
                raise UserError("恢复未完成，请检查存储权限后重试") from None
        db.log("config","恢复加密备份，所有连接与任务保持关闭")
        return result


# MCP administration only, ordinary cookie and CSRF authorization.
from app import mcp_store
from pydantic import ConfigDict
class MCPEnabled(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    enabled:bool|None=None
    requests_per_minute:int|None=Field(default=None,ge=0,le=mcp_store.MAX_REQUESTS_PER_MINUTE)
class MCPKeyInput(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    name:str=Field(min_length=1,max_length=60)
    role:Literal["read","manage","send"]="read"
    capabilities:list[str]|None=Field(default=None,max_length=10)
    password:str|None=Field(default=None,max_length=4096)
class MCPKeyEdit(MCPKeyInput):
    enabled:bool=True
class MCPPassword(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    password:str|None=Field(default=None,max_length=4096)

def mcp_admin(fn,*args,**kwargs):
    try:return fn(*args,**kwargs)
    except mcp_store.AdminPasswordRequired as e:raise HTTPException(403,str(e)) from None
    except mcp_store.AccessError as e:raise HTTPException(400,str(e)) from None

@app.get("/api/mcp/settings")
async def mcp_settings(csrf=Depends(auth)):
    return mcp_admin(mcp_store.service_settings,db.WORKSPACE_ID)

@app.post("/api/mcp/settings")
async def mcp_set_enabled(body:MCPEnabled,csrf=Depends(auth)):
    if not body.model_fields_set or any(getattr(body,k) is None for k in body.model_fields_set):
        raise HTTPException(422,"MCP 请求内容无效")
    return mcp_admin(mcp_store.set_service,db.WORKSPACE_ID,body.enabled,body.requests_per_minute)

@app.post("/api/mcp/keys")
async def mcp_create(body:MCPKeyInput,request:Request,csrf=Depends(auth)):
    if body.password:await verify_mcp_admin(request,body.password)
    return mcp_admin(mcp_store.create_key,db.WORKSPACE_ID,body.name,body.role,body.capabilities,authorized_highest=bool(body.password))

@app.post("/api/mcp/keys/{kid}")
async def mcp_update(kid:str,body:MCPKeyEdit,request:Request,csrf=Depends(auth)):
    if body.password:await verify_mcp_admin(request,body.password)
    return mcp_admin(mcp_store.update_key,db.WORKSPACE_ID,kid,body.name,body.role,body.enabled,body.capabilities,authorized_highest=bool(body.password))

@app.post("/api/mcp/keys/{kid}/rotate")
async def mcp_rotate(kid:str,request:Request,body:MCPPassword=MCPPassword(),csrf=Depends(auth)):
    if body.password:await verify_mcp_admin(request,body.password)
    return mcp_admin(mcp_store.rotate_key,db.WORKSPACE_ID,kid,authorized_highest=bool(body.password))

@app.post("/api/mcp/keys/{kid}/delete")
async def mcp_delete(kid:str,csrf=Depends(auth)):
    return mcp_admin(mcp_store.delete_key,db.WORKSPACE_ID,kid)

_mcp_password_attempts={}
async def verify_mcp_admin(request,password):
    addr=request.client.host;now=time.monotonic()
    recent=[t for t in _mcp_password_attempts.get(addr,[]) if now-t<300]
    if len(recent)>=5:raise HTTPException(429,"密码错误次数过多，请五分钟后重试")
    cred=shared_db.admin_credentials()
    if not await asyncio.to_thread(shared_db.verify_password,password,cred["password_hash"]) or cred!=shared_db.admin_credentials():
        _mcp_password_attempts[addr]=recent+[now];raise HTTPException(403,"管理员密码错误或已改变")
    if not shared_db.session(request.cookies.get("tghub_session","")):raise HTTPException(401,"请重新登录")
    _mcp_password_attempts.pop(addr,None)

# Built-in optional AI; separate provider and permissions for each workspace.
from app import ai_store,ai_service
class AISettingsInput(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    profile_id:str|None=Field(default=None,pattern=r"^(?:new|[0-9a-f]{16})$")
    max_output_tokens:int|None=Field(default=None,ge=0,le=16384)
    question_timeout_seconds:int|None=Field(default=None,ge=30,le=900)
    base_url:str=Field(default="",max_length=512)
    model:str=Field(default="",max_length=200)
    api_key:str|None=Field(default=None,max_length=2048)
    web_enabled:bool=False
    bot_enabled:bool=False
    role:Literal["read","manage","send"]="read"
    capabilities:list[str]|None=Field(default=None,max_length=10)
    password:str|None=Field(default=None,max_length=4096)
class AIProviderDraft(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    profile_id:str|None=Field(default=None,pattern=r"^(?:new|[0-9a-f]{16})$")
    base_url:str=Field(default="",max_length=512)
    model:str=Field(default="",max_length=200)
    api_key:str|None=Field(default=None,max_length=2048)
class AIQuestion(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    profile_id:str|None=Field(default=None,pattern=r"^[0-9a-f]{16}$")
    question:str=Field(min_length=1,max_length=3000)
    direct_send:bool=False  # Legacy client flag is ignored for Web authorization.
    request_id:str|None=Field(default=None,min_length=16,max_length=64,pattern=r"^[A-Za-z0-9_-]+$")

@app.get("/api/ai/settings")
async def ai_settings(csrf=Depends(auth)):
    return mcp_admin(ai_store.settings,db.WORKSPACE_ID)

@app.post("/api/ai/settings")
async def ai_settings_save(body:AISettingsInput,request:Request,csrf=Depends(auth)):
    if body.password:await verify_mcp_admin(request,body.password)
    return mcp_admin(ai_store.save,db.WORKSPACE_ID,body.model_dump(exclude={"password"},exclude_none=True),authorized_highest=bool(body.password))

class AIProfileSave(AIProviderDraft):
    profile_id:str=Field(pattern=r"^(?:new|[0-9a-f]{16})$")
    max_output_tokens:int=Field(default=0,ge=0,le=16384)
    question_timeout_seconds:int=Field(default=300,ge=30,le=900)

class AIPolicyInput(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    web_enabled:bool=False
    bot_enabled:bool=False
    role:Literal["read","manage","send"]="read"
    capabilities:list[str]|None=Field(default=None,max_length=10)
    password:str|None=Field(default=None,max_length=4096)

@app.post("/api/ai/profile/save")
async def ai_profile_save(body:AIProfileSave,csrf=Depends(auth)):
    if db.WORKSPACE_ID in ai_service.WEB_ACTIVE or any(k[0]==db.WORKSPACE_ID for k in ai_service.BUSY):raise HTTPException(400,"当前问答正在进行，请完成后再保存模型")
    return mcp_admin(ai_store.save_profile,db.WORKSPACE_ID,body.model_dump())

@app.post("/api/ai/policy")
async def ai_policy_save(body:AIPolicyInput,request:Request,csrf=Depends(auth)):
    if body.password:await verify_mcp_admin(request,body.password)
    return mcp_admin(ai_store.save_policy,db.WORKSPACE_ID,body.model_dump(exclude={"password"},exclude_none=True),authorized_highest=bool(body.password))

class AIProfileInput(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    profile_id:str=Field(pattern=r"^[0-9a-f]{16}$")

@app.post("/api/ai/profile/activate")
async def ai_profile_activate(body:AIProfileInput,csrf=Depends(auth)):
    try:return ai_service.activate_model(db.WORKSPACE_ID,body.profile_id)
    except (ai_service.AIError,mcp_store.AccessError) as e:raise HTTPException(400,str(e)) from None

@app.post("/api/ai/profile/delete")
async def ai_profile_delete(body:AIProfileInput,csrf=Depends(auth)):
    return mcp_admin(ai_store.delete_profile,db.WORKSPACE_ID,body.profile_id)

@app.post("/api/ai/models")
async def ai_models(body:AIProviderDraft,csrf=Depends(auth)):
    try:return await ai_service.list_models(db.WORKSPACE_ID,body.model_dump())
    except (ai_service.AIError,mcp_store.AccessError,asyncio.TimeoutError) as e:
        raise HTTPException(400,str(e) or "查询模型超时，可手动填写") from None

@app.post("/api/ai/test")
async def ai_test(body:AIProviderDraft|None=None,csrf=Depends(auth)):
    try:
        draft=body.model_dump() if body and body.base_url else None
        return await ai_service.test_connection(db.WORKSPACE_ID,draft)
    except (ai_service.AIError,mcp_store.AccessError,asyncio.TimeoutError) as e:
        raise HTTPException(400,str(e) or "模型测试超时") from None

@app.get("/api/ai/chat")
async def ai_chat_history(request:Request,before:int|None=Query(default=None,ge=1),limit:int=Query(default=30,ge=1,le=100),csrf=Depends(auth)):
    try:return await _nav_read(ai_service.history,db.WORKSPACE_ID,"web_ai",ai_store.web_subject(request.cookies.get("tghub_session","")),db,before,limit)
    except ai_service.AIError as e:raise HTTPException(400,str(e)) from None

@app.get("/api/ai/history-state")
async def ai_history_state(request:Request,csrf=Depends(auth)):
    try:return await _nav_read(ai_service.history_state,db.WORKSPACE_ID,ai_store.web_subject(request.cookies.get("tghub_session","")),db)
    except ai_service.AIError as e:raise HTTPException(400,str(e)) from None

@app.get("/api/ai/progress")
async def ai_progress(request:Request,request_id:str|None=None,csrf=Depends(auth)):
    if request_id is not None and not re.fullmatch(r"(?:[A-Za-z0-9_-]{16,64}|telegram:[0-9a-f]{48})",request_id):raise HTTPException(422,"请求标识无效")
    return ai_service.progress(db.WORKSPACE_ID,"web_ai",ai_store.web_subject(request.cookies.get("tghub_session","")),request_id)

@app.post("/api/ai/chat")
async def ai_chat(body:AIQuestion,request:Request,csrf=Depends(auth)):
    import sys
    try:
        if body.profile_id is not None and ai_store.model_menu(db.WORKSPACE_ID)["active_profile"]!=body.profile_id:
            raise ai_service.AIError("当前模型已在其他入口切换，请重新确认模型后发送")
        response=await ai_service.ask(sys.modules[__name__],"web_ai",ai_store.web_subject(request.cookies.get("tghub_session","")),body.question,request_id=body.request_id)
        return {**response,"request_id":body.request_id}
    except (ai_service.AIError,mcp_store.AccessError) as e:raise HTTPException(400,str(e)) from None

@app.post("/api/ai/clear")
async def ai_chat_clear(request:Request,csrf=Depends(auth)):
    try:return ai_service.reset(db.WORKSPACE_ID,"web_ai",ai_store.web_subject(request.cookies.get("tghub_session","")),db)
    except ai_service.AIError as e:raise HTTPException(400,str(e)) from None

app.mount("/static",StaticFiles(directory=Path(__file__).resolve().parent.parent/"static"),name="static")
@app.get("/")
async def index():
    template=(Path(__file__).resolve().parent.parent/"static"/"index.html").read_text(encoding="utf-8")
    revision=os.getenv("TG_HUB_SOURCE_REVISION","")
    source="https://github.com/yzpLan/tg-hub"+("/tree/"+revision if re.fullmatch(r"[0-9a-f]{40}",revision) else "")
    # Modified deployments can explicitly set the corresponding source URL.
    override=os.getenv("TG_HUB_SOURCE_URL","").strip()
    if override:
        try:
            u=urlsplit(override)
            if u.scheme=="https" and u.hostname and not u.username and not u.password:source=override
        except ValueError:pass
    return HTMLResponse(template.replace("__TG_HUB_VERSION__",VERSION).replace("__TG_HUB_SOURCE_URL__",html.escape(source,quote=True)))
