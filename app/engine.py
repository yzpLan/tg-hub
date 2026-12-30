import asyncio, base64, hashlib, io, json, os, re, secrets, shutil, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
import qrcode
import regex as safe_regex
from croniter import croniter
from telethon import TelegramClient, events, Button, types, utils, errors
from . import db

KINDS={"files","photos","videos","audios","texts"}
LABELS={"files":"文件","photos":"图片","videos":"视频","audios":"音频","texts":"文字"}
MASK={k:1<<i for i,k in enumerate(["files","photos","videos","audios","texts"])}
class UserError(Exception):pass
class Paused(Exception):pass

def peer_ref(v):
    v=str(v).strip()
    if re.fullmatch(r"-?[1-9]\d{0,18}",v):return int(v)
    if re.fullmatch(r"@?[A-Za-z][A-Za-z0-9_]{3,31}",v):return v.lstrip("@")
    raise UserError("会话 ID 或用户名格式不正确")

def parse_link(url):
    u=urlsplit(url)
    if u.scheme!="https" or u.netloc.lower()!="t.me" or u.query not in ("","single") or u.fragment:raise UserError("请填写准确的 Telegram 消息链接")
    p=u.path.strip("/").split("/")
    if len(p)==2:peer=peer_ref(p[0]);s=p[1]
    elif len(p)==3 and p[0]=="c" and p[1].isdigit():peer=int("-100"+p[1]);s=p[2]
    else:raise UserError("不支持的消息链接格式")
    if not s.isdigit() or not 0<int(s)<=2147483647:raise UserError("消息编号无效")
    return peer,int(s)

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

class Engine:
    def __init__(self):
        self.user=None;self.bot=None;self.user_key=None;self.bot_key=None
        self.qr=None;self.qr_task=None;self.tasks=[];self.batches={};self.cache={}
        self.user_status="未配置";self.bot_status="未配置";self.lock=asyncio.Lock()
        self.busy=None;self.last_minute=None
    async def start(self):
        self.tasks=[asyncio.create_task(self.manage()),asyncio.create_task(self.download_loop()),asyncio.create_task(self.schedule_loop())]
    async def stop(self):
        for t in self.tasks:t.cancel()
        if self.qr_task:self.qr_task.cancel()
        await asyncio.gather(*self.tasks,return_exceptions=True)
        if self.qr_task:await asyncio.gather(self.qr_task,return_exceptions=True)
        for cli in (self.user,self.bot):
            if cli:await cli.disconnect()
    def state(self):
        return {"user":self.user_status,"bot":self.bot_status,"qr":self.qr,"active_job":self.busy}
    def client(self,name,cfg):
        proxy=None
        if cfg.get("proxy"):
            u=urlsplit(cfg["proxy"])
            if u.scheme not in ("socks5","socks4","http") or not u.hostname or not u.port:raise UserError("代理地址无效")
            proxy=(u.scheme,u.hostname,u.port,True,u.username,u.password)
        return TelegramClient(str(db.DATA/name),int(cfg["api_id"]),cfg["api_hash"],proxy=proxy,timeout=10,connection_retries=2,request_retries=1,flood_sleep_threshold=0,device_model="TG Hub",app_version="0.1.0",sequential_updates=True)
    async def manage(self):
        while True:
            try:
                async with self.lock:
                    cfg=db.settings();common=(cfg["api_id"],cfg["api_hash"],cfg.get("proxy",""))
                    uk=common+(cfg["user_enabled"],);bk=common+(cfg["bot_enabled"],cfg["bot_token"])
                    if self.user_key!=uk:
                        if self.qr_task:self.qr_task.cancel();await asyncio.gather(self.qr_task,return_exceptions=True);self.qr_task=None
                        if self.user:await self.user.disconnect()
                        self.user=None;self.user_key=uk;self.qr=None
                    if self.bot_key!=bk:
                        if self.bot:await self.bot.disconnect()
                        self.bot=None;self.bot_key=bk
                    if cfg["user_enabled"] and cfg["api_id"] and cfg["api_hash"]:
                        if self.user is None:
                            self.user=self.client("user",cfg)
                            self.user.add_event_handler(self.on_user,events.NewMessage(incoming=True))
                            self.user.add_event_handler(self.on_edit,events.MessageEdited())
                            self.user.add_event_handler(self.on_deleted,events.MessageDeleted())
                        if not self.user.is_connected():await asyncio.wait_for(self.user.connect(),20)
                        if await self.user.is_user_authorized():self.user_status="已连接"
                        elif self.user_status not in ("等待扫码","需要两步验证密码"):self.user_status="待登录"
                    else:self.user_status="已关闭" if cfg["api_id"] else "未配置"
                    if cfg["bot_enabled"] and cfg["bot_token"] and cfg["api_id"] and cfg["api_hash"] and cfg["allowed_ids"]:
                        try:
                            if self.bot is None:
                                self.bot=self.client("bot-"+cfg["bot_token"].split(":")[0],cfg)
                                self.bot.add_event_handler(self.on_bot,events.NewMessage(incoming=True))
                                self.bot.add_event_handler(self.on_album,events.Album())
                                self.bot.add_event_handler(self.on_callback,events.CallbackQuery())
                            if not self.bot.is_connected():await asyncio.wait_for(self.bot.start(bot_token=cfg["bot_token"]),25)
                            bot=await self.bot.get_me()
                            if not bot or not bot.bot or str(bot.id)!=cfg["bot_token"].split(":")[0]:raise UserError("Bot 会话不匹配")
                            self.bot_status="已连接"
                        except Exception as e:
                            self.bot_status="连接失败："+type(e).__name__
                            if self.bot:await self.bot.disconnect()
                    else:self.bot_status="已关闭" if cfg["bot_token"] else "未配置"
            except asyncio.CancelledError:raise
            except Exception as e:
                self.user_status="连接异常："+type(e).__name__
            await asyncio.sleep(5)
    def require_user(self):
        if not self.user or self.user_status!="已连接":raise UserError("个人账号尚未连接")
        return self.user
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
            await token.wait(timeout=120);self.user_status="已连接";db.log("account","个人账号已登录")
        except errors.SessionPasswordNeededError:self.user_status="需要两步验证密码"
        except asyncio.TimeoutError:self.user_status="二维码已过期"
        except asyncio.CancelledError:raise
        except Exception as e:self.user_status="登录失败："+type(e).__name__
        finally:self.qr=None
    async def password(self,password):
        if not self.user or self.user_status!="需要两步验证密码":raise UserError("当前没有等待两步验证的登录")
        await self.user.sign_in(password=password);self.user_status="已连接";return self.state()
    async def resolve(self,ref):
        cli=self.require_user()
        ent=await cli.get_entity(peer_ref(ref))
        if getattr(ent,"noforwards",False) or getattr(ent,"left",False) or getattr(ent,"kicked",False):raise UserError("会话受限或未加入")
        return {"chat":str(utils.get_peer_id(ent)),"title":utils.get_display_name(ent)}
    async def dialogs(self):
        cli=self.require_user();result=[]
        async for d in cli.iter_dialogs(limit=300):
            if not getattr(d.entity,"noforwards",False):result.append({"chat":str(d.id),"title":d.name,"group":bool(d.is_group or d.is_channel)})
        return result
    async def inspect(self,url):
        cli=self.require_user();peer,mid=parse_link(url);ent=await cli.get_entity(peer)
        msg=await cli.get_messages(ent,ids=mid)
        if not msg or restricted(msg,ent):raise UserError("消息不可访问或限制保存")
        # Exact message only, not adjacent unrelated messages.
        return {"peer":str(utils.get_peer_id(ent)),"mid":mid,"title":utils.get_display_name(ent),"items":[{"kind":k,"name":meta(msg,k)[0],"size":meta(msg,k)[1]} for k in kinds(msg)]}
    async def record(self,msg,chat,title):
        if restricted(msg):return False
        kindlist=kinds(msg)
        media=next((k for k in kindlist if k!="texts"),"texts")
        name,size=meta(msg,media) if media!="texts" else ("",0)
        sender=getattr(msg,"sender",None)
        s=utils.get_display_name(sender) if sender else str(getattr(msg,"sender_id","") or "")
        stamp=msg.date.replace(tzinfo=timezone.utc) if msg.date.tzinfo is None else msg.date.astimezone(timezone.utc)
        values=(str(chat),msg.id,title,stamp.isoformat(),s,msg.raw_text or "",media,name,size,getattr(msg,"reply_to_msg_id",None))
        with db.conn() as c:
            inserted=c.execute("INSERT OR IGNORE INTO messages(chat,mid,title,date,sender,body,kind,filename,size,reply_id) VALUES(?,?,?,?,?,?,?,?,?,?)",values).rowcount
            if not inserted:
                c.execute("UPDATE messages SET title=?,date=?,sender=?,body=?,kind=?,filename=?,size=?,reply_id=? WHERE chat=? AND mid=?",(*values[2:],values[0],values[1]))
        return bool(inserted)
    async def on_user(self,event):
        cfg=db.settings();msg=event.message;chat=str(event.chat_id)
        if restricted(msg,event.chat):return
        if cfg["archive_enabled"]:
            src=db.rows("SELECT * FROM sources WHERE chat=? AND enabled=1",(chat,))
            if src and (not src[0]["keyword"] or src[0]["keyword"].lower() in (msg.raw_text or "").lower()):
                await self.record(msg,chat,src[0]["title"])
                db.write("UPDATE sources SET last_id=MAX(last_id,?) WHERE chat=?",(msg.id,chat))
        if cfg["forward_enabled"]:
            for r in db.rows("SELECT * FROM rules WHERE source=? AND enabled=1",(chat,)):
                try:
                    body=msg.raw_text or ""
                    if not regex_match(r["include"],body) or (r["exclude"] and regex_match(r["exclude"],body)):continue
                    key=f'fwd:{r["id"]}:{chat}:{msg.id}'
                    if not db.reserve(key,"forward"):continue
                    try:
                        dest=await self.user.get_entity(peer_ref(r["target"]))
                        if utils.get_peer_id(dest)==event.chat_id:raise UserError("来源与目标相同")
                        if r["prefix"]:
                            links=[getattr(b,"url","") for row in (msg.buttons or []) for b in row if getattr(b,"url",None)]
                            await self.user.send_message(dest,(r["prefix"]+"\n"+body+"\n"+"\n".join(links)).strip(),link_preview=False)
                        else:await self.user.forward_messages(dest,msg)
                        db.finish(key,"sent");db.log("forward","转发任务完成")
                    except Exception as e:
                        db.finish(key,"uncertain",type(e).__name__);db.log("forward","转发未确认："+type(e).__name__,"warning")
                except Exception as e:db.log("forward","规则异常："+type(e).__name__,"warning")
    async def on_edit(self,event):
        if db.settings()["archive_enabled"]:
            found=db.rows("SELECT title FROM messages WHERE chat=? AND mid=?",(str(event.chat_id),event.id))
            if found and not restricted(event.message,event.chat):await self.record(event.message,event.chat_id,found[0]["title"])
    async def on_deleted(self,event):
        if event.chat_id:
            for mid in event.deleted_ids:db.write("DELETE FROM messages WHERE chat=? AND mid=?",(str(event.chat_id),mid))
    async def backfill(self,chat,start,end,limit,progress=None):
        cli=self.require_user()
        src=db.rows("SELECT * FROM sources WHERE chat=?",(chat,))
        if not src:raise UserError("请先添加该归档来源")
        ent=await cli.get_entity(peer_ref(chat))
        if getattr(ent,"noforwards",False):raise UserError("该会话限制保存")
        tz=ZoneInfo(db.settings()["timezone"])
        begin=datetime.fromisoformat(start+"T00:00:00").replace(tzinfo=tz).astimezone(timezone.utc)
        stop=(datetime.fromisoformat(end+"T00:00:00").replace(tzinfo=tz)+timedelta(days=1)).astimezone(timezone.utc)
        result={"scanned":0,"count":0,"new":0,"existing":0,"skipped_keyword":0,"skipped_restricted":0,"latest_date":None,"limit_reached":False}
        reached_begin=False
        fetched=0
        async for msg in cli.iter_messages(ent,limit=limit,offset_date=stop):
            fetched+=1
            stamp=msg.date.replace(tzinfo=timezone.utc) if msg.date.tzinfo is None else msg.date.astimezone(timezone.utc)
            if stamp<begin:reached_begin=True;break
            if stamp>=stop:continue
            result["scanned"]+=1
            if restricted(msg,ent):result["skipped_restricted"]+=1
            elif src[0]["keyword"] and src[0]["keyword"].lower() not in (msg.raw_text or "").lower():result["skipped_keyword"]+=1
            else:
                fresh=await self.record(msg,chat,src[0]["title"])
                result["count"]+=1
                result["new" if fresh else "existing"]+=1
            if progress:progress(dict(result))
        result["limit_reached"]=fetched>=limit and not reached_begin
        if result["scanned"]==0:
            # Only examine the most recent message's timestamp; never save it outside the requested range.
            try:
                async for msg in cli.iter_messages(ent,limit=1):
                    if not restricted(msg,ent) and msg.date:
                        result["latest_date"]=msg.date.isoformat()
                    break
            except Exception:pass
        if progress:progress(dict(result))
        db.log("archive",f"历史同步完成：扫描 {result['scanned']} 条，新增 {result['new']} 条，已存在 {result['existing']} 条")
        return result
    def allowed(self,event):
        cfg=db.settings()
        return bool(event.is_private and event.sender_id in cfg["allowed_ids"] and cfg["bot_enabled"])
    async def on_bot(self,event):
        if not self.allowed(event) or event.grouped_id:return
        if event.raw_text=="/start":
            await event.reply("TG Hub 已连接。转发消息、发送文件或发送消息链接后，选择需要保存的类型。");return
        if event.raw_text.startswith("https://t.me/") and not event.media:
            try:
                v=await self.inspect(event.raw_text.strip())
                items=[(v["peer"],v["mid"],x["kind"],x["name"],x["size"]) for x in v["items"]]
                await self.make_batch(event.sender_id,items,"user")
            except Exception as e:await event.reply("无法读取链接："+(str(e) if isinstance(e,UserError) else type(e).__name__))
            return
        await self.bot_batch(event.sender_id,[event.message])
    async def on_album(self,event):
        if self.allowed(event):await self.bot_batch(event.sender_id,event.messages)
    async def bot_batch(self,owner,msgs):
        items=[]
        for m in msgs:
            if restricted(m):continue
            self.cache[(str(owner),m.id)]=m
            for k in kinds(m):
                name,size=meta(m,k);items.append((str(owner),m.id,k,name,size))
        await self.make_batch(owner,items,"bot")
    async def make_batch(self,owner,items,account):
        if not items:
            await self.bot.send_message(owner,"未检测到可保存的内容。");return
        now=time.time()
        for key,b in list(self.batches.items()):
            if now-b["time"]>3600:self.batches.pop(key,None)
        if len(self.cache)>1000:self.cache.clear()
        bid=secrets.token_hex(8);self.batches[bid]={"owner":owner,"items":items,"account":account,"mask":0,"time":now}
        text,buttons=self.batch_ui(bid)
        await self.bot.send_message(owner,text,buttons=buttons)
    def batch_ui(self,bid):
        b=self.batches[bid];counts={k:sum(x[2]==k for x in b["items"]) for k in KINDS}
        text="检测到以下内容，请选择保存类型：\n"+"\n".join(f"{LABELS[k]}：{counts[k]}" for k in MASK if counts[k])
        buttons=[]
        for k,v in MASK.items():
            if counts[k]:buttons.append([Button.inline(("✅ " if b["mask"]&v else "⬜ ")+f"{LABELS[k]} ({counts[k]})",f"{bid}:{k}")])
        buttons += [[Button.inline("全选",f"{bid}:all"),Button.inline("开始下载",f"{bid}:go"),Button.inline("取消",f"{bid}:cancel")]]
        return text,buttons
    async def on_callback(self,event):
        if not self.allowed(event):return
        try:bid,action=event.data.decode().split(":",1)
        except ValueError:return
        b=self.batches.get(bid)
        if not b or b["owner"]!=event.sender_id or time.time()-b["time"]>3600:await event.answer("选择已过期，请重新发送",alert=True);return
        if action=="cancel":self.batches.pop(bid);await event.edit("已取消。");return
        if action=="go":
            selected=[i for i in b["items"] if b["mask"]&MASK[i[2]]]
            if not selected:await event.answer("请先选择类型",alert=True);return
            for p,mid,k,name,size in selected:db.enqueue(b["account"],p,mid,k,name,size)
            self.batches.pop(bid);await event.edit(f"已加入下载队列：{len(selected)} 项。");return
        if action=="all":b["mask"]=sum(MASK.values())
        elif action in MASK:b["mask"]^=MASK[action]
        else:return
        text,buttons=self.batch_ui(bid);await event.edit(text,buttons=buttons);await event.answer()
    async def download_loop(self):
        while True:
            try:
                jobs=db.rows("SELECT * FROM jobs WHERE status='queued' ORDER BY created LIMIT 20")
                for j in jobs:
                    cli=self.user if j["account"]=="user" and self.user_status=="已连接" else self.bot if j["account"]=="bot" and self.bot_status=="已连接" else None
                    if cli is None:continue
                    if db.write("UPDATE jobs SET status='running',attempts=attempts+1,updated=? WHERE id=? AND status='queued'",(db.utcnow(),j["id"]))!=1:continue
                    self.busy=j["id"]
                    await self.run_job(j,cli)
                    self.busy=None
                    break
            except asyncio.CancelledError:raise
            except Exception as e:db.log("download","队列异常："+type(e).__name__,"warning")
            await asyncio.sleep(1)
    async def run_job(self,j,cli):
        jid=j["id"];kind=j["kind"];part=None
        try:
            if kind not in KINDS:raise UserError("未知下载类型")
            ent=await cli.get_entity(peer_ref(j["peer"]))
            msg=self.cache.get((j["peer"],j["mid"])) if j["account"]=="bot" else None
            if not msg:msg=await cli.get_messages(ent,ids=j["mid"])
            if not msg or msg.id!=j["mid"] or restricted(msg,ent) or kind not in kinds(msg):raise UserError("消息或附件不可保存，请重新提交")
            name,total=meta(msg,kind);folder=db.DOWNLOADS/kind
            if folder.resolve()!=folder or not folder.is_dir():raise UserError("目标目录无效")
            part=folder/(".tg-"+jid+".part")
            if part.is_symlink():raise UserError("临时文件异常")
            if total>db.settings()["max_file_mib"]*1024**2:raise UserError("超过文件大小限制")
            if total and shutil.disk_usage(folder).free<max(0,total-(part.stat().st_size if part.exists() else 0))+64*1024**2:raise UserError("磁盘剩余空间不足")
            db.set_job(jid,name=name,total=total,error="")
            def active():
                status=db.rows("SELECT status FROM jobs WHERE id=?",(jid,))[0]["status"]
                if status!="running":raise Paused()
            active()
            if kind=="texts":
                content=f"时间：{msg.date.isoformat()}\n来源：{j['peer']} / {msg.id}\n\n{msg.raw_text or ''}\n"
                part.write_text(content,encoding="utf-8")
            elif kind=="photos" or total<=0:
                if part.exists():part.unlink()
                def prog(done,size):
                    active();db.set_job(jid,bytes=done,total=size)
                await cli.download_media(msg,file=str(part),progress_callback=prog)
            else:
                # Resume at aligned offsets, and reread the last partial block.
                block=512*1024;offset=(part.stat().st_size//block)*block if part.exists() else 0
                if offset>total:offset=0
                with part.open("r+b" if part.exists() else "wb") as f:
                    f.truncate(offset);f.seek(offset);done=offset
                    async for chunk in cli.iter_download(msg.media,offset=offset,request_size=block,file_size=total):
                        active();f.write(chunk);done+=len(chunk)
                        if done>total:raise UserError("下载大小不匹配")
                        db.set_job(jid,bytes=done,total=total)
                    f.flush();os.fsync(f.fileno())
            active()
            if not part.is_file() or (kind!="texts" and total and part.stat().st_size!=total):raise UserError("下载不完整，可重试")
            size=part.stat().st_size;sha=await asyncio.to_thread(digest,part)
            dest=await asyncio.to_thread(publish,part,folder,name,sha)
            db.set_job(jid,status="complete",bytes=size,total=size,path=str(dest.relative_to(db.DOWNLOADS)),sha256=sha)
            db.log("download","完成 1 个文件")
            if j["account"]=="bot" and self.bot_status=="已连接":
                try:await self.bot.send_message(int(j["peer"]),f"已保存：{dest.relative_to(db.DOWNLOADS)}")
                except Exception:pass
        except Paused:pass
        except asyncio.CancelledError:raise
        except Exception as e:
            detail=str(e) if isinstance(e,UserError) else type(e).__name__
            if isinstance(e,errors.FloodWaitError):detail=f"Telegram 限流，至少等待 {e.seconds} 秒再重试"
            if db.rows("SELECT status FROM jobs WHERE id=?",(jid,))[0]["status"]=="running":db.set_job(jid,status="failed",error=detail)
            db.log("download","有任务失败："+type(e).__name__,"warning")
    async def schedule_loop(self):
        while True:
            try:
                cfg=db.settings()
                now=datetime.now(ZoneInfo(cfg["timezone"])).replace(second=0,microsecond=0)
                minute=now.isoformat()
                if cfg["schedule_enabled"] and self.user_status=="已连接" and self.last_minute!=minute:
                    self.last_minute=minute
                    for row in db.rows("SELECT * FROM schedules WHERE enabled=1"):
                        if not croniter.match(row["cron"],now):continue
                        key=f'sched:{row["id"]}:{minute}'
                        if not db.reserve(key,"schedule"):continue
                        try:
                            await self.user.send_message(peer_ref(row["target"]),row["message"],link_preview=False)
                            db.finish(key,"sent");db.log("schedule","定时任务发送成功")
                        except Exception as e:db.finish(key,"uncertain",type(e).__name__);db.log("schedule","发送结果未确认："+type(e).__name__,"warning")
                if now.minute%15==0 and cfg["retention_days"]>0:
                    cutoff=(datetime.now(timezone.utc)-timedelta(days=cfg["retention_days"])).isoformat()
                    db.write("DELETE FROM messages WHERE date<?",(cutoff,))
            except asyncio.CancelledError:raise
            except Exception as e:db.log("schedule","调度异常："+type(e).__name__,"warning")
            await asyncio.sleep(10)
