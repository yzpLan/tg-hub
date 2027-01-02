import asyncio, base64, hashlib, io, json, os, re, secrets, shutil, time, threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit,parse_qsl
from zoneinfo import ZoneInfo
import qrcode
import regex as safe_regex
from croniter import croniter
from telethon import TelegramClient, events, Button, types, utils, errors, functions
from .telethon_session import DurableSQLiteSession
from . import db, archive_store, link_download, link_tasks, download_queue, automation_store, log_maintenance
from .version import VERSION
from app import workspaces as registry
from .secure_download import SecurePart,PartError

KINDS={"files","photos","videos","audios"}
LEGACY_KINDS=KINDS|{"texts"}
LABELS={"files":"文件","photos":"图片","videos":"视频","audios":"音频"}
ICONS={"files":"📦","photos":"🖼","videos":"🎬","audios":"🎵"}
MASK={k:1<<i for i,k in enumerate(["files","photos","videos","audios"])}
class UserError(Exception):pass
class Paused(Exception):pass

def peer_ref(v):
    v=str(v).strip()
    if re.fullmatch(r"-?[1-9]\d{0,18}",v):return int(v)
    if re.fullmatch(r"@?[A-Za-z][A-Za-z0-9_]{3,31}",v):return v.lstrip("@")
    raise UserError("会话 ID 或用户名格式不正确")

def source_ref(value):
    v=str(value).strip()
    if not v.startswith(("http://","https://")):return peer_ref(v)
    u=urlsplit(v)
    if u.scheme!="https" or u.netloc.lower() not in ("t.me","telegram.me") or u.fragment:raise UserError("请填写 Telegram 消息链接、ID 或用户名")
    parts=u.path.strip("/").split("/")
    if len(parts) in (3,4) and parts[0]=="c" and parts[1].isdigit() and all(x.isdigit() for x in parts[2:]):
        return peer_ref("-100"+parts[1])
    if len(parts) in (2,3) and all(x.isdigit() for x in parts[1:]):
        return peer_ref(parts[0])
    if len(parts)==1 and not parts[0].startswith("+") and parts[0]!="joinchat":return peer_ref(parts[0])
    raise UserError("请粘贴已加入会话里的消息链接，不支持自动加入邀请链接")

def parse_message_link(url):
    u=urlsplit(url)
    if u.scheme!="https" or u.netloc.lower() not in ("t.me","telegram.me") or u.fragment:raise UserError("请填写准确的 Telegram 消息链接")
    p=u.path.strip("/").split("/")
    if len(p)==2:peer=peer_ref(p[0]);s=p[1]
    elif len(p) in (3,4) and p[0]=="c" and all(x.isdigit() for x in p[1:]):peer=int("-100"+p[1]);s=p[-1]
    elif len(p)==3 and p[0]!="c" and p[1].isdigit():peer=peer_ref(p[0]);s=p[-1]
    else:raise UserError("不支持的消息链接格式")
    def message_id(v):
        if not re.fullmatch(r"[0-9]{1,10}",v) or not 0<int(v)<=2147483647:raise UserError("消息编号无效")
        return int(v)
    query={}
    for k,v in parse_qsl(u.query,keep_blank_values=True):
        if k in query or k not in ("single","comment","thread","t"):raise UserError("不支持的 Telegram 消息链接参数")
        query[k]=v
    if "single" in query and query["single"] not in ("","1"):raise UserError("无效的 single 参数")
    if "thread" in query:message_id(query["thread"])
    comment=message_id(query["comment"]) if "comment" in query else None
    if comment and (len(p)==4 or (len(p)==3 and p[0]!="c") or "thread" in query):raise UserError("评论链接格式无效")
    return peer,message_id(s),comment

def parse_link(url):
    peer,mid,comment=parse_message_link(url)
    if comment:raise UserError("评论链接需要定位到讨论组")
    return peer,mid

def safe_name(name):
    n=re.sub(r'[\x00-\x1f<>:"/\\|?*]',"_",str(name or "")).strip(". ")
    if not n:n="attachment"
    if len(n.encode())>180:
        s=Path(n).suffix[:20];n=n[:80]+s
    if n.split(".")[0].upper() in {"CON","PRN","AUX","NUL",*[f"COM{i}" for i in range(1,10)],*[f"LPT{i}" for i in range(1,10)]}:n="_"+n
    return n

def restricted(message,entity=None):
    return any(getattr(message,k,False) for k in ("noforwards","ttl_period")) or bool(getattr(getattr(message,"media",None),"ttl_seconds",None)) or bool(getattr(entity,"noforwards",False))
def kinds(msg):
    out=[]
    if getattr(msg,"raw_text",""):out.append("texts")
    if getattr(msg,"photo",None):out.append("photos")
    elif getattr(msg,"video",None) or getattr(msg,"video_note",None) or getattr(msg,"gif",None):out.append("videos")
    elif getattr(msg,"audio",None) or getattr(msg,"voice",None):out.append("audios")
    elif getattr(msg,"document",None):out.append("files")
    return out

def download_kinds(msg):
    if isinstance(getattr(msg,"media",None),types.MessageMediaWebPage) or getattr(msg,"sticker",None):return []
    return [k for k in kinds(msg) if k in KINDS]

def size_label(n):
    if not n:return "大小未知"
    for unit in ("B","KB","MB","GB","TB"):
        if n<1024 or unit=="TB":return f"{n:.1f} {unit}" if unit!="B" else f"{int(n)} B"
        n/=1024

def meta(msg,kind):
    f=getattr(msg,"file",None)
    if kind=="texts":return f"message-{msg.id}.txt",len((msg.raw_text or "").encode())
    ext=getattr(f,"ext",None) or {"photos":".jpg","videos":".mp4","audios":".ogg","files":".bin"}[kind]
    return safe_name(getattr(f,"name",None) or f"{kind}-{msg.id}{ext}"),int(getattr(f,"size",0) or 0)

def digest(p):
    h=hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda:f.read(1024*1024),b""):h.update(b)
    return h.hexdigest()

def publish(part,folder,name,sha):
    for i in range(10000):
        p=folder/(name if i==0 else f"{Path(name).stem} ({i}){Path(name).suffix}")
        if p.is_symlink():continue
        if p.exists():
            if p.is_file() and p.stat().st_size==part.stat().st_size and digest(p)==sha:
                part.unlink();return p
            continue
        try:os.link(part,p)
        except FileExistsError:continue
        part.unlink();return p
    raise UserError("重名文件过多")

def regex_match(pattern,text):
    if not pattern:return True
    try:return bool(safe_regex.search(pattern,text[:20000],safe_regex.I,timeout=0.1))
    except TimeoutError:raise UserError("正则表达式执行超时，请简化规则")

# Controlled diagnostics: never log raw exception repr, Telegram bodies, signed
# URLs, cookies, credentials, or command text. Names/IDs are useful metadata
# but may contain secrets or control characters; sanitize before publishing.
ARCHIVE_PROJECTION_SECONDS = 300
ARCHIVE_HEALTHY_CHECK_SECONDS = 300
ARCHIVE_HEALTH_POLL_SECONDS = 15
ARCHIVE_PROTECTED = "会话已开启内容保护，无法采集；解除限制后再重试"
ARCHIVE_NOT_MEMBER = "当前账号未加入此会话或已被移除，请检查会话权限"
ARCHIVE_INACCESSIBLE = "当前账号无法访问会话，请检查会话权限或来源 ID"
class ArchiveSourceAccessError(UserError):pass

def archive_access_reason(ent):
    if getattr(ent,"noforwards",False):return ARCHIVE_PROTECTED
    if getattr(ent,"left",False) or getattr(ent,"kicked",False):return ARCHIVE_NOT_MEMBER
    return ""

def archive_source_blocked(row):
    reason=str(row.get("last_error") or "")
    # Old releases only persisted UserError; do not trust stale cached
    # metadata until the next successful Telegram source access check.
    return reason.startswith((ARCHIVE_PROTECTED,ARCHIVE_NOT_MEMBER,ARCHIVE_INACCESSIBLE,"补齐异常：UserError"))

def diagnostic_label(value,limit=110):
    text=str(value or "")
    text=re.sub(r"(?i)(?:[a-z][a-z0-9+.-]*://|magnet:\?)[^\s<>'\"]+", "[链接已隐藏]", text)
    text=re.sub(r"(?i)\b(?:bearer|basic)\s+[a-z0-9+/_.=-]+","[凭据已隐藏]",text)
    text=re.sub(r"(?i)(?:cookie|set-cookie|authorization|password|passwd|credential|access[_-]?key|api[_-]?hash|api[_-]?key|(?:bot[_-]?)?token|session(?:[_-]?id)?|secret|signature|x-amz-[\w-]+)\s*[:=]\s*[^\s,，;；]+","[凭据已隐藏]",text)
    text=re.sub(r"\b\d{5,}:[A-Za-z0-9_-]{15,}\b","[凭据已隐藏]",text)
    text=re.sub(r"[\x00-\x1f\x7f-\x9f]"," ",text)
    return text.strip()[:limit] or "未命名"

def diagnostic_type(ex):
    name=type(ex).__name__
    return name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}",name) else "Error"

# Only fixed strings generated by our own validation are safe to expose.
SAFE_DIAGNOSTIC_REASONS={
    ARCHIVE_PROTECTED,ARCHIVE_NOT_MEMBER,ARCHIVE_INACCESSIBLE,
    "会话已开启内容保护，禁止保存附件","消息不存在或当前账号无访问权限","消息已限制保存或为限时消息，无法下载","消息不可访问或限制保存","频道限制保存","链接格式错误","链接过长","请输入 HTTP/HTTPS 文件链接，不支持磁力等协议","请填写准确的 Telegram 消息链接","不支持的消息链接格式","消息编号无效","不支持的 Telegram 消息链接参数","此评论不存在或无法访问，请确认评论链接","评论不可访问或限制保存","当前账号无法直接读取这条评论，请确认讨论组访问权限","当前账号无法读取频道评论，请确认讨论组访问权限",
    "个人账号尚未连接","会话 ID 或用户名格式不正确","会话受限或未加入","该会话受限或未加入",
    "来源与目标相同","正则表达式执行超时，请简化规则","未知下载类型","消息或附件不可保存，请重新提交",
    "目标目录无效","目标目录异常","临时文件异常","超过文件大小限制","磁盘剩余空间不足","下载大小不匹配",
    "下载不完整，可重试","重名文件过多","链接任务信息缺失，请重新提交","不支持此文件类型",
    "链接无效或过长","链接包含无效字符","链接格式无效","仅支持不含登录凭据的 HTTP/HTTPS 公网直链",
    "链接包含不支持的地址或片段","仅支持标准 HTTP/HTTPS 端口","域名格式无效","仅支持公网域名或公网 IP",
    "不允许访问非公网地址","下载域名解析到非公网 Fake-IP，请检查 DNS","公网 DNS 查询失败","公网 DNS 响应异常",
    "公网 DNS 未找到下载域名","公网 DNS 返回非公网或无效地址","无法解析链接域名","不允许访问带网络作用域的地址",
    "未找到可用的公网地址","链接下载超时","连接地址与校验结果不一致","HTTPS 证书或安全连接校验失败",
    "无法连接下载地址","读取下载响应失败","重定向地址无效或次数过多","不允许 HTTPS 降级到 HTTP",
    "重定向次数过多","下载连接中断，可重试","此链接返回网页或播放清单，不是文件直链",
    "此链接返回网页正文，不是文件直链","链接返回网页或播放清单，不是文件直链","链接返回 XML 文本，不是文件直链",
    "链接返回 JSON 文本，不是文件直链","服务器返回无效文件长度","服务器返回无效断点范围","断点长度与文件长度不一致",
    "服务器返回压缩响应，无法安全校验文件","服务器返回无效传输编码","此链接不是支持的文件类型",
    "服务器返回错误的探测范围","文件为空或超过大小限制","链接没有可下载的文件内容","文件探测响应不完整",
    "临时文件目录无效","临时文件无法打开","文件超过大小限制","服务器文件已变化，请重新解析链接",
    "服务器返回不完整或错误的断点范围","无法安全恢复下载","文件大小已变化，请重新解析链接","文件大小校验失败",
    "文件超过大小限制或大小校验失败","文件下载不完整，可重试",
}

def safe_stored_diagnostic(value):
    value=str(value or "")
    if value in SAFE_DIAGNOSTIC_REASONS:return value
    if re.fullmatch(r"下载服务器返回 HTTP [1-5]\d\d|Telegram 限流，至少等待 \d{1,10} 秒再重试|下载失败：[A-Za-z_][A-Za-z0-9_]{0,70}(?:Error|Exception)|[A-Za-z_][A-Za-z0-9_]{0,70}(?:Error|Exception)",value):return value
    return "操作失败，请检查网络、访问权限或任务设置"

def diagnostic_reason(ex):
    if isinstance(ex,errors.FloodWaitError):
        return f"Telegram 限流，至少等待 {max(0,int(ex.seconds))} 秒再重试"
    name=diagnostic_type(ex)
    if name in ("ChannelPrivateError","ChannelInvalidError","ChatAdminRequiredError","UserNotParticipantError","PeerIdInvalidError","ChatIdInvalidError"):
        return ARCHIVE_INACCESSIBLE
    if name in ("AuthKeyUnregisteredError","SessionRevokedError","UnauthorizedError","AuthKeyDuplicatedError"):
        return "Telegram 登录授权已失效，请重新连接账号"
    if isinstance(ex,UserError):
        return safe_stored_diagnostic(str(ex))
    if isinstance(ex,(asyncio.TimeoutError,ConnectionError)):
        return "Telegram 连接或请求超时，请检查网络和代理"
    if isinstance(ex,OSError):
        return "网络或本地存储异常，请检查连接和磁盘"
    return "操作异常，请检查账号状态、网络连接或存储"

def source_log_label(src):
    return f"来源「{diagnostic_label(src.get('title'))}」({diagnostic_label(src.get('chat'),50)})"

def automation_log_label(kind,row):
    label="转发规则" if kind=="forward" else "定时任务"
    target=diagnostic_label(row.get("target_title") or row.get("target"),65)
    source=f" · 来源 {diagnostic_label(row.get('source_title') or row.get('source'),65)}" if kind=="forward" else ""
    return f"{label}「{diagnostic_label(row.get('name'),65)}」({diagnostic_label(row.get('id'),40)}){source} · 目标 {target}"

def download_log_label(j):
    return download_queue.job_log_label(j)

def download_link_label(url):
    # Keep only Telegram conversation/message identifiers or public domain.
    # Never log an invite, credentials, a signed URL path or query values.
    try:
        u=urlsplit(str(url).strip())
        if u.hostname in ("t.me","telegram.me"):
            try:
                peer,mid,comment=parse_message_link(str(url).strip())
                return "Telegram 会话 "+diagnostic_label(peer,60)+" · 消息 #"+str(mid)+(" · 评论 #"+str(comment) if comment else "")
            except (UserError,ValueError):return "Telegram 消息链接（格式无效，链接内容已隐藏）"
        if u.hostname:return "网络文件 · 域名 "+diagnostic_label(u.hostname,120)
    except ValueError:pass
    return "无效或不支持的链接（内容已隐藏）"


class ArchiveTelegramClient(TelegramClient):
    async def _handle_auto_reconnect(self):
        # Telethon invokes this on successful transport reconnection. Keep
        # its original update/subscription behavior; only mark our archive
        # live boundary before the high-level request.
        hook=getattr(self,"archive_reconnect_hook",None)
        try:
            if hook:hook(self)
        finally:
            await super()._handle_auto_reconnect()


class Engine:
    def __init__(self):
        self.user=None;self.bot=None;self.user_key=None;self.bot_key=None
        self.qr=None;self.qr_task=None;self.tasks=[];self.batches={};self.cache={};self.bot_ai_seen={}
        self.user_status="未配置";self.bot_status="未配置";self.user_identity=None;self.bot_identity=None;self.lock=asyncio.Lock();self.bot_test_lock=asyncio.Lock();self.bot_test_at=0;self.dialog_cache_lock=asyncio.Lock()
        self.busy=None;self.identity_refresh_at=0;self.folder_retry_at=0;self.last_minute=None;self.invalid_schedule_warned={};self.archive_retry={};self.archive_failures={};self.archive_manual_at={};self.archive_checked={};self.archive_flood_until=0;self.archive_health_lock=asyncio.Lock();self.reply_retry_at=0;self.reply_wakeup=asyncio.Event();self.connection_log_states={}
        # UTC-second fence for the currently ready Telegram transport. Until
        # authorization/identity verification completes, nothing is archived.
        self.archive_live_since=None;self.archive_transport=None
        self.archive_verified={}
        self.archive_projection_lock=asyncio.Lock();self.archive_projection_last=None;self.archive_projection_retry_at=None
        from .bot_menu import BotMenu
        self.bot_menu=BotMenu(self)
    async def start(self):
        self.bot_menu.stopping=False
        self.tasks=[asyncio.create_task(self.manage()),asyncio.create_task(self.download_loop()),asyncio.create_task(self.schedule_loop()),asyncio.create_task(self.archive_projection_loop()),asyncio.create_task(self.archive_health_loop()),asyncio.create_task(self.reply_loop())]
    async def stop(self):
        self.archive_live_since=None;self.archive_transport=None
        for t in self.tasks:t.cancel()
        if self.qr_task:self.qr_task.cancel()
        await asyncio.gather(*self.tasks,return_exceptions=True)
        if self.qr_task:await asyncio.gather(self.qr_task,return_exceptions=True)
        await self.bot_menu.stop()
        for cli in (self.user,self.bot):
            if cli:await cli.disconnect()
        # Graceful shutdown drains accepted local records only. No history or
        # filesystem projection, including when the legacy archive mount is absent.
        db.flush_pending(durable=True)
    def state(self):
        return {"user":self.user_status,"bot":self.bot_status,"qr":self.qr,"active_job":self.busy,"user_identity":self.user_identity if self.user_status=="已连接" else None,"bot_identity":self.bot_identity if self.bot_status=="已连接" else None,"folder_sync":registry.folder_status(registry.get(db.WORKSPACE_ID))}
    def client(self,name,cfg):
        proxy=None
        if cfg.get("proxy"):
            u=urlsplit(cfg["proxy"])
            if u.scheme not in ("socks5","socks4","http") or not u.hostname or not u.port:raise UserError("代理地址无效")
            proxy=(u.scheme,u.hostname,u.port,True,u.username,u.password)
        cls=ArchiveTelegramClient if name=="user" else TelegramClient
        client=cls(DurableSQLiteSession(str(db.DATA/name)),int(cfg["api_id"]),cfg["api_hash"],proxy=proxy,timeout=10,connection_retries=2,request_retries=1,flood_sleep_threshold=0,device_model="TG Hub",app_version=VERSION,sequential_updates=True)
        if name=="user":client.archive_reconnect_hook=self._archive_reconnected
        return client
    @staticmethod
    def _archive_transport_token(cli):
        # The supported Telethon sender resets its random MTProto session ID
        # before automatic reconnect. This detects a new transport even if
        # is_connected() remained true or an event beat the callback.
        state=getattr(getattr(cli,"_sender",None),"_state",None)
        return (id(cli),getattr(state,"id",None))
    def _archive_ready(self,cli,*,force=False):
        if cli is not self.user:return
        token=self._archive_transport_token(cli)
        if force or self.archive_live_since is None or token!=self.archive_transport:
            state=getattr(getattr(cli,"_sender",None),"_state",None)
            offset=getattr(state,"time_offset",0)
            # Telegram message dates are whole UTC seconds. Include the
            # connection's own second instead of discarding genuine messages
            # merely because the local handshake had a fractional timestamp.
            stamp=datetime.now(timezone.utc)+timedelta(seconds=offset if type(offset) is int else 0)
            self.archive_live_since=stamp.replace(microsecond=0)
            self.archive_transport=token
            # A healthy check from a prior authorization/transport cannot
            # postpone the next real permission check after reconnect.
            self.archive_verified.clear()
            self.archive_checked.clear()
    def _archive_reconnected(self,cli):
        if cli is self.user and self.user_status=="已连接" and self.archive_live_since is not None:
            self._archive_ready(cli,force=self._archive_transport_token(cli)[1] is None)
    def _archive_live_event(self,event):
        cli=self.user
        if cli is None or self.archive_live_since is None:return False
        event_client=getattr(event,"client",None)
        if event_client is not None and event_client is not cli:return False
        transport=getattr(getattr(cli,"_sender",None),"_transport_connected",None)
        if callable(transport) and not transport():return False
        self._archive_ready(cli)
        stamp=getattr(event.message,"date",None)
        if not isinstance(stamp,datetime):return False
        if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone.utc)
        return stamp.astimezone(timezone.utc)>=self.archive_live_since
    def bind_identity(self,me):
        if not me or getattr(me,"bot",False):raise UserError("个人账号验证失败")
        identity=self.identity(me)
        try:
            if self.busy and not registry.get(db.WORKSPACE_ID)["folder"]:raise registry.WorkspaceError("等待当前下载完成后绑定目录")
            registry.claim_user(db.WORKSPACE_ID,identity)
            row=registry.get(db.WORKSPACE_ID);dr=registry.download_root()
            if not row.get("folder_pending") and db.DOWNLOADS!=dr/row["folder"]:
                registry.move_storage(db.WORKSPACE_ID,db,archive_store)
        except (registry.WorkspaceError,OSError) as ex:raise UserError(str(ex) if isinstance(ex,registry.WorkspaceError) else "账号目录初始化失败，请检查挂载权限")
        self.identity_refresh_at=time.monotonic()+300
        self.try_folder_sync(force=True)
        return identity
    def try_folder_sync(self,force=False):
        now=time.monotonic()
        if not force and now<self.folder_retry_at:return registry.folder_status(registry.get(db.WORKSPACE_ID))
        # Synchronous on the event loop: download_loop cannot start a new job
        # after the busy check and before the paths have been atomically swapped.
        status=registry.sync_folder(db.WORKSPACE_ID,db,archive_store,busy=bool(self.busy))
        self.folder_retry_at=now+(5 if status.get("message","").startswith("等待") else 30)
        return status
    async def refresh_identity(self,cli,timeout=12):
        me=await asyncio.wait_for(cli.get_me(),timeout)
        if not me or getattr(me,"bot",False) or self.user is not cli:raise UserError("个人账号验证失败")
        self.user_identity=self.bind_identity(me)
        return self.user_identity
    def log_connection_transitions(self):
        for kind,label,status in (("user","Telegram 个人账号",self.user_status),("bot","Telegram 机器人",self.bot_status)):
            previous=self.connection_log_states.get(kind)
            if previous==status:continue
            self.connection_log_states[kind]=status
            # Report meaningful start/reconnect/disconnect and failures, not
            # every five-second validation, or an initially unconfigured bot.
            if previous is None and status in ("未配置","已关闭"):continue
            safe=diagnostic_label(status,180)
            try:db.log("account",label+" · "+(diagnostic_label(previous,180)+" → " if previous else "")+safe,"warning" if ("异常" in status or "失败" in status) else "info")
            except Exception:pass

    async def manage(self):
        while True:
            try:
                async with self.lock:
                    cfg=db.settings();common=(cfg["api_id"],cfg["api_hash"],cfg.get("proxy",""))
                    uk=common+(cfg["user_enabled"],);bk=common+(cfg["bot_enabled"],cfg["bot_token"])
                    if self.user_key!=uk:
                        self.archive_live_since=None;self.archive_transport=None
                        if self.qr_task:self.qr_task.cancel();await asyncio.gather(self.qr_task,return_exceptions=True);self.qr_task=None
                        if self.user:await self.user.disconnect()
                        self.user=None;self.user_key=uk;self.qr=None;self.user_identity=None;self.identity_refresh_at=0;self.user_status="未连接"
                    if self.bot_key!=bk:
                        if self.bot:await self.bot.disconnect()
                        self.bot=None;self.bot_key=bk;self.bot_identity=None;self.bot_status="未连接"
                    if cfg["user_enabled"] and cfg["api_id"] and cfg["api_hash"]:
                        if self.user is None:
                            self.user=self.client("user",cfg)
                            self.user.add_event_handler(self.on_user,events.NewMessage())
                            self.user.add_event_handler(self.on_edit,events.MessageEdited())
                            self.user.add_event_handler(self.on_deleted,events.MessageDeleted())
                        reconnected=not self.user.is_connected()
                        if reconnected:await asyncio.wait_for(self.user.connect(),20)
                        if await self.user.is_user_authorized():
                            # A connect alone does not subscribe to Telegram updates.
                            # A high-level request activates the update stream.
                            if reconnected or self.user_status!="已连接" or not self.user_identity:
                                await self.refresh_identity(self.user,20)
                                self._archive_ready(self.user,force=True)
                            elif time.monotonic()>=self.identity_refresh_at:
                                try:await self.refresh_identity(self.user)
                                except errors.FloodWaitError as ex:self.identity_refresh_at=time.monotonic()+max(60,ex.seconds)
                                except UserError:raise
                                except Exception:self.identity_refresh_at=time.monotonic()+60
                            self.user_status="已连接"
                            self.try_folder_sync()
                        elif self.user_status not in ("等待扫码","需要两步验证密码"):
                            self.archive_live_since=None;self.archive_transport=None;self.user_status="待登录"
                    else:
                        self.archive_live_since=None;self.archive_transport=None;self.user_status="已关闭" if cfg["api_id"] else "未配置"
                    if cfg["bot_enabled"] and cfg["bot_token"] and cfg["api_id"] and cfg["api_hash"] and cfg["allowed_ids"]:
                        try:
                            # Separate bot sessions must not compete for the same bot.
                            if db.WORKSPACE_ID!="main" and not registry.get(db.WORKSPACE_ID)["user_id"]:raise UserError("请先登录此工作空间的个人账号")
                            registry.claim_bot(db.WORKSPACE_ID,cfg["bot_token"])
                            if self.bot is None:
                                self.bot=self.client("bot-"+cfg["bot_token"].split(":")[0],cfg)
                                self.bot.add_event_handler(self.on_bot,events.NewMessage(incoming=True))
                                self.bot.add_event_handler(self.on_album,events.Album())
                                self.bot.add_event_handler(self.on_callback,events.CallbackQuery())
                            if not self.bot.is_connected():
                                self.bot_menu.registration_key=None
                                await asyncio.wait_for(self.bot.start(bot_token=cfg["bot_token"]),25)
                            bot=await asyncio.wait_for(self.bot.get_me(),12)
                            if not bot or not bot.bot or str(bot.id)!=cfg["bot_token"].split(":")[0]:raise UserError("Bot 会话不匹配")
                            self.bot_identity=self.identity(bot);self.bot_status="已连接"
                            await self.bot_menu.register()
                        except Exception as e:
                            self.bot_status="连接失败："+(str(e) if isinstance(e,(UserError,registry.WorkspaceError)) else type(e).__name__)
                            if self.bot:await self.bot.disconnect()
                    else:self.bot_status="已关闭" if cfg["bot_token"] else "未配置"
            except asyncio.CancelledError:raise
            except Exception as e:
                self.archive_live_since=None;self.archive_transport=None
                self.user_status="连接异常："+(str(e) if isinstance(e,UserError) else type(e).__name__)
            self.log_connection_transitions()
            await asyncio.sleep(5)
    @staticmethod
    def identity(me):
        if not me or not getattr(me,"id",None):raise UserError("Telegram 未返回账号身份")
        return {"id":str(me.id),"username":getattr(me,"username",None) or "","name":" ".join(x for x in (getattr(me,"first_name",None),getattr(me,"last_name",None)) if x)}
    async def test_user_connection(self):
        async with self.lock:
            cfg=db.settings()
            if not cfg["user_enabled"] or not self.user or self.user_status!="已连接":raise UserError("请先连接 Telegram 个人账号")
            key=(cfg["api_id"],cfg["api_hash"],cfg.get("proxy",""),cfg["user_enabled"])
            if self.user_key!=key:raise UserError("账号配置正在更新，请稍后测试")
            cli=self.user;started=time.monotonic()
            try:
                me=await asyncio.wait_for(cli.get_me(),12)
            except asyncio.TimeoutError:raise UserError("个人账号验证超时，请检查 Telegram 网络")
            except Exception as ex:raise UserError("个人账号验证失败："+type(ex).__name__)
            if not me or getattr(me,"bot",False) or self.user is not cli or db.settings()["user_enabled"] is not True:raise UserError("个人账号登录状态已变化，请重新验证")
            self.user_identity=self.bind_identity(me)
            return {"ok":True,"identity":self.user_identity,"elapsed_ms":round((time.monotonic()-started)*1000),"folder_sync":registry.folder_status(registry.get(db.WORKSPACE_ID))}
    async def test_bot_connection(self,user_id):
        cfg=db.settings()
        if user_id not in cfg["allowed_ids"]:raise UserError("测试接收用户必须在已保存的授权用户 ID 列表内")
        if not cfg["bot_enabled"] or not cfg["bot_token"] or not self.bot or self.bot_status!="已连接":raise UserError("请先启用并连接 Telegram 机器人")
        expected=(cfg["api_id"],cfg["api_hash"],cfg.get("proxy",""),cfg["bot_enabled"],cfg["bot_token"])
        if self.bot_key!=expected:raise UserError("机器人配置正在更新，请稍后测试")
        if self.bot_test_lock.locked():raise UserError("已有连接测试正在进行")
        async with self.bot_test_lock:
            if self.bot_test_at and time.monotonic()-self.bot_test_at<5:raise UserError("请间隔 5 秒再测试")
            cli=self.bot;started=time.monotonic()
            try:
                me=await asyncio.wait_for(cli.get_me(),12)
                if not me or not getattr(me,"bot",False) or str(me.id)!=cfg["bot_token"].split(":")[0]:raise UserError("机器人身份与已保存配置不匹配")
                identity=self.identity(me)
                if user_id==me.id:raise UserError("测试接收人必须是个人 Telegram 用户")
                current=db.settings()
                if self.bot is not cli or not current["bot_enabled"] or current["bot_token"]!=cfg["bot_token"] or user_id not in current["allowed_ids"]:raise UserError("机器人或授权用户配置已变化，请重新测试")
                stamp=datetime.now(ZoneInfo(current["timezone"])).strftime("%Y-%m-%d %H:%M:%S")
                self.bot_test_at=time.monotonic()
                sent=await asyncio.wait_for(cli.send_message(types.PeerUser(user_id),"✅ TG Hub 连接测试成功\nTelegram 机器人发送正常。\n测试时间："+stamp,link_preview=False),12)
                if not sent or not getattr(sent,"id",None):raise UserError("Telegram 未确认测试消息发送结果")
            except UserError:raise
            except errors.FloodWaitError as ex:raise UserError("Telegram 限流，请等待 "+str(ex.seconds)+" 秒再测试")
            except (ValueError,errors.PeerIdInvalidError,errors.UserIsBlockedError,errors.ChatWriteForbiddenError):
                raise UserError("无法给该用户发送消息，请先用这个账号在 Telegram 打开机器人并点击 Start，再测试")
            except asyncio.TimeoutError:raise UserError("发送结果未确认（超时），请先检查 Telegram 对话，避免重复发送")
            except Exception as ex:raise UserError("机器人连接测试失败："+type(ex).__name__)
            self.bot_identity=identity
            db.log("account","Telegram 机器人测试消息已发送")
            return {"ok":True,"identity":identity,"recipient_id":str(user_id),"message_id":sent.id,"elapsed_ms":round((time.monotonic()-started)*1000)}
    def require_user(self):
        if not self.user or self.user_status!="已连接":raise UserError("个人账号尚未连接")
        return self.user
    async def logout_personal(self):
        async with self.lock:
            if self.busy:raise UserError("当前有下载任务正在运行，请稍后退出")
            if not self.user or not self.user.is_connected():raise UserError("请先启用并连接个人账号")
            self.user_status="退出登录中";self.archive_live_since=None;self.archive_transport=None
            if self.qr_task:
                self.qr_task.cancel();await asyncio.gather(self.qr_task,return_exceptions=True);self.qr_task=None
            cli=self.user
            try:
                if await cli.is_user_authorized():
                    if not await cli.log_out():raise UserError("Telegram 未确认退出，请稍后重试")
                else:await cli.disconnect()
            except Exception:
                self.user_status="连接验证中";raise UserError("退出登录未确认，请先测试连接")
            self.user=None;self.user_key=None;self.user_identity=None;self.qr=None;self.user_status="待登录"
            db.write("DELETE FROM dialog_cache")
            db.log("account","个人账号退出登录，工作空间配置和归档保留")
            return self.state()
    async def begin_qr(self):
        async with self.lock:
            if not self.user or not self.user.is_connected():raise UserError("请先保存 API 凭据并启用个人账号")
            if await self.user.is_user_authorized():raise UserError("账号已经登录")
            if self.qr_task:self.qr_task.cancel();await asyncio.gather(self.qr_task,return_exceptions=True)
            token=await self.user.qr_login()
            img=qrcode.make(token.url);stream=io.BytesIO();img.save(stream,format="PNG")
            self.qr="data:image/png;base64,"+base64.b64encode(stream.getvalue()).decode()
            self.user_status="等待扫码"
            self.qr_task=asyncio.create_task(self.wait_qr(token))
            return self.state()
    async def wait_qr(self,token):
        try:
            await token.wait(timeout=120);me=await asyncio.wait_for(self.user.get_me(),20);self.user_identity=self.bind_identity(me);self._archive_ready(self.user,force=True);self.user_status="已连接";db.log("account","个人账号已登录")
        except errors.SessionPasswordNeededError:self.user_status="需要两步验证密码"
        except asyncio.TimeoutError:self.user_status="二维码已过期"
        except asyncio.CancelledError:raise
        except Exception as e:self.user_status="登录失败："+(str(e) if isinstance(e,UserError) else type(e).__name__)
        finally:self.qr=None
    async def password(self,password):
        if not self.user or self.user_status!="需要两步验证密码":raise UserError("当前没有等待两步验证的登录")
        await self.user.sign_in(password=password);me=await asyncio.wait_for(self.user.get_me(),20);self.user_identity=self.bind_identity(me);self._archive_ready(self.user,force=True);self.user_status="已连接";return self.state()
    async def resolve(self,ref):
        cli=self.require_user()
        ent=await cli.get_entity(source_ref(ref))
        if getattr(ent,"noforwards",False) or getattr(ent,"left",False) or getattr(ent,"kicked",False):raise UserError("会话受限或未加入")
        return {"chat":str(utils.get_peer_id(ent)),"title":utils.get_display_name(ent)}
    def cached_dialogs(self):
        row=registry.get(db.WORKSPACE_ID)
        if not row or not row["user_id"] or row["state"]!="active":return {"items":[],"updated_at":None}
        rows=db.rows("SELECT updated,payload FROM dialog_cache WHERE slot=1 AND owner=?",(row["user_id"],))
        if not rows:return {"items":[],"updated_at":None}
        try:return {"items":json.loads(rows[0]["payload"]),"updated_at":rows[0]["updated"]}
        except (TypeError,ValueError):return {"items":[],"updated_at":None}
    async def dialogs(self):
        # Only an explicit refresh ever invokes Telegram. Keep the previous
        # committed snapshot on failures, and never publish a partial fetch.
        if self.dialog_cache_lock.locked():raise UserError("会话正在刷新，请稍后重试")
        async with self.dialog_cache_lock:
            cli=self.require_user()
            row=registry.get(db.WORKSPACE_ID);owner=row["user_id"] if row else ""
            if not owner or not self.user_identity or str(self.user_identity["id"])!=owner:raise UserError("个人账号身份尚未验证，请稍后再刷新")
            result=[];seen=set()
            try:
                async for d in cli.iter_dialogs(limit=300):
                    chat=str(d.id)
                    if chat in seen or any(getattr(d.entity,k,False) for k in ("noforwards","left","kicked")):continue
                    seen.add(chat)
                    result.append({"chat":chat,"title":str(d.name or chat)[:300],"group":bool(d.is_group or d.is_channel)})
            except errors.FloodWaitError as e:
                raise UserError(f"Telegram 限流，请在 {e.seconds} 秒后重试；已保留上次会话列表") from None
            except Exception:
                raise UserError("读取 Telegram 会话失败，已保留上次会话列表") from None
            row=registry.get(db.WORKSPACE_ID)
            if self.user is not cli or self.user_status!="已连接" or not row or row["user_id"]!=owner or row["state"]!="active":
                raise UserError("账号状态已变化，请重新刷新会话")
            updated=db.utcnow()
            db.write("INSERT INTO dialog_cache(slot,owner,updated,payload) VALUES(1,?,?,?) ON CONFLICT(slot) DO UPDATE SET owner=excluded.owner,updated=excluded.updated,payload=excluded.payload",(owner,updated,json.dumps(result,ensure_ascii=False)))
            db.log("account",f"刷新会话缓存完成：{len(result)} 个可用会话")
            return {"items":result,"updated_at":updated}
    async def inspect(self,url):
        cli=self.require_user();peer,mid,comment=parse_message_link(url);ent=await cli.get_entity(peer)
        if comment:
            # Telegram's comment ID belongs to the linked discussion group,
            # not the broadcast channel. Scope the lookup to the parent post.
            if getattr(ent,"noforwards",False):raise UserError("频道限制保存")
            try:
                # getReplies uses an exclusive offset_id; offset=0 with a
                # narrow ID range can return an empty result even when the
                # requested comment exists. Start immediately after its ID.
                after=comment+1 if comment<2147483647 else 0
                replies=await cli(functions.messages.GetRepliesRequest(peer=ent,msg_id=mid,offset_id=after,offset_date=None,add_offset=0,limit=1,max_id=after,min_id=comment-1 if after else 0,hash=0))
                found=[m for m in replies.messages if m.id==comment and isinstance(getattr(m,"peer_id",None),types.PeerChannel) and utils.get_peer_id(m.peer_id)!=utils.get_peer_id(ent)]
                if len(found)!=1:raise UserError("此评论不存在或无法访问，请确认评论链接")
                linked_id=utils.get_peer_id(found[0].peer_id)
                group=next((c for c in replies.chats if utils.get_peer_id(c)==linked_id),None)
                if group is None or restricted(found[0],group):raise UserError("评论不可访问或限制保存")
                ent=await cli.get_entity(group);mid=comment
                # Confirm the worker can read the exact message through the
                # same group entity; never fall back to the parent post.
                msg=await cli.get_messages(ent,ids=mid)
                if not msg or msg.id!=mid or utils.get_peer_id(msg.peer_id)!=linked_id:raise UserError("当前账号无法直接读取这条评论，请确认讨论组访问权限")
            except (errors.RPCError,ValueError) as exc:raise UserError("当前账号无法读取频道评论，请确认讨论组访问权限") from exc
        else:
            if getattr(ent,"noforwards",False):raise UserError("会话已开启内容保护，禁止保存附件")
            msg=await cli.get_messages(ent,ids=mid)
        if getattr(ent,"noforwards",False):raise UserError("会话已开启内容保护，禁止保存附件")
        if not msg or isinstance(msg,types.MessageEmpty):raise UserError("消息不存在或当前账号无访问权限")
        if restricted(msg,ent):raise UserError("消息已限制保存或为限时消息，无法下载")
        # Exact message only, not adjacent unrelated messages.
        return {"peer":str(utils.get_peer_id(ent)),"mid":mid,"title":utils.get_display_name(ent),"items":[{"kind":k,"name":meta(msg,k)[0],"size":meta(msg,k)[1]} for k in download_kinds(msg)]}
    async def inspect_download(self,url,via="网页"):
        url=url.strip();source=download_link_label(url);started=time.monotonic()
        try:
            try:host=urlsplit(url).hostname
            except ValueError:raise UserError("链接格式错误") from None
            if host in ("t.me","telegram.me"):result=await self.inspect(url)
            else:
                try:result=await link_tasks.preview(url)
                except (link_download.LinkDownloadError,link_tasks.LinkTaskError) as e:raise UserError(str(e)) from e
        except asyncio.CancelledError:raise
        except Exception as e:
            reason=diagnostic_reason(e)
            db.log("download",f"{via}链接解析失败 · {source} · {reason}（{diagnostic_type(e)}） · 耗时 {time.monotonic()-started:.2f} 秒","warning")
            if isinstance(e,UserError):raise
            raise UserError(reason) from None
        items=result["items"]
        listing="；".join(f"{diagnostic_label(x.get('name'),100)}（{LABELS.get(x.get('kind'),'附件')}，{download_queue.file_size(x.get('size'),True)}）" for x in items[:6])
        if len(items)>6:listing+=f"；另 {len(items)-6} 个附件"
        db.log("download",f"{via}链接解析{'成功' if items else '完成'} · {source} · 识别 {len(items)} 个附件"+(" · "+listing if listing else " · 没有可下载附件")+f" · 耗时 {time.monotonic()-started:.2f} 秒")
        return result
    async def queue_preview(self,v,chosen,owner=0):
        if not chosen or not chosen<=KINDS:raise UserError("请选择下载类别")
        items=[x for x in v["items"] if x["kind"] in chosen]
        if not items:raise UserError("没有可下载的附件")
        if v.get("external"):jobs=[db.enqueue_link(v["external"],owner)]
        else:jobs=[db.enqueue("user",v["peer"],v["mid"],x["kind"],x["name"],x["size"]) for x in items]
        for j in jobs:download_queue.job_log_submission(j,"机器人" if owner else "网页")
        return jobs
    async def record(self,msg,chat,title,scope="live",batch="",require_enabled=False,generation=None,ingest_method="",entity=None,started_at=None,*,replayable=False):
        if started_at is None:started_at=time.monotonic()
        if restricted(msg,entity):return None
        kindlist=kinds(msg)
        media=next((k for k in kindlist if k!="texts"),"texts")
        name,size=meta(msg,media) if media!="texts" else ("",0)
        sender=getattr(msg,"sender",None)
        s=utils.get_display_name(sender) if sender else str(getattr(msg,"sender_id","") or "")
        entity=entity or getattr(msg,"chat",None)
        link=archive_store.message_link(chat,msg.id,getattr(entity,"username","") or "")
        reply_id=getattr(msg,"reply_to_msg_id",None)
        reply_sender=reply_text=reply_state=""
        peer=getattr(getattr(msg,"reply_to",None),"reply_to_peer_id",None)
        same_chat=peer is None or str(utils.get_peer_id(peer))==str(chat)
        if reply_id:
            reply_state="unavailable"
            if same_chat:
                cached=archive_store.find_reply(scope,batch,chat,reply_id)
                if cached:reply_sender,reply_text=cached
                elif scope=="live":
                    # Make the new message immediately visible. Missing quotes
                    # are asynchronously enriched in the same ordinary buffer.
                    reply_state="pending"
                elif hasattr(msg,"get_reply_message") and time.monotonic()>=self.reply_retry_at:
                    try:
                        parent=await asyncio.wait_for(msg.get_reply_message(),1.5)
                        if parent and not restricted(parent,getattr(parent,"chat",None)) and str(getattr(parent,"chat_id",chat))==str(chat):
                            reply_sender,reply_text=self.reply_content(parent)
                    except errors.FloodWaitError as ex:self.reply_retry_at=time.monotonic()+max(60,ex.seconds)
                    except Exception:pass
        result=archive_store.put(scope,batch,chat,title,msg.id,msg.date,s,msg.raw_text or "",media,name,size,reply_id,require_enabled,generation,ingest_method,link,reply_sender,reply_text,reply_state,started_at,replayable=replayable)
        if reply_state=="pending" and result is not None:self.reply_wakeup.set()
        return result
    def reply_content(self,parent):
        sender=getattr(parent,"sender",None)
        name=utils.get_display_name(sender) if sender else str(getattr(parent,"sender_id","") or "")
        pk=next((k for k in kinds(parent) if k!="texts"),"texts")
        return name,archive_store.message_body({"body":parent.raw_text or "","filename":meta(parent,pk)[0] if pk!="texts" else "","kind":pk})
    async def fetch_reply(self,job):
        cached=archive_store.find_reply("live","",job["chat"],job["reply_id"])
        if cached:return cached
        cli=self.require_user()
        ent=await cli.get_entity(peer_ref(job["chat"]))
        if getattr(ent,"noforwards",False) or getattr(ent,"left",False) or getattr(ent,"kicked",False):return None
        parent=await cli.get_messages(ent,ids=job["reply_id"])
        if not parent or isinstance(parent,types.MessageEmpty) or restricted(parent,ent) or str(getattr(parent,"chat_id",job["chat"]))!=job["chat"]:return None
        return self.reply_content(parent)
    async def fill_reply(self,job):
        try:
            context=await asyncio.wait_for(self.fetch_reply(job),5)
            if context:archive_store.finish_reply(job,"resolved",*context)
            else:archive_store.finish_reply(job,"unavailable")
        except asyncio.CancelledError:raise
        except errors.FloodWaitError as ex:
            delay=max(60,ex.seconds);self.reply_retry_at=time.monotonic()+delay
            archive_store.finish_reply(job,"pending",delay=delay)
        except Exception:
            # Transient network failures get two delayed attempts. This never
            # blocks the event handler, and a protected/deleted reply isn't retried.
            if job["reply_attempts"]<2:archive_store.finish_reply(job,"pending",delay=15 if not job["reply_attempts"] else 60)
            else:archive_store.finish_reply(job,"unavailable")
    async def reply_loop(self):
        while True:
            try:
                if self.user and self.user_status=="已连接" and time.monotonic()>=self.reply_retry_at:
                    jobs=archive_store.pending_replies()
                    if jobs:
                        for job in jobs:
                            if time.monotonic()<self.reply_retry_at or self.user_status!="已连接":break
                            await self.fill_reply(job)
                            await asyncio.sleep(.15)
                        continue
                self.reply_wakeup.clear()
                try:await asyncio.wait_for(self.reply_wakeup.wait(),2)
                except asyncio.TimeoutError:pass
            except asyncio.CancelledError:raise
            except Exception as ex:db.log("archive","引用补齐异常："+type(ex).__name__,"warning");await asyncio.sleep(2)
    @staticmethod
    def archive_projection_minutes():
        value=db.settings().get("archive_projection_minutes",ARCHIVE_PROJECTION_SECONDS//60)
        return value if type(value) is int and 1<=value<=60 else ARCHIVE_PROJECTION_SECONDS//60

    def archive_projection_busy(self):
        return self.archive_projection_lock.locked()

    def archive_projection_due(self,now):
        if self.archive_projection_busy():return False
        if self.archive_projection_last is None:return True
        due=self.archive_projection_last+self.archive_projection_minutes()*60
        if self.archive_projection_retry_at is not None:due=min(due,self.archive_projection_retry_at)
        return now>=due

    @staticmethod
    def _log_archive_commit(count):
        if count:db.log("archive",f"消息归档完成：保存 {count} 条消息变更",replayable=True)

    @staticmethod
    def _archive_warning(detail):
        # A failed batch must not be retried implicitly by writing its error.
        # Only insert a FULL warning separately if no event ID is reserved in
        # the ordinary buffer; otherwise the console preserves the diagnostic.
        try:
            with db.BUFFER_LOCK:
                if db.pending_events:raise RuntimeError("buffered event IDs")
                with db.conn() as c:db.log("archive",detail,"warning",connection=c)
        except Exception:
            import logging
            logging.getLogger(__name__).warning("%s",detail)

    @staticmethod
    def _flush_archive_now():
        messages=archive_store.flush(durable=True)
        return {"messages_written":messages,"messages_pending":archive_store.pending(),"ok":True}

    async def flush_archive_now(self):
        if self.archive_projection_busy():raise UserError("归档正在处理，请稍后重试")
        async with self.archive_projection_lock:
            try:result=await asyncio.to_thread(self._flush_archive_now)
            except Exception:result={"messages_written":0,"messages_pending":archive_store.pending(),"ok":False}
            if result["ok"]:
                self.archive_projection_last=time.monotonic();self.archive_projection_retry_at=None
                if result["messages_written"]:db.log("archive",f"立即归档完成：已持久保存 {result['messages_written']} 条消息变更；仅处理本地已收消息")
            else:self._archive_warning("立即归档未完成：数据库写入异常，请稍后重试")
            return result

    async def archive_retention_tick(self,now=None):
        today=archive_store.retention_day(now)
        if getattr(self,"archive_retention_last_day",None)==today:return False
        await asyncio.to_thread(archive_store.clean_retention,today=today)
        self.archive_retention_last_day=today
        return True

    async def archive_projection_loop(self):
        # Keep the existing dynamic interval and pressure-trigger behavior.
        # No file presence scans or derived projection jobs.
        while True:
            try:
                await self.archive_retention_tick()
                if self.archive_projection_due(time.monotonic()):
                    async with self.archive_projection_lock:
                        count=await asyncio.to_thread(archive_store.flush,durable=False)
                        self._log_archive_commit(count)
                        self.archive_projection_last=time.monotonic();self.archive_projection_retry_at=None
            except asyncio.CancelledError:raise
            except Exception as ex:
                self._archive_warning("数据库归档维护异常："+diagnostic_reason(ex)+"（"+type(ex).__name__+"）")
            await asyncio.sleep(2)
    def _current_archive_source(self,src):
        rows=db.rows("SELECT * FROM sources WHERE chat=? AND enabled=1 AND archive_started_at=?",(src["chat"],src["archive_started_at"]))
        return rows[0] if rows else None
    def _archive_result(self,status,detail,*,scanned=0,added=0,retry_after=0):
        return {"ok":status=="recovered","status":status,"detail":detail,"retry_after":max(0,int(retry_after)),"scanned":scanned,"added":added}
    def _archive_failure(self,src,ex,manual=False,from_event=False):
        now=time.monotonic();chat=src["chat"];generation=src["archive_started_at"]
        reason=diagnostic_reason(ex);kind=diagnostic_type(ex)
        if isinstance(ex,errors.FloodWaitError):
            self.archive_flood_until=max(self.archive_flood_until,now+max(60,int(ex.seconds)))
        current=self._current_archive_source(src)
        if not current:return self._archive_result("busy","来源设置已变化，请刷新后重试")
        previous=self.archive_failures.get(chat,{})
        same=previous.get("generation")==generation and previous.get("reason")==reason and previous.get("kind")==kind
        if from_event and same and now<self.archive_retry.get(chat,0):
            # Repeated failing event handlers must not move the automatic
            # retry deadline indefinitely forward or flood the database.
            return self._archive_result("error",current["last_error"],retry_after=max(1,int(self.archive_retry[chat]-now)))
        repeats=(previous.get("repeats",0)+1) if same else 1
        blocked=reason in (ARCHIVE_PROTECTED,ARCHIVE_NOT_MEMBER,ARCHIVE_INACCESSIBLE)
        delay=max(60,int(ex.seconds)) if isinstance(ex,errors.FloodWaitError) else min(1800,300*2**min(repeats-1,3)) if blocked else min(900,60*2**min(repeats-1,4))
        due=max(now+delay,self.archive_flood_until)
        self.archive_retry[chat]=due
        self.archive_verified.pop(chat,None)
        last_log=previous.get("last_log",0) if same else 0
        self.archive_failures[chat]={"generation":generation,"reason":reason,"kind":kind,"repeats":repeats,"at":now,"last_log":last_log}
        detail=f"{reason}（{kind}）"
        if not db.write("UPDATE sources SET last_error=? WHERE chat=? AND enabled=1 AND archive_started_at=?",(detail,chat,generation)):
            return self._archive_result("busy","来源设置已变化，请刷新后重试")
        # Log initial/change/recovery/manual results; repeated identical
        # failures cannot fill the logs on every message or polling cycle.
        if manual or not same or now-last_log>=600:
            db.log("archive",f"{source_log_label(current)} · 采集检查异常：{detail} · 自动检查约 {max(1,int(due-now))} 秒后","warning")
            self.archive_failures[chat]["last_log"]=now
        return self._archive_result("error",detail,retry_after=max(1,int(due-now)))
    def _commit_archive_checks(self,pending,*,replayable=True):
        if not pending:return
        with db.conn(replayable=replayable) as c:
            c.executemany("UPDATE sources SET last_checked_at=MAX(last_checked_at,?) WHERE chat=? AND enabled=1 AND archive_started_at=? AND last_error=''",pending)
        pending.clear()
    async def _check_archive_source(self,src,manual=False,pending_checks=None):
        """Permission/connectivity check only; never request chat history."""
        chat=src["chat"];generation=src["archive_started_at"]
        current=self._current_archive_source(src)
        if not current or not generation:return self._archive_result("busy","来源已暂停或设置变化，请刷新")
        failure=self.archive_failures.get(chat,{})
        if failure and failure.get("generation")!=generation:
            self.archive_retry.pop(chat,None);self.archive_failures.pop(chat,None)
        now=time.monotonic()
        if now<self.archive_flood_until:return self._archive_result("waiting","Telegram 正在限流，请等待后再重试",retry_after=max(1,int(self.archive_flood_until-now)))
        if not manual and now<self.archive_retry.get(chat,0):
            return self._archive_result("waiting","等待自动检查",retry_after=max(1,int(self.archive_retry[chat]-now)))
        recovering=bool(current["last_error"])
        if manual or recovering:db.log("archive",f"{source_log_label(current)} · {'手动连接检查开始' if manual else '自动检查开始'}")
        cli=None;transport=None
        try:
            cli=self.require_user();started=time.monotonic();transport=self._archive_transport_token(cli)
            ent=await asyncio.wait_for(cli.get_entity(peer_ref(chat)),20)
            if self.user is not cli or self.user_status!="已连接" or self._archive_transport_token(cli)!=transport:
                return self._archive_result("busy","账号连接已变化，请重新检查")
            problem=archive_access_reason(ent)
            if problem:raise ArchiveSourceAccessError(problem)
            current=self._current_archive_source(src)
            if not current:return self._archive_result("busy","来源设置已变化，请刷新后重试")
            observed=self.archive_failures.get(chat,{})
            if observed.get("at",0)>started and archive_source_blocked(current):
                return self._archive_result("error",current["last_error"],retry_after=max(1,int(self.archive_retry.get(chat,time.monotonic())-time.monotonic())))
            checked_at=db.utcnow()
            try:
                age=(datetime.fromisoformat(checked_at)-datetime.fromisoformat(current["last_checked_at"])).total_seconds()
                due=age<0 or age>=300
            except (ValueError,TypeError):due=True
            detail="来源已恢复，仅采集后续实时新消息" if recovering else "来源检查正常，仅采集实时新消息"
            if pending_checks is not None and not (manual or recovering or current["last_error"]) and due:
                pending_checks.append((checked_at,chat,generation))
            elif manual or recovering or current["last_error"] or due:
                # Checking a source never reads missed messages. Manual and
                # error-recovery state/logs remain FULL; ordinary health is
                # replayable/derived metadata.
                with db.conn(replayable=not (manual or recovering or current["last_error"]),barrier=manual or recovering) as c:
                    if not c.execute("UPDATE sources SET last_error='',last_checked_at=? WHERE chat=? AND enabled=1 AND archive_started_at=?",(checked_at,chat,generation)).rowcount:
                        return self._archive_result("busy","来源设置已变化，请刷新后重试")
                    if manual or recovering:db.log("archive",f"{source_log_label(current)} · {detail}",connection=c)
            self.archive_checked[chat]=(generation,checked_at)
            self.archive_verified[chat]=(generation,transport,time.monotonic())
            self.archive_retry.pop(chat,None);self.archive_failures.pop(chat,None)
            return self._archive_result("recovered",detail)
        except asyncio.CancelledError:raise
        except Exception as ex:
            if cli is not None and (self.user is not cli or self.user_status!="已连接" or self._archive_transport_token(cli)!=transport):
                return self._archive_result("busy","账号连接已变化，请重新检查")
            return self._archive_failure(src,ex,manual)
    async def retry_archive_source(self,chat):
        self.require_user()
        rows=db.rows("SELECT * FROM sources WHERE chat=?",(str(chat),))
        if not rows:raise UserError("来源不存在")
        src=rows[0]
        if not src["enabled"] or not src["archive_started_at"]:raise UserError("请先开启来源的实时归档")
        now=time.monotonic()
        if now<self.archive_flood_until:return self._archive_result("waiting","Telegram 正在限流，请等待后再重试",retry_after=max(1,int(self.archive_flood_until-now)))
        previous=self.archive_manual_at.get(src["chat"],{})
        if previous.get("generation")==src["archive_started_at"] and now-previous.get("at",0)<10:
            return self._archive_result("waiting","请等待本次修复检查冷却",retry_after=max(1,int(10-(now-previous["at"]))))
        if self.archive_health_lock.locked():return self._archive_result("busy","正在检查其他来源，请稍后重试")
        async with self.archive_health_lock:
            self.archive_manual_at[src["chat"]]={"generation":src["archive_started_at"],"at":now}
            return await self._check_archive_source(src,manual=True)
    def _archive_health_due(self,src,now=None):
        now=time.monotonic() if now is None else now
        if now<self.archive_flood_until:return False
        chat=src["chat"];generation=src["archive_started_at"]
        if not generation:return False
        failure=self.archive_failures.get(chat,{})
        if failure.get("generation")==generation:
            return now>=self.archive_retry.get(chat,0)
        # A persisted error after restart or newly enabled generation must be
        # checked immediately, not wait for the healthy idle cadence.
        if src["last_error"]:return True
        verified=self.archive_verified.get(chat)
        token=self._archive_transport_token(self.user)
        return not verified or verified[:2]!=(generation,token) or now-verified[2]>=ARCHIVE_HEALTHY_CHECK_SECONDS

    async def _archive_health_tick(self,pending_checks):
        if not self.user or self.user_status!="已连接":return
        active=db.rows("SELECT * FROM sources WHERE enabled=1")
        ids={r["chat"] for r in active}
        for table in (self.archive_retry,self.archive_failures,self.archive_manual_at,self.archive_checked,self.archive_verified):
            for chat in set(table)-ids:table.pop(chat,None)
        for src in active:
            if time.monotonic()<self.archive_flood_until:break
            if not self._archive_health_due(src):continue
            # Auto and manual checks share one serialization lock. Re-check
            # after waiting in case a manual check just completed or changed.
            async with self.archive_health_lock:
                current=self._current_archive_source(src)
                if self.user and self.user_status=="已连接" and current and self._archive_health_due(current):
                    await self._check_archive_source(current,pending_checks=pending_checks)

    async def archive_health_loop(self):
        pending_checks=[];next_commit=0
        while True:
            interval=ARCHIVE_HEALTH_POLL_SECONDS
            try:
                if self.user and self.user_status=="已连接":
                    await self._archive_health_tick(pending_checks)
                    now=time.monotonic()
                    if now>=next_commit or len(pending_checks)>=100:
                        self._commit_archive_checks(pending_checks)
                        next_commit=now+180
                elif pending_checks:
                    self._commit_archive_checks(pending_checks,replayable=False)
            except asyncio.CancelledError:
                try:self._commit_archive_checks(pending_checks,replayable=False)
                except Exception:pass # committed messages survive; replay old checkpoint
                raise
            except Exception as ex:db.log("archive","实时采集巡检异常："+diagnostic_reason(ex)+"（"+diagnostic_type(ex)+"）","warning")
            try:
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                try:self._commit_archive_checks(pending_checks,replayable=False)
                except Exception:pass # committed messages survive; replay old checkpoint
                raise
    async def on_user(self,event):
        if self.user_status!="已连接":return
        started_at=time.monotonic();cfg=db.settings();msg=event.message;chat=str(event.chat_id)
        src=db.rows("SELECT * FROM sources WHERE chat=? AND enabled=1",(chat,))
        problem=archive_access_reason(event.chat)
        if problem:
            if src:
                current=src[0]
                # Avoid resetting backoff/logging on every protected event.
                if not str(current["last_error"]).startswith(problem):
                    self._archive_failure(current,ArchiveSourceAccessError(problem),from_event=True)
            return
        if restricted(msg,event.chat) or (src and archive_source_blocked(src[0])):return
        # Apply the connection fence to archival intake only. Forwarding
        # continues under its pre-existing event handling and protection.
        if src and self._archive_live_event(event) and (not src[0]["keyword"] or src[0]["keyword"].lower() in (msg.raw_text or "").lower()):
            try:
                await self.record(msg,chat,src[0]["title"],require_enabled=True,generation=src[0]["archive_started_at"],ingest_method="event",entity=event.chat,started_at=started_at,replayable=True)
            except asyncio.CancelledError:raise
            except Exception as ex:
                self._archive_failure(src[0],ex,from_event=True)

        # Outbound messages belong in the archive, but must never trigger relay rules.
        if getattr(msg,"out",False):return
        if cfg["forward_enabled"]:
            for r in db.rows("SELECT * FROM rules WHERE source=? AND enabled=1",(chat,)):
                try:
                    # A preceding rule may have awaited Telegram while another
                    # configuration was edited, paused or deleted.
                    current=db.rows("SELECT * FROM rules WHERE id=? AND enabled=1",(r["id"],))
                    if not current or current[0]!=r or not db.settings()["forward_enabled"]:continue
                    body=msg.raw_text or ""
                    if not regex_match(r["include"],body) or (r["exclude"] and regex_match(r["exclude"],body)):continue
                    key=f'fwd:{r["id"]}:{chat}:{msg.id}'
                    if not db.reserve(key,"forward"):continue
                    try:log_maintenance.dispatch_snapshot(key,"forward",task_id=r["id"],name=r["name"],source=r["source"],source_title=r.get("source_title",""),target=r["target"],target_title=r.get("target_title",""))
                    except Exception:db.log("forward","转发执行快照保存失败","warning")
                    label=automation_log_label("forward",r)
                    db.log("forward",label+" · 开始执行")
                    try:
                        dest=await self.user.get_entity(peer_ref(r["target"]))
                        if utils.get_peer_id(dest)==event.chat_id:raise UserError("来源与目标相同")
                        if r["prefix"]:
                            # Prefix mode copies text instead of Telegram native
                            # forwarding; check fresh source metadata so a cached
                            # entity cannot bypass a newly enabled protection.
                            source=await asyncio.wait_for(self.user.get_entity(peer_ref(chat)),20)
                            problem=archive_access_reason(source)
                            if problem:raise ArchiveSourceAccessError(problem)
                            if restricted(msg,source):raise UserError("消息或附件不可保存，请重新提交")
                            links=[getattr(b,"url","") for row in (msg.buttons or []) for b in row if getattr(b,"url",None)]
                            await self.user.send_message(dest,(r["prefix"]+"\n"+body+"\n"+"\n".join(links)).strip(),link_preview=False)
                        else:await self.user.forward_messages(dest,msg)
                        db.finish(key,"sent");db.log("forward",label+" · 转发完成")
                    except Exception as e:
                        db.finish(key,"uncertain",diagnostic_reason(e)+"（"+diagnostic_type(e)+"）");db.log("forward",label+" · 转发未确认："+diagnostic_reason(e)+"（"+diagnostic_type(e)+"）","warning")
                except Exception as e:db.log("forward",automation_log_label("forward",r)+" · 规则异常："+diagnostic_reason(e)+"（"+diagnostic_type(e)+"）","warning")
    async def on_edit(self,event):
        if self.user_status!="已连接":return
        chat=str(event.chat_id)
        src=db.rows("SELECT title,archive_started_at,last_error FROM sources WHERE chat=? AND enabled=1",(chat,))
        if src and not archive_source_blocked(src[0]) and not archive_access_reason(event.chat) and archive_store.has_live(chat,event.id) and not restricted(event.message,event.chat):
            await self.record(event.message,chat,src[0]["title"],require_enabled=True,generation=src[0]["archive_started_at"],ingest_method="edit",entity=event.chat,replayable=True)
    async def on_deleted(self,event):
        if self.user_status!="已连接":return
        if event.chat_id:
            for mid in event.deleted_ids:archive_store.delete_live_message(event.chat_id,mid,replayable=True)
    async def backfill(self,task,progress=None):
        cli=self.require_user()
        chat,start,end,limit=task["chat"],task["start"],task["end"],task["scan_limit"]
        ent=await cli.get_entity(peer_ref(chat))
        problem=archive_access_reason(ent)
        if problem:raise ArchiveSourceAccessError(problem)
        tz=archive_store.zone()
        begin=datetime.fromisoformat(start+"T00:00:00").replace(tzinfo=tz).astimezone(timezone.utc)
        stop=(datetime.fromisoformat(end+"T00:00:00").replace(tzinfo=tz)+timedelta(days=1)).astimezone(timezone.utc)
        result=dict(archive_store.STAT_DEFAULT);reached_begin=False;fetched=0
        async for msg in cli.iter_messages(ent,limit=limit,offset_date=stop):
            fetched+=1
            stamp=msg.date.replace(tzinfo=timezone.utc) if msg.date.tzinfo is None else msg.date.astimezone(timezone.utc)
            if stamp<begin:reached_begin=True;break
            if stamp>=stop:continue
            result["scanned"]+=1
            if restricted(msg,ent):result["skipped_restricted"]+=1
            elif task["keyword"] and task["keyword"].lower() not in (msg.raw_text or "").lower():result["skipped_keyword"]+=1
            else:
                fresh=await self.record(msg,chat,task["title"],scope="history",batch=task["id"],entity=ent)
                if fresh is not None:
                    result["count"]+=1;result["new" if fresh else "existing"]+=1
            if progress:progress(dict(result))
        result["limit_reached"]=fetched>=limit and not reached_begin
        if result["scanned"]==0:
            try:
                async for msg in cli.iter_messages(ent,limit=1):
                    if not restricted(msg,ent) and msg.date:result["latest_date"]=msg.date.isoformat()
                    break
            except Exception:pass
        if progress:progress(dict(result))
        return result
    def allowed(self,event):
        cfg=db.settings()
        return bool(self.bot_status=="已连接" and event.is_private and event.sender_id in cfg["allowed_ids"] and cfg["bot_enabled"])
    async def _bot_ai_question(self,event,question,*,clear=False,binding=None):
        from app import ai_service,ai_store
        import sys
        subject=str(event.sender_id);actor=ai_store.actor(db.WORKSPACE_ID,"bot_ai",subject)
        if not actor:
            await event.reply("此工作空间未启用机器人 AI。",parse_mode=None,link_preview=False);return
        mid=getattr(event,"id",None) or getattr(event.message,"id",None)
        ref=(binding[3],mid) if binding is not None and self.bot_menu.binding(event)==binding and type(mid) is int and mid>0 else None
        if ref:
            # Durable linked-owner replay rejection happens in ai_service
            # before on_started. Also suppress duplicate non-owner updates
            # and concurrent duplicate delivery within this bounded process.
            now=time.monotonic();key=(binding[0],binding[1],binding[3],mid)
            for k,stamp in list(self.bot_ai_seen.items()):
                if stamp<now-3600:self.bot_ai_seen.pop(k,None)
            if key in self.bot_ai_seen:return
            self.bot_ai_seen[key]=now
            while len(self.bot_ai_seen)>1024:self.bot_ai_seen.pop(next(iter(self.bot_ai_seen)))
        cli=getattr(event,"client",None);status_mid=None;status_task=None;replayed=False;feedback_stop=asyncio.Event();typing=None
        def valid():
            try:
                current=ai_store.actor(db.WORKSPACE_ID,"bot_ai",subject)
                return self.allowed(event) and current and current["revision"]==actor["revision"] and (binding is None or self.bot_menu.binding(event)==binding)
            except Exception:return False
        async def delete_status(*,retry=False):
            nonlocal status_mid
            if status_mid is None or binding is None:return False
            old=status_mid;status_mid=None
            return await self.bot_menu._delete_temp(binding,[old],retry=retry)
        async def stop_feedback():
            # Let an already-sent progress edit settle before the final edit;
            # simply cancelling an in-flight Telegram RPC can race its update.
            feedback_stop.set()
            if status_task is not None:await asyncio.gather(status_task,return_exceptions=True)

        async def progress_feedback(rid):
            stages={"正在处理":"正在查询…","读取本地归档":"正在读取本地归档…",
                    "分批总结中":"正在分批总结…","合并总结中":"正在合并总结…",
                    "正在执行明确请求":"正在执行明确请求…","查询当前工作空间任务":"正在查询工作空间任务…",
                    "识别查询范围":"正在识别查询范围…","等待模型响应":"正在整理回答…",
                    "执行工具查询":"正在查询资料…","工具查询完成":"正在整理查询结果…","整理已有结果":"正在整理已有结果…"}
            last="正在查询…"
            while status_mid is not None and not feedback_stop.is_set():
                try:await asyncio.wait_for(feedback_stop.wait(),2);return
                except asyncio.TimeoutError:pass
                if not valid() or feedback_stop.is_set():return
                state=ai_service.progress(db.WORKSPACE_ID,"bot_ai",subject,rid)
                if not state.get("active"):continue
                text=stages.get(state.get("stage"),"正在查询…")
                done,total=state.get("processed"),state.get("total")
                if type(done) is int and type(total) is int and total>0 and 0<=done<=total:
                    text+="\n已处理 "+str(done)+"/"+str(total)+" 条"
                if text==last:continue
                try:
                    await asyncio.wait_for(cli.edit_message(event.sender_id,status_mid,text,parse_mode=None,link_preview=False),5)
                except errors.MessageNotModifiedError:pass
                except Exception:return # final delivery still tries the same message
                last=text

        async def started(rid):
            nonlocal status_mid,status_task,typing
            if not ref or not valid() or status_mid is not None:return
            try:
                sent=await asyncio.wait_for(event.reply("正在查询…",parse_mode=None,link_preview=False),5)
                sent_id=getattr(sent,"id",None)
                if type(sent_id) is not int or sent_id<=0:return
                status_mid=sent_id
                if not valid():
                    await delete_status(retry=True);return
                if callable(getattr(cli,"edit_message",None)):
                    status_task=asyncio.create_task(progress_feedback(rid))
            except Exception:pass # feedback failure is not a failed AI operation
            # Optional native typing is best effort and starts only after
            # the visible query status has been attempted, never before it.
            if valid() and callable(getattr(cli,"action",None)):
                try:
                    typing=cli.action(event.sender_id,"typing")
                    await asyncio.wait_for(typing.__aenter__(),2)
                except Exception:typing=None

        try:
            if clear:
                ai_service.reset(db.WORKSPACE_ID,"bot_ai",subject,db);answer="已清空 AI 会话。"
            else:
                async def query():
                    return await ai_service.ask(sys.modules[__package__+".web"],"bot_ai",subject,question,
                                                request_id=("telegram_"+hashlib.sha256(f"{db.WORKSPACE_ID}|{subject}|{ref[0]}|{ref[1]}".encode()).hexdigest()[:48] if ref else secrets.token_hex(16)),telegram_ref=ref,on_started=started)
                try:result=await query()
                finally:
                    if typing is not None:
                        try:await asyncio.wait_for(typing.__aexit__(None,None,None),2)
                        except Exception:pass
                replayed=bool(result.get("replayed"))
                answer=str(result.get("answer") or "AI 未返回可展示内容。")
                if result.get("history_saved") is False:answer+="\n（本次答复已返回，但网页历史保存失败。）"
        except asyncio.CancelledError:
            await stop_feedback()
            await delete_status(retry=True)
            raise
        except ai_service.AIError as e:answer=str(e)
        except Exception:answer="AI 问答未完成，请检查配置。"
        finally:await stop_feedback()
        if replayed or not valid():
            await delete_status(retry=True);return
        # 1800 code points also fit Telegram's UTF-16 length for emoji.
        visible=answer[:20000];start=0
        if status_mid is not None:
            try:
                await asyncio.wait_for(cli.edit_message(event.sender_id,status_mid,visible[:1800],parse_mode=None,link_preview=False),5)
                start=1800;status_mid=None
            except errors.MessageNotModifiedError:
                start=1800;status_mid=None
            except asyncio.CancelledError:
                await delete_status();raise
            except Exception as exc:
                # A definitive Telegram RPC rejection did not publish the
                # answer. For an ambiguous transport failure, delete the
                # status first; without that acknowledgement a duplicate
                # actual answer cannot be ruled out, so never blindly resend.
                missing=False;confirmed=False
                if valid() and callable(getattr(cli,"get_messages",None)):
                    try:
                        existing=await asyncio.wait_for(cli.get_messages(event.sender_id,ids=status_mid),2)
                        if existing is None:missing=True
                        elif getattr(existing,"id",None)==status_mid and (getattr(existing,"out",False) or str(getattr(existing,"sender_id",""))==binding[3]):
                            confirmed=(getattr(existing,"raw_text",None)==visible[:1800])
                    except Exception:pass
                if confirmed:
                    start=1800;status_mid=None
                else:
                    if missing:status_mid=None;removed=True
                    else:removed=await delete_status()
                    if not removed and not isinstance(exc,errors.RPCError):return
        for pos in range(start,len(visible),1800):
            if not valid():return
            await event.reply(visible[pos:pos+1800],parse_mode=None,link_preview=False)
        if len(answer)>len(visible) and valid():await event.reply("内容较长，以上未完全展示。可在网页查看或继续查询。",parse_mode=None,link_preview=False)

    async def on_bot(self,event):
        if not self.allowed(event) or event.grouped_id:return
        if restricted(event.message):return
        if not download_kinds(event.message):
            text=(event.raw_text or "").strip()
            forwarded=bool(getattr(event.message,"fwd_from",None))
            explicit=None if forwarded else re.match(r"^/ai(?:@([A-Za-z0-9_]+))?(?:\s+(.*))?$",text,re.S)
            if explicit and (not explicit[1] or explicit[1].lower()==str((self.bot_identity or {}).get("username","")).lower()):
                binding=self.bot_menu.binding(event)
                if binding is None and (self.bot is not None or getattr(event,"client",None) is not None):return
                question=(explicit[2] or "").strip()
                if not question:
                    if binding:
                        await self.bot_menu.ai_intro(event,binding,command=True)
                    else:await event.reply("使用 /ai 问题 发起问答；/ai clear 清空会话。",parse_mode=None,link_preview=False)
                    return
                if binding:await self.bot_menu.cancel_ai(binding)
                # Preserve the literal current user text. The old /ai send
                # prefix must never upgrade a model's tool authorization.
                await self._bot_ai_question(event,question,clear=question=="clear",binding=binding);return
            if not forwarded and await self.bot_menu.handle_message(event):return
            links=link_tasks.extract_links(event.raw_text or "")
            links=list(dict.fromkeys(links+[x.url for x in (getattr(event.message,"entities",None) or []) if isinstance(x,types.MessageEntityTextUrl) and isinstance(x.url,str)]))
            # Only the exact one-time ForceReply consumes an AI wait.
            # Forwarded content and bare download links keep existing behavior.
            remainder=text
            for link in links:remainder=remainder.replace(link,"")
            bare=bool(forwarded or (links and not remainder.strip()))
            if not bare:
                pending=self.bot_menu.take_ai_question(event)
                if pending is not None:
                    question,binding,ids=pending
                    await self.bot_menu._delete_temp(binding,ids)
                    if self.bot_menu.binding(event)==binding:
                        await self._bot_ai_question(event,question,binding=binding)
                    return
            if not links:return
            origin=self.bot_menu.binding(event)
            if origin is None:return
            if len(links)>1:
                await event.reply("请一次发送一个下载链接。",parse_mode=None);return
            try:
                v=await self.inspect_download(links[0],via="机器人")
                if self.bot_menu.binding(event)!=origin:return
                items=[(v.get("peer",""),v.get("mid",0),x["kind"],x["name"],x["size"]) for x in v["items"]]
                await self.make_batch(event.sender_id,items,"user",external=v if v.get("external") else None)
            except Exception as e:
                if self.bot_menu.binding(event)==origin:await event.reply("无法读取链接："+(str(e) if isinstance(e,UserError) else type(e).__name__),parse_mode=None,link_preview=False)
            return
        if self.bot_menu.binding(event):await self.bot_batch(event.sender_id,[event.message])
    async def on_album(self,event):
        if self.bot_menu.binding(event):await self.bot_batch(event.sender_id,event.messages)
    async def bot_batch(self,owner,msgs):
        items=[]
        for m in msgs:
            if restricted(m):continue
            categories=download_kinds(m)
            if categories:self.cache[(str(owner),m.id)]=m
            for k in categories:
                name,size=meta(m,k);items.append((str(owner),m.id,k,name,size))
        await self.make_batch(owner,items,"bot")
    async def make_batch(self,owner,items,account,external=None):
        items=[i for i in items if i[2] in KINDS]
        if not items:return
        now=time.time()
        for key,b in list(self.batches.items()):
            if now-b["time"]>3600:self.batches.pop(key,None)
        if len(self.cache)>1000:self.cache.clear()
        binding=self.bot_menu.owner_binding(owner)
        if binding is None:return
        bid=secrets.token_hex(8);self.batches[bid]={"owner":owner,"binding":binding,"message":None,"items":items,"account":account,"mask":MASK[items[0][2]] if len(items)==1 else 0,"time":now,"external":external}
        text,buttons=self.batch_ui(bid)
        try:
            sent=await self.bot.send_message(owner,text,buttons=buttons,parse_mode=None,link_preview=False)
            mid=getattr(sent,"id",None)
            if mid:self.batches[bid]["message"]=mid
            else:self.batches.pop(bid,None)
        except BaseException:
            self.batches.pop(bid,None);raise
    def batch_ui(self,bid):
        b=self.batches[bid];items=[x for x in b["items"] if x[2] in KINDS]
        if len(items)==1:
            _,_,k,name,size=items[0]
            text=f"{ICONS[k]} {LABELS[k]}下载\n{name}\n{size_label(size)}"
            return text,[[Button.inline("下载",f"{bid}:go"),Button.inline("取消",f"{bid}:cancel")]]
        counts={k:sum(x[2]==k for x in items) for k in KINDS}
        selected=sum(counts[k] for k in MASK if b["mask"]&MASK[k])
        text=f"📥 选择下载内容\n共 {len(items)} 项 · 已选 {selected} 项"
        choices=[Button.inline(("✅ " if b["mask"]&v else "○ ")+f"{ICONS[k]} {LABELS[k]} ({counts[k]})",f"{bid}:{k}") for k,v in MASK.items() if counts[k]]
        buttons=[choices[i:i+2] for i in range(0,len(choices),2)]
        buttons += [[Button.inline("全选",f"{bid}:all"),Button.inline("下载",f"{bid}:go"),Button.inline("取消",f"{bid}:cancel")]]
        return text,buttons
    async def on_callback(self,event):
        if not self.allowed(event):return
        if event.data.startswith(b"bm:"):
            await self.bot_menu.callback(event);return
        try:bid,action=event.data.decode().split(":",1)
        except ValueError:return
        b=self.batches.get(bid)
        binding=self.bot_menu.binding(event)
        if not b or binding is None or b.get("binding")!=binding or b.get("message")!=getattr(event,"message_id",None) or time.time()-b["time"]>3600:await event.answer("选择已过期，请重新发送",alert=True);return
        if action=="cancel":self.batches.pop(bid);await event.edit("已取消。");return
        if action=="go":
            selected=[i for i in b["items"] if i[2] in MASK and b["mask"]&MASK[i[2]]]
            if not selected:await event.answer("请先选择类型",alert=True);return
            self.batches.pop(bid,None)
            try:
                if b.get("external"):await self.queue_preview(b["external"],{i[2] for i in selected},owner=event.sender_id)
                else:
                    for p,mid,k,name,size in selected:
                        j=db.enqueue(b["account"],p,mid,k,name,size);download_queue.job_log_submission(j,"机器人")
            except Exception:
                await event.edit("未确认全部加入队列，请先检查下载任务，再重新提交。",parse_mode=None);return
            await event.edit(f"✅ 已加入下载队列（{len(selected)} 项）",parse_mode=None);return
        if len(b["items"])==1:return
        if action=="all":b["mask"]=sum(MASK[k] for k in {i[2] for i in b["items"]})
        elif action in MASK:b["mask"]^=MASK[action]
        else:return
        text,buttons=self.batch_ui(bid);await event.edit(text,buttons=buttons,parse_mode=None);await event.answer()
    async def download_loop(self):
        while True:
            try:
                if not registry.writes_allowed(db.WORKSPACE_ID):
                    await asyncio.sleep(1);continue
                jobs=db.rows("SELECT * FROM jobs WHERE status='queued' ORDER BY created LIMIT 20")
                for j in jobs:
                    cli=self.user if j["account"]=="user" and self.user_status=="已连接" else self.bot if j["account"]=="bot" and self.bot_status=="已连接" else None
                    if cli is None and j["account"]!="link":continue
                    if db.write("UPDATE jobs SET status='running',attempts=attempts+1,updated=? WHERE id=? AND status='queued'",(db.utcnow(),j["id"]))!=1:continue
                    self.busy=j["id"]
                    label=download_log_label(j);started=time.monotonic()
                    try:
                        db.log("download",label+f" · 第 {j['attempts']+1} 次下载 · 已有 "+download_queue.file_size(j["bytes"])+" / "+download_queue.file_size(j["total"],True))
                        if j["account"]=="link":await link_tasks.run_http(self,j)
                        else:await self.run_job(j,cli)
                        result=db.rows("SELECT * FROM jobs WHERE id=?",(j["id"],))
                        if result:
                            state=result[0];label=download_log_label(state)
                            if state["status"]=="complete":
                                db.log("download",label+" · 下载完成 · 大小 "+download_queue.file_size(state["bytes"])+" · 保存到 "+diagnostic_label(state["path"],200)+f" · 耗时 {time.monotonic()-started:.2f} 秒 · 文件校验通过")
                            elif state["status"]=="failed":
                                db.log("download",label+" · 下载失败 · 已下载 "+download_queue.file_size(state["bytes"])+" / "+download_queue.file_size(state["total"],True)+" · "+safe_stored_diagnostic(state["error"])+f" · 耗时 {time.monotonic()-started:.2f} 秒","warning")
                            elif state["status"] in ("paused","cancelled","queued"):
                                db.log("download",label+" · "+download_queue.STATUS_LABELS.get(state["status"],"已停止")+" · 已保存 "+download_queue.file_size(state["bytes"])+" / "+download_queue.file_size(state["total"],True))
                    except asyncio.CancelledError:raise
                    except Exception as ex:
                        state=db.rows("SELECT status FROM jobs WHERE id=?",(j["id"],))
                        if state and state[0]["status"] in ("running","finalizing"):
                            db.set_job(j["id"],status="failed",error=diagnostic_type(ex))
                        db.log("download",label+" · 下载执行异常："+diagnostic_reason(ex)+"（"+diagnostic_type(ex)+"）","warning")
                    finally:self.busy=None
                    break
            except asyncio.CancelledError:raise
            except Exception as e:db.log("download","队列异常："+type(e).__name__,"warning")
            await asyncio.sleep(1)
    async def run_job(self,j,cli):
        jid=j["id"];kind=j["kind"]
        try:
            if kind not in LEGACY_KINDS:raise UserError("未知下载类型")
            ent=await cli.get_entity(peer_ref(j["peer"]))
            msg=self.cache.get((j["peer"],j["mid"])) if j["account"]=="bot" else None
            if not msg:msg=await cli.get_messages(ent,ids=j["mid"])
            if not msg or msg.id!=j["mid"] or restricted(msg,ent) or kind not in (kinds(msg) if kind=="texts" else download_kinds(msg)):raise UserError("消息或附件不可保存，请重新提交")
            name,total=meta(msg,kind);folder=db.ensure_download_kind(kind)
            if folder.resolve()!=folder or not folder.is_dir():raise UserError("目标目录无效")
            with SecurePart(folder,jid) as secure:
                f=secure.file;size_now=secure.check().st_size
                if total and shutil.disk_usage(folder).free<max(0,total-size_now)+64*1024**2:raise UserError("磁盘剩余空间不足")
                db.set_job(jid,name=name,total=total,error="")
                def active():
                    status=db.rows("SELECT status FROM jobs WHERE id=?",(jid,))[0]["status"]
                    if status!="running":raise Paused()
                active()
                if kind=="texts":
                    content=f"时间：{msg.date.isoformat()}\n来源：{j['peer']} / {msg.id}\n\n{msg.raw_text or ''}\n"
                    f.seek(0);f.truncate(0);f.write(content.encode("utf-8"))
                elif kind=="photos" or total<=0:
                    f.seek(0);f.truncate(0)
                    def prog(done,size):
                        active()
                        if shutil.disk_usage(folder).free<64*1024**2:raise UserError("磁盘剩余空间不足")
                        db.set_job(jid,bytes=done,total=size)
                    # Pass the validated open file, never a path Telethon can
                    # reopen with a truncating mode after a symlink swap.
                    await cli.download_media(msg,file=f,progress_callback=prog)
                else:
                    block=512*1024;offset=(size_now//block)*block
                    if offset>total:offset=0
                    f.truncate(offset);f.seek(offset);done=offset
                    async for chunk in cli.iter_download(msg.media,offset=offset,request_size=block,file_size=total):
                        active()
                        if shutil.disk_usage(folder).free<len(chunk)+64*1024**2:raise UserError("磁盘剩余空间不足")
                        f.write(chunk);done+=len(chunk)
                        if done>total:raise UserError("下载大小不匹配")
                        db.set_job(jid,bytes=done,total=total)
                active()
                f.flush()
                if kind!="texts" and total and secure.check().st_size!=total:raise UserError("下载不完整，可重试")
                async def fd_worker(fn,*args):
                    # Cancellation must not close/reuse FDs while the worker
                    # thread is still hashing or publishing the same inode.
                    worker=asyncio.create_task(asyncio.to_thread(fn,*args))
                    try:return await asyncio.shield(worker)
                    except asyncio.CancelledError:
                        await asyncio.gather(worker,return_exceptions=True)
                        raise
                size,sha=await fd_worker(secure.verify)
                if db.write("UPDATE jobs SET status='finalizing',updated=? WHERE id=? AND status='running'",(db.utcnow(),jid))!=1:raise Paused()
                dest=await fd_worker(secure.publish,name,size,sha)
            db.set_job(jid,status="complete",bytes=size,total=size,path=str(dest.relative_to(db.DOWNLOADS)),sha256=sha)
            if j["account"]=="bot" and self.bot_status=="已连接":
                try:await self.bot.send_message(int(j["peer"]),f"✅ 下载完成\n{dest.name}\n大小：{size_label(size)}\n位置：{download_queue.display_path(str(dest.relative_to(db.DOWNLOADS)))}",parse_mode=None,link_preview=False)
                except Exception:pass
        except Paused:pass
        except asyncio.CancelledError:raise
        except Exception as e:
            detail=str(e) if isinstance(e,(UserError,PartError)) else type(e).__name__
            if isinstance(e,errors.FloodWaitError):detail=f"Telegram 限流，至少等待 {e.seconds} 秒再重试"
            if db.rows("SELECT status FROM jobs WHERE id=?",(jid,))[0]["status"] in ("running","finalizing"):db.set_job(jid,status="failed",error=detail)
            # Shared download_loop publishes the detailed terminal-state log.
    async def schedule_loop(self):
        while True:
            try:
                cfg=db.settings()
                now=datetime.now(ZoneInfo(cfg["timezone"])).replace(second=0,microsecond=0)
                minute=now.isoformat()
                if cfg["schedule_enabled"] and self.user_status=="已连接" and self.last_minute!=minute:
                    self.last_minute=minute
                    for row in db.rows("SELECT * FROM schedules WHERE enabled=1"):
                        try:automation_store.validate_cron(row["cron"])
                        except ValueError:
                            if self.invalid_schedule_warned.get(row["id"])!=row["cron"]:
                                self.invalid_schedule_warned[row["id"]]=row["cron"];db.log("schedule",automation_log_label("schedule",row)+" · 任务计划不符合五分钟间隔或 Cron 格式，已跳过执行","warning")
                            continue
                        self.invalid_schedule_warned.pop(row["id"],None)
                        if not croniter.match(row["cron"],now):continue
                        current=db.rows("SELECT * FROM schedules WHERE id=? AND enabled=1",(row["id"],))
                        if not current or current[0]!=row or not db.settings()["schedule_enabled"]:continue
                        key=f'sched:{row["id"]}:{minute}'
                        if not db.reserve(key,"schedule"):continue
                        try:log_maintenance.dispatch_snapshot(key,"schedule",task_id=row["id"],name=row["name"],target=row["target"],target_title=row.get("target_title",""))
                        except Exception:db.log("schedule","定时任务执行快照保存失败","warning")
                        label=automation_log_label("schedule",row)
                        db.log("schedule",label+" · 开始执行")
                        try:
                            await self.user.send_message(peer_ref(row["target"]),row["message"],link_preview=False)
                            db.finish(key,"sent");db.log("schedule",label+" · 定时任务发送成功")
                        except Exception as e:db.finish(key,"uncertain",diagnostic_reason(e)+"（"+diagnostic_type(e)+"）");db.log("schedule",label+" · 发送结果未确认："+diagnostic_reason(e)+"（"+diagnostic_type(e)+"）","warning")

            except asyncio.CancelledError:raise
            except Exception as e:db.log("schedule","调度异常："+diagnostic_reason(e)+"（"+diagnostic_type(e)+"）","warning")
            await asyncio.sleep(10)
