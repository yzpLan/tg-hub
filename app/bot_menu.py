"""Explicit private Bot menus. Not an AI actor and no model calls.

All operations use the current workspace's services; callbacks are short,
single-use, expiring capabilities bound to the exact bot, sender and message.
"""
import asyncio, hashlib, re, secrets, sys, time
from datetime import datetime,timezone
from zoneinfo import ZoneInfo
from telethon import Button, functions, types, utils, errors
from app import mcp_tools as tools, mcp_store, workspaces

COMMANDS=[
    ("ai","AI 问答"),("model","切换 AI 模型"),("start","TG Hub 主菜单"),("sources","采集来源"),
    ("schedules","定时任务"),("forwarding","转发规则"),("downloads","下载任务"),
    ("history","历史同步"),("status","运行状态"),("logs","运行日志"),
    ("cancel","取消当前操作"),
]
TTL=300
TEMP_IDLE=60
PAGE=6
LOG_PAGE=2
MAX_TOKENS=512
MAX_FORMS=32
GROUP=re.compile(r"-[1-9]\d{0,18}")
PEER=re.compile(r"-?[1-9]\d{0,18}")
NAV={"home","page","detail","ai","long_log"}
MENUS={"sources":"采集来源","schedules":"定时任务","forwarding":"转发规则","downloads":"下载任务","history":"历史同步","status":"运行状态","logs":"运行日志"}

class MenuError(Exception):pass

class BotMenu:
    def __init__(self,engine):
        self.engine=engine;self.tokens={};self.forms={};self.ai_waiting={};self.registration_key=None
        self.temporary={};self.temp_task=None;self.temp_groups={};self.temp_retries={};self.temp_wakeup=asyncio.Event();self.stopping=False

    @property
    def module(self):
        return sys.modules[self.engine.__class__.__module__.rsplit(".",1)[0]+".web"]

    @property
    def db(self):return self.module.db

    def owner_binding(self,sender):
        e=self.engine;cfg=self.db.settings()
        cli=e.bot;identity=e.bot_identity or {}
        if type(sender) is not int or sender<=0 or sender not in cfg["allowed_ids"] or not cfg["bot_enabled"] or e.bot_status!="已连接" or cli is None:return None
        row=workspaces.get(self.db.WORKSPACE_ID)
        token=cfg.get("bot_token") or ""
        expected=(cfg["api_id"],cfg["api_hash"],cfg.get("proxy",""),cfg["bot_enabled"],token)
        if not row or row["state"]!="active" or not token or str(identity.get("id",""))!=token.split(":")[0] or e.bot_key!=expected:return None
        with workspaces.main_db.conn() as c:
            claim=c.execute("SELECT workspace FROM workspace_bots WHERE bot_id=?",(token.split(":")[0],)).fetchone()
        if not claim or claim["workspace"]!=self.db.WORKSPACE_ID:return None
        # No secrets in the token value or in a Bot reply.
        proof=hashlib.sha256(repr((expected,tuple(sorted(cfg["allowed_ids"])))).encode()).hexdigest()
        return (self.db.WORKSPACE_ID,sender,id(cli),str(identity["id"]),proof)

    def binding(self,event):
        e=self.engine;sender=getattr(event,"sender_id",None)
        if not e.allowed(event) or getattr(event,"client",None) is not e.bot or getattr(event,"chat_id",sender)!=sender:return None
        return self.owner_binding(sender)

    def context(self,event,binding):
        def authorize():
            if self.binding(event)!=binding:return None
            return {"workspace":binding[0],"id":"bot-menu:"+str(binding[1]),"role":"send","revision":binding[-1],"capabilities":sorted(mcp_store.SEND_CAPS)}
        return tools.Context(self.module,authorize,direct_send=False)

    def guard(self,event,binding):
        if self.binding(event)!=binding:raise MenuError("机器人连接或授权已变化，请重新打开菜单")

    def prune(self):
        now=time.monotonic()
        for table in (self.tokens,self.forms):
            for key,value in list(table.items()):
                if value["expires"]<=now:table.pop(key,None)

    def _wake_cleanup(self):
        if self.stopping:return
        self.temp_wakeup.set()
        if self.temp_task is None or self.temp_task.done():self.temp_task=asyncio.create_task(self._temp_loop())

    def touch(self,binding):
        group=self.temp_groups.get(binding)
        if not group:return
        deadline=time.monotonic()+TEMP_IDLE
        group["deadline"]=deadline
        for key in list(self.temporary):
            if key[0]==binding:self.temporary[key]=deadline

    def track_temp(self,binding,mid):
        if type(mid) is not int or mid<=0:return
        if binding not in self.temp_groups:self.temp_groups[binding]={"feature":"other","epoch":secrets.token_hex(8),"deadline":time.monotonic()+TEMP_IDLE}
        self.touch(binding)
        self.temporary[(binding,mid)]=self.temp_groups[binding]["deadline"]
        while len(self.temporary)>256:
            key=next(iter(self.temporary));self.temporary.pop(key,None)
            self.temp_retries[key]=time.monotonic()
        while len(self.temp_retries)>256:self.temp_retries.pop(next(iter(self.temp_retries)))
        self._wake_cleanup()

    def track_command(self,event,binding):
        mid=getattr(event,"id",None) or getattr(event.message,"id",None)
        self.track_temp(binding,mid)

    def _detach_group(self,binding):
        self.cancel(binding);self.temp_groups.pop(binding,None)
        ids=[]
        for key in list(self.temporary):
            if key[0]==binding:ids.append(key[1]);self.temporary.pop(key,None)
        for token,value in list(self.tokens.items()):
            if value["binding"]==binding and value["message"] in ids:self.tokens.pop(token,None)
        return ids

    async def _delete_temp(self,binding,ids,*,retry=True):
        if not ids:return False
        try:
            if self.owner_binding(binding[1])!=binding:return False
        except Exception:return False
        # Never delete a message adopted by a newer active group while an old
        # cleanup was waiting. Only previously tracked private Bot UI IDs.
        ids=[mid for mid in dict.fromkeys(ids) if (binding,mid) not in self.temporary]
        if not ids:return False
        cli=self.engine.bot
        try:await asyncio.wait_for(cli.delete_messages(binding[1],ids,revoke=True),5)
        except asyncio.CancelledError:raise
        except Exception:
            if retry:
                try:valid=self.owner_binding(binding[1])==binding
                except Exception:valid=False
                if valid:
                    for mid in ids:self.temp_retries[(binding,mid)]=time.monotonic()+2
                    while len(self.temp_retries)>256:self.temp_retries.pop(next(iter(self.temp_retries)))
                    self._wake_cleanup()
            return False
        return True

    async def switch(self,binding,feature,*,force=False,command_event=None):
        group=self.temp_groups.get(binding)
        if group and group["feature"]==feature and not force:
            self.touch(binding);return group["epoch"]
        # All ordinary management features share one primary frame.
        # A feature/command transition revokes old controls and clears
        # independent form/confirmation parts, but keeps this exact frame.
        frame=group.get("menu") if group and group["feature"]!="ai" and feature!="ai" else None
        if (binding,frame) not in self.temporary:frame=None
        ids=self._detach_group(binding)
        self.temp_groups[binding]={"feature":feature,"epoch":secrets.token_hex(8),"deadline":time.monotonic()+TEMP_IDLE}
        active=self.temp_groups[binding];epoch=active["epoch"]
        if frame:
            active["menu"]=frame
            self.temporary[(binding,frame)]=active["deadline"]
            ids=[mid for mid in ids if mid!=frame]
        if command_event is not None:
            self.track_command(command_event,binding)
            active["command"]=getattr(command_event,"id",None) or getattr(command_event.message,"id",None)
        others=[]
        while len(self.temp_groups)>MAX_FORMS:
            victim=next(iter(self.temp_groups));others.append((victim,self._detach_group(victim)))
        self._wake_cleanup()
        await self._delete_temp(binding,ids)
        for victim,victim_ids in others:await self._delete_temp(victim,victim_ids)
        return epoch

    async def expire_temp(self,now=None):
        now=time.monotonic() if now is None else now
        for binding,group in list(self.temp_groups.items()):
            # Re-check live object after a previous group's network await.
            if self.temp_groups.get(binding) is group and group["deadline"]<=now:
                ids=self._detach_group(binding)
                await self._delete_temp(binding,ids)
        retries={}
        for key,due in list(self.temp_retries.items()):
            if due<=now:
                self.temp_retries.pop(key,None);binding,mid=key;retries.setdefault(binding,[]).append(mid)
        for binding,ids in retries.items():await self._delete_temp(binding,ids,retry=False)

    async def _temp_loop(self):
        try:
            while not self.stopping and (self.temp_groups or self.temp_retries):
                deadlines=[g["deadline"] for g in self.temp_groups.values()]+list(self.temp_retries.values())
                self.temp_wakeup.clear()
                try:await asyncio.wait_for(self.temp_wakeup.wait(),max(0,min(deadlines)-time.monotonic()))
                except asyncio.TimeoutError:await self.expire_temp()
        finally:self.temp_task=None

    async def stop(self):
        self.stopping=True;task=self.temp_task
        # A simultaneous Event wake and wait_for cancellation can swallow
        # cancellation on Python 3.11. Clear state and signal explicit stop.
        self.temporary.clear();self.temp_groups.clear();self.temp_retries.clear();self.ai_waiting.clear()
        self.temp_wakeup.set()
        if task:task.cancel();await asyncio.gather(task,return_exceptions=True)

    async def register(self,*,explicit=False):
        """At connection/config transition, not per incoming message/tick."""
        e=self.engine;cfg=self.db.settings();identity=e.bot_identity or {}
        if not e.bot or not identity.get("id") or e.bot_status!="已连接":return
        key=(id(e.bot),str(identity["id"]),tuple(sorted(cfg["allowed_ids"])),tuple(COMMANDS))
        if self.registration_key==key:return
        if self.registration_key is not None:
            self.tokens.clear();self.forms.clear();self.ai_waiting.clear()
        self.registration_key=key # /start may retry a prior registration failure
        try:
            await asyncio.wait_for(e.bot(functions.bots.SetBotCommandsRequest(scope=types.BotCommandScopeDefault(),lang_code="",commands=[types.BotCommand(command=c,description=d) for c,d in COMMANDS])),12)
        except asyncio.CancelledError:raise
        except Exception:
            # Do not keep retrying every manage tick; explicit /start retries.
            self.registration_failed=True
        else:self.registration_failed=False

    async def reply(self,event,binding,text,choices=None,*,force=False,temporary=False,unquoted=False,temporary_part=False):
        self.guard(event,binding);self.prune()
        if temporary or force or temporary_part:
            if binding not in self.temp_groups:await self.switch(binding,"other")
            self.touch(binding)
        epoch=self.temp_groups.get(binding,{}).get("epoch")
        ids=[];buttons=None
        # Only the single ordinary frame may carry our inline keyboard.
        # Action acknowledgements/errors are independent plain messages.
        if choices and not temporary:choices=None
        if choices:
            buttons=[]
            for line in choices:
                row=[]
                for label,action,args in line:
                    token=secrets.token_hex(12);ids.append(token)
                    self.tokens[token]={"binding":binding,"message":None,"action":action,"args":args,"expires":time.monotonic()+TTL}
                    row.append(Button.inline(str(label)[:64],"bm:"+token))
                buttons.append(row)
            while len(self.tokens)>MAX_TOKENS:self.tokens.pop(next(iter(self.tokens)))
        elif force:buttons=Button.force_reply()
        try:
            callback=getattr(event,"data",None) is not None
            prior=getattr(event,"message_id",None) if callback else None
            edit=getattr(event,"edit",None)
            mid=None
            group=self.temp_groups.get(binding)
            menu=group.get("menu") if group and temporary and not force else None
            if menu and (binding,menu) in self.temporary:
                try:
                    if edit and prior==menu:
                        await edit(text,buttons=buttons,parse_mode=None,link_preview=False)
                    else:
                        await self.engine.bot.edit_message(binding[1],menu,text,buttons=buttons,parse_mode=None,link_preview=False)
                    mid=menu
                except errors.MessageNotModifiedError:mid=menu
                except Exception:
                    # The old page may have been deleted externally. Revoke
                    # its buttons before replacing it; never edit a result.
                    if self.temp_groups.get(binding,{}).get("epoch")!=epoch:
                        for token in ids:self.tokens.pop(token,None)
                        return None
                    self.temporary.pop((binding,menu),None);group.pop("menu",None)
                    for token,value in list(self.tokens.items()):
                        if value["binding"]==binding and value["message"]==menu:self.tokens.pop(token,None)
                    await self._delete_temp(binding,[menu])
                    if self.temp_groups.get(binding,{}).get("epoch")!=epoch:
                        for token in ids:self.tokens.pop(token,None)
                        return None
            if mid is None:
                self.guard(event,binding)
                send=getattr(event,"respond",None) if callback or unquoted else None
                kwargs={"buttons":buttons,"parse_mode":None,"link_preview":False}
                if unquoted and send is None:kwargs["reply_to"]=None
                message=await (send or event.reply)(text,**kwargs)
                mid=getattr(message,"id",None)
            if mid and (temporary or force or temporary_part):
                if self.temp_groups.get(binding,{}).get("epoch")!=epoch or self.binding(event)!=binding:
                    for token in ids:self.tokens.pop(token,None)
                    await self._delete_temp(binding,[mid]);return None
                self.track_temp(binding,mid)
                if temporary and not force:
                    active=self.temp_groups[binding]
                    active["menu"]=mid;active["frame_revision"]=active.get("frame_revision",0)+1
                    # Preserve repeatable read-only navigation but invalidate
                    # all old mutation controls on the replaced frame.
                    for token,value in list(self.tokens.items()):
                        if token not in ids and value["binding"]==binding and value["message"]==mid and value["action"] not in NAV:self.tokens.pop(token,None)
            if not mid:
                for token in ids:self.tokens.pop(token,None)
                return None
            for token in ids:
                if token in self.tokens:
                    self.tokens[token]["message"]=mid
                    self.tokens[token]["frame_revision"]=self.temp_groups.get(binding,{}).get("frame_revision")
            if temporary and not force:
                active=self.temp_groups.get(binding)
                if active and active["epoch"]==epoch and active["feature"]!="ai":
                    cmd_mid=active.pop("command",None)
                    if cmd_mid!=mid and (binding,cmd_mid) in self.temporary:
                        self.temporary.pop((binding,cmd_mid),None)
                        await self._delete_temp(binding,[cmd_mid])
            return mid
        except BaseException:
            for token in ids:self.tokens.pop(token,None)
            raise

    async def text(self,event,binding,text,*,temporary_part=False):
        # Split the exact confirmed outgoing text when needed. No formatting,
        # link previews or arbitrary executable command interpretation.
        for start in range(0,len(text),1800):await self.reply(event,binding,text[start:start+1800],temporary_part=temporary_part)

    def button(self,label,verb,**args):return (label,verb,args)
    def home_button(self):return [self.button("主菜单","home")]

    def cancel(self,binding):
        self.forms.pop(binding,None)
        for k,v in list(self.tokens.items()):
            if v["binding"]==binding and v["action"] not in NAV:self.tokens.pop(k,None)

    def _detach_ai(self,binding):
        waiting=self.ai_waiting.pop(binding,None)
        if not waiting:return []
        return [mid for mid in (waiting.get("message"),waiting.get("command")) if type(mid) is int and mid>0]

    async def cancel_ai(self,binding):
        # AI ForceReply has its own lifecycle, independent of ordinary menu
        # idle timers and wizard forms. Only explicit cancel/retrigger/reply
        # removes the exact stored AI message and optional pure command.
        await self._delete_temp(binding,self._detach_ai(binding))

    async def ai_intro(self,event,binding,*,command=False):
        from app import ai_store
        self.guard(event,binding)
        enabled=bool(ai_store.actor(self.db.WORKSPACE_ID,"bot_ai",str(binding[1])))
        old=self._detach_ai(binding)
        cmd_mid=(getattr(event,"id",None) or getattr(event.message,"id",None)) if command else None
        waiting={"message":None,"command":cmd_mid}
        self.ai_waiting[binding]=waiting
        evicted=[]
        while len(self.ai_waiting)>MAX_FORMS:
            victim=next(iter(self.ai_waiting));evicted.append((victim,self._detach_ai(victim)))
        await self._delete_temp(binding,old)
        for victim,ids in evicted:await self._delete_temp(victim,ids)
        if self.binding(event)!=binding or self.ai_waiting.get(binding) is not waiting:return
        if not enabled:
            await self.cancel_ai(binding)
            if self.binding(event)==binding:await self.reply(event,binding,"此工作空间未启用机器人 AI。")
            return
        try:
            # Native unquoted ForceReply opens the Telegram input, but is not
            # part of any ordinary menu group and creates no expiry timer.
            send=getattr(event,"respond",None)
            kwargs={"buttons":Button.force_reply(),"parse_mode":None,"link_preview":False}
            if send is None:kwargs["reply_to"]=None
            result=await (send or event.reply)("AI 问答",**kwargs)
            mid=getattr(result,"id",None)
        except BaseException:
            if self.ai_waiting.get(binding) is waiting:await self.cancel_ai(binding)
            raise
        if type(mid) is not int or mid<=0:
            if self.ai_waiting.get(binding) is waiting:await self.cancel_ai(binding)
            return
        if self.binding(event)!=binding or self.ai_waiting.get(binding) is not waiting:
            await self._delete_temp(binding,[mid]);return
        waiting["message"]=mid
        # Hide only the bare command after the prompt is acknowledged. Keep
        # the actual question text and the reply target visible indefinitely.
        command_id=waiting.pop("command",None)
        if type(command_id) is int and command_id>0 and command_id!=mid:
            await self._delete_temp(binding,[command_id])

    def take_ai_question(self,event):
        self.prune();binding=self.binding(event)
        if not binding:return None
        waiting=self.ai_waiting.get(binding)
        text=(event.raw_text or "").strip()
        replyid=getattr(event,"reply_to_msg_id",None) or getattr(event.message,"reply_to_msg_id",None)
        if not waiting or not replyid or replyid!=waiting.get("message") or not text or text.startswith("/"):return None
        # Consume atomically before network cleanup. Ordinary menu/form state
        # is untouched, and non-reply text never becomes an AI question.
        return text,binding,self._detach_ai(binding)

    def model_owner(self,event,binding):
        self.guard(event,binding)
        row=workspaces.get(self.db.WORKSPACE_ID)
        if not row or str(row.get("user_id") or "")!=str(binding[1]):
            raise MenuError("仅当前工作空间的账号本人可切换 AI 模型")
    async def model_menu(self,event,binding):
        from app import ai_store
        self.model_owner(event,binding)
        data=ai_store.model_menu(self.db.WORKSPACE_ID)
        choices=[[self.button(("✓ " if x["id"]==data["active_profile"] else "")+self.safe(x["model"],50),"select_model",profile_id=x["id"])] for x in data["profiles"]]
        await self.reply(event,binding,"切换 AI 模型（网页和机器人共用）" if choices else "请先在网页系统设置中添加 AI 模型。",choices+[self.home_button()],temporary=True)
    async def home(self,event,binding):
        self.cancel(binding)
        rows=[]
        keys=list(MENUS)
        for i in range(0,len(keys),2):rows.append([self.button(MENUS[k],"page",section=k,offset=0) for k in keys[i:i+2]])
        await self.reply(event,binding,"TG Hub 已连接。点击菜单管理当前工作空间，或直接发送文件、图片、视频、音频或下载链接。已配置会话的手动操作受 Telegram 权限与内容保护限制。",rows,temporary=True)

    async def handle_message(self,event):
        text=(event.raw_text or "").strip()
        match=re.match(r"^/([a-z_]+)(?:@([A-Za-z0-9_]+))?(?:\s+(.*))?$",text,re.S)
        cmd=match[1] if match else None
        if match and match[2] and match[2].lower()!=str((self.engine.bot_identity or {}).get("username","")).lower():return False
        binding=self.binding(event)
        if not binding:
            # Legacy /start help is generic, never reveals workspace state.
            if cmd=="start" and self.engine.bot is None and getattr(event,"client",None) is None:
                await event.reply("TG Hub 已连接。发送文件、图片、视频、音频，或粘贴下载链接。确认后保存到 NAS。",parse_mode=None,link_preview=False)
                return True
            return cmd in MENUS or cmd in ("start","menu","cancel","input","model")
        self.prune()
        try:
            if cmd in ("start","menu","cancel","model",*MENUS):
                cancelled_ai=self._detach_ai(binding) if cmd=="cancel" else []
                epoch=await self.switch(binding,"home" if cmd in ("start","menu") else cmd,force=True,command_event=event if match and not (match[3] or "").strip() else None)
                await self._delete_temp(binding,cancelled_ai)
                if self.temp_groups.get(binding,{}).get("epoch")!=epoch:return True
            if cmd in ("start","menu"):
                if cmd=="start":
                    if getattr(self,"registration_failed",False):self.registration_key=None
                    await self.register(explicit=True)
                await self.home(event,binding);return True
            if cmd=="model":
                self.cancel(binding);await self.model_menu(event,binding);return True
            if cmd in MENUS:
                self.cancel(binding)
                await self.page(event,binding,cmd,0);return True
            if cmd=="cancel":
                self.cancel(binding);await self.reply(event,binding,"已取消当前输入。",[self.home_button()],temporary=True);return True
            form=self.forms.get(binding)
            replyid=getattr(event,"reply_to_msg_id",None) or getattr(event.message,"reply_to_msg_id",None)
            if cmd=="input" or (form and replyid is not None and replyid==form.get("message")):
                if not form:await self.reply(event,binding,"没有待输入操作，请先打开菜单。");return True
                value=(match[3] or "") if cmd=="input" else (event.raw_text or "")
                self.touch(binding);await self.input(event,binding,form,value);return True
            if cmd:self.cancel(binding)
            return False
        except (MenuError,tools.ToolError) as ex:
            if self.binding(event)==binding:await self.reply(event,binding,str(ex))
            return True
        except asyncio.CancelledError:raise
        except Exception:
            if self.binding(event)==binding:await self.reply(event,binding,"操作未完成，请检查连接或配置。目前未确认的发送不会自动重试。")
            return True

    async def callback(self,event):
        binding=self.binding(event)
        if not binding:return
        self.prune()
        try:token=event.data.decode()[3:]
        except (UnicodeError,AttributeError):return
        entry=self.tokens.get(token)
        if not entry or entry["binding"]!=binding or entry["message"]!=getattr(event,"message_id",None):
            await event.answer("选择已过期或不属于当前会话，请发送 /start 打开新菜单",alert=True);return
        group=self.temp_groups.get(binding)
        revision=group.get("frame_revision") if group else None
        mutation=entry["action"] not in NAV
        if mutation:
            if not group or entry["frame_revision"]!=revision:
                self.tokens.pop(token,None);await event.answer("选择已过期，请重新打开菜单",alert=True);return
            self.tokens.pop(token,None) # mutate one time only
        epoch=group["epoch"] if group else None
        await event.answer()
        try:
            self.guard(event,binding)
            current=self.temp_groups.get(binding,{})
            if current.get("epoch")!=epoch or (mutation and current.get("frame_revision")!=revision):return
            self.touch(binding)
            await self.dispatch(event,binding,entry["action"],entry["args"],token)
        except (MenuError,tools.ToolError) as ex:
            if self.binding(event)==binding:await self.reply(event,binding,str(ex))
        except asyncio.CancelledError:raise
        except Exception:
            if self.binding(event)==binding:await self.reply(event,binding,"操作未完成，请检查连接或配置。未确认的发送不会自动重试。")

    async def execute(self,event,binding,tool_name,**args):
        return await tools.execute(self.context(event,binding),tool_name,args)

    @staticmethod
    def safe(value,limit=150):return tools.safe_text(value,limit)
    def group_row(self,section,key):
        table,field=("sources","chat") if section=="sources" else ("rules","id") if section=="forwarding" else ("schedules","id") if section=="schedules" else ("archive_tasks","id")
        rows=self.db.rows("SELECT * FROM "+table+" WHERE "+field+"=?",(key,))
        if not rows:raise MenuError("项目不存在")
        row=rows[0]
        peers=[row.get("chat") or row.get("target")]
        if section=="forwarding":peers.append(row.get("source"))
        if not all(isinstance(x,str) and PEER.fullmatch(x) for x in peers):raise MenuError("会话 ID 无效")
        return row

    def job_row(self,key,binding):
        rows=self.db.rows("SELECT * FROM jobs WHERE id=?",(key,))
        if not rows:raise MenuError("下载任务不存在")
        row=rows[0]
        if not (row["account"]=="link" or GROUP.fullmatch(str(row["peer"])) or (row["account"]=="bot" and str(row["peer"])==str(binding[1]))):
            raise MenuError("下载任务不属于当前授权范围")
        return row

    async def peer_entity(self,ctx,cli,chat,cap):
        # Only this manual Bot adapter may access a configured or explicitly
        # entered positive ID. The MCP/AI group-only tool remains unchanged.
        if not isinstance(chat,str) or not PEER.fullmatch(chat):raise MenuError("会话 ID 无效")
        ent=await asyncio.wait_for(cli.get_entity(int(chat)),12)
        tools.check_client(ctx,cli,cap)
        if str(utils.get_peer_id(ent))!=chat or not (tools.is_group(ent) or (not chat.startswith("-") and tools.is_private(ent))) or getattr(ent,"noforwards",False):
            raise MenuError("会话不可访问、受保护或账号未验证")
        return ent

    async def save_source(self,event,binding,key,values):
        ctx=self.context(event,binding);chat=key or values["chat"];ctx.guard("archive_manage")
        if key:
            if not self.db.write("UPDATE sources SET title=?,keyword=? WHERE chat=?",(values["title"],values["keyword"],chat)):raise MenuError("来源不存在")
        else:
            async with tools.tg_scope(ctx,"archive_manage") as cli:
                ent=await self.peer_entity(ctx,cli,chat,"archive_manage")
                title=values["title"] or str(utils.get_display_name(ent))[:150]
                ctx.guard("archive_manage")
                if not self.db.write("INSERT OR IGNORE INTO sources(chat,title,keyword,enabled,retention_days,archive_started_at) VALUES(?,?,?,1,?,?)",(chat,title,values["keyword"],self.module.archive_store.default_days(),self.db.utcnow())):raise MenuError("来源已存在")
        self.db.log("archive","机器人"+("编辑" if key else "添加并启用")+"归档来源："+chat)

    async def toggle_source(self,event,binding,chat,enabled):
        ctx=self.context(event,binding);row=self.group_row("sources",chat);ctx.guard("archive_manage")
        if bool(row["enabled"])==enabled:return
        if enabled:
            async with tools.tg_scope(ctx,"archive_manage") as cli:
                await self.peer_entity(ctx,cli,chat,"archive_manage");ctx.guard("archive_manage")
                if not self.db.write("UPDATE sources SET enabled=1,archive_started_at=?,last_error='',last_checked_at='' WHERE chat=? AND enabled=0 AND archive_started_at=?",(self.db.utcnow(),chat,row["archive_started_at"])):
                    raise MenuError("来源状态已变化，请重新打开")
        else:self.db.write("UPDATE sources SET enabled=0,last_error='' WHERE chat=?",(chat,))
        self.db.log("archive","机器人"+("启用" if enabled else "暂停")+"来源："+chat)

    async def save_automation(self,event,binding,section,key,values):
        ctx=self.context(event,binding);kind="schedule" if section=="schedules" else "forward"
        old=self.group_row(section,key) if key else None
        if kind=="schedule":
            a=tools.ScheduleSave.model_validate(values)
            cron=self.module.automation_store.validate_cron(a.cron)
            self.module.automation_store.next_runs(cron,self.db.settings()["timezone"],1)
        else:
            a=tools.RuleSave.model_validate(values)
            if a.source==a.target:raise MenuError("来源与目标不能相同")
            try:re.compile(a.include);re.compile(a.exclude)
            except re.error:raise MenuError("匹配正则格式错误") from None
        async with tools.tg_scope(ctx,"automation_manage") as cli:
            dest=await self.peer_entity(ctx,cli,a.target,"automation_manage")
            if kind=="forward":src=await self.peer_entity(ctx,cli,a.source,"automation_manage")
            ctx.guard("automation_manage")
            if key and self.group_row(section,key)!=old:raise MenuError("任务已变化，请重新打开编辑")
            rid=key or secrets.token_hex(8);title=str(utils.get_display_name(dest))[:150]
            if kind=="schedule":
                self.db.write("""INSERT INTO schedules(id,name,target,message,cron,enabled,target_title) VALUES(?,?,?,?,?,0,?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name,target=excluded.target,message=excluded.message,cron=excluded.cron,enabled=0,target_title=excluded.target_title""",(rid,a.name,a.target,a.message,cron,title))
            else:
                self.db.write("""INSERT INTO rules(id,name,source,target,include,exclude,prefix,enabled,source_title,target_title) VALUES(?,?,?,?,?,?,?,0,?,?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name,source=excluded.source,target=excluded.target,include=excluded.include,exclude=excluded.exclude,prefix=excluded.prefix,enabled=0,source_title=excluded.source_title,target_title=excluded.target_title""",(rid,a.name,a.source,a.target,a.include,a.exclude,a.prefix,str(utils.get_display_name(src))[:150],title))
            self.db.log(kind,"机器人保存暂停的任务："+rid)

    async def history_start(self,event,binding,values):
        ctx=self.context(event,binding);a=tools.HistoryStart.model_validate(values)
        lo,hi=tools._dates(a.start,a.end);self.group_row("sources",a.chat)
        async with tools.tg_scope(ctx,"archive_manage") as cli:
            await self.peer_entity(ctx,cli,a.chat,"archive_manage");ctx.guard("archive_manage")
            return await self.module.backfill(self.module.Backfill(chat=a.chat,start=lo,end=hi,limit=a.limit))

    async def history_retry(self,event,binding,key):
        ctx=self.context(event,binding);row=self.group_row("history",key)
        if key.startswith("legacy-") or row["scan_limit"]>1000:raise MenuError("旧版任务或超过同步上限")
        tools._dates(row["start"],row["end"])
        async with tools.tg_scope(ctx,"archive_manage") as cli:
            await self.peer_entity(ctx,cli,row["chat"],"archive_manage");ctx.guard("archive_manage")
            return await self.module.history_retry(key)

    @staticmethod
    def log_safe(value,limit=1200):
        from .engine import diagnostic_label
        raw=str(value or "")
        # Redact before truncating; never expose a clipped credential prefix.
        size=max(1,len(raw))
        text=diagnostic_label(tools.safe_text(raw,size),size)
        text=re.sub(r"(?:/data|/downloads|/archives|/vol[^/\s]*)/[^\s<>]+","[路径已隐藏]",text)
        return text[:limit]+("（内容较长，已截断）" if len(text)>limit else "")

    def format_log(self,row,tz):
        kinds={"account":"账号连接","auth":"账号认证","archive":"聊天归档","download":"下载中心","forward":"自动转发","schedule":"定时任务","system":"系统运行","maintenance":"存储维护","workspace":"工作空间","config":"配置管理","bot":"机器人","telegram":"Telegram","ai":"AI 问答","mcp":"MCP"}
        levels={"info":"信息","warning":"警告","error":"错误"}
        states={"sent":"成功","uncertain":"结果待确认","sending":"执行中","failed":"失败"}
        stamp=str(row.get("date") or "")
        try:
            parsed=datetime.fromisoformat(stamp.replace("Z","+00:00"))
            if parsed.tzinfo is None:parsed=parsed.replace(tzinfo=timezone.utc)
            local=parsed.astimezone(ZoneInfo(tz))
            stamp=local.strftime("%Y/%m/%d %H:%M:%S")+("."+f"{local.microsecond//1000:03d}" if "." in stamp else "")
        except (ValueError,TypeError,KeyError):stamp="—"
        kind=kinds.get(row.get("kind"),"系统运行")
        level=levels.get(row.get("level"),"信息")
        state=states.get(row.get("status"))
        text=f"{stamp} · {kind} · {level}"+(f"（{state}）" if state else "")
        # Structured runtime task context is safe for this authorized manual
        # menu, but always sanitize values (including private/Bot peer names).
        if row.get("task_id"):text+="\n任务："+self.log_safe(row.get("name") or row["task_id"],120)
        for label,key in (("来源","source"),("目标","target")):
            if row.get(key) or row.get(key+"_title"):
                text+="\n"+label+"："+self.log_safe(row.get(key+"_title") or row.get(key),120)
                if row.get(key+"_title") and row.get(key):text+=" ("+self.log_safe(row[key],40)+")"
        if row.get("detail"):text+="\n"+self.log_safe(row["detail"])
        return text

    async def log_long_page(self,event,binding,offset):
        if type(offset) is not int or offset<0:raise MenuError("无效日志页")
        result=self.module.log_maintenance.unified_page(kind="all",page=offset+1,page_size=1)
        offset=result["page"]-1
        body=self.format_log(result["items"][0],result["timezone"]) if result["items"] else "暂无记录"
        choices=[]
        if offset>0:choices.append(self.button("上一条","long_log",offset=offset-1))
        if offset+1<result["total"]:choices.append(self.button("下一条","long_log",offset=offset+1))
        await self.reply(event,binding,"最近运行日志\n"+body+"\n共 "+str(result["total"])+" 项；当前 "+str(offset+1),([choices] if choices else [])+[self.home_button()],temporary=True)

    async def refresh(self,event,binding,section,key=None,epoch=None):
        group=self.temp_groups.get(binding)
        if not group or group["feature"]!=section or (epoch is not None and group["epoch"]!=epoch):return
        if key is None:await self.page(event,binding,section)
        else:await self.detail(event,binding,section,key,temporary=True)

    async def page(self,event,binding,section,offset=0):
        if section not in MENUS or type(offset) is not int or offset<0 or (section!="logs" and offset>5000):raise MenuError("无效菜单")
        choices=[];ctx=self.context(event,binding)
        epoch=self.temp_groups.get(binding,{}).get("epoch")
        if section=="status":
            result=await tools.execute(ctx,"system_status",{})
            if self.temp_groups.get(binding,{}).get("epoch")!=epoch:return
            text="运行状态\n版本："+str(result["version"])+"\n个人账号："+("已连接" if result["personal_connected"] else "未连接")+"\n机器人："+("已连接" if result["bot_connected"] else "未连接")+"\n待归档："+str(result["pending_archive_messages"])+" 条\n消息归档间隔："+str(result["archive_interval_minutes"])+" 分钟\n采集来源："+str(self.db.rows("SELECT count(*) n FROM sources")[0]["n"])+"\n待下载："+str(result["waiting_downloads"])+"\n转发总开关："+("开启" if result["forward_master"] else "关闭")+"\n定时总开关："+("开启" if result["schedule_master"] else "关闭")
            await self.reply(event,binding,text,[self.home_button()],temporary=True);return
        step=LOG_PAGE if section=="logs" else PAGE
        if section=="logs":
            result=self.module.log_maintenance.unified_page(kind="all",page=offset//step+1,page_size=step)
            items=result["items"];text="最近运行日志\n"+"\n\n".join(self.format_log(x,result["timezone"]) for x in items)
            offset=(result["page"]-1)*step
        elif section=="sources":
            rows=self.module.source_snapshot();result={"total":len(rows)};items=rows[offset:offset+PAGE];text="实时采集来源"
        elif section in ("schedules","forwarding"):
            table="schedules" if section=="schedules" else "rules"
            result={"total":self.db.rows("SELECT count(*) n FROM "+table)[0]["n"]}
            items=self.db.rows("SELECT id,name,enabled FROM "+table+" ORDER BY name,id LIMIT ? OFFSET ?",(PAGE,offset));text=MENUS[section]+"（总开关设置请见网页）"
        elif section=="history":
            result={"total":self.db.rows("SELECT count(*) n FROM archive_tasks")[0]["n"]}
            items=self.db.rows("SELECT id,title,status FROM archive_tasks ORDER BY created DESC,id LIMIT ? OFFSET ?",(PAGE,offset));text="手动历史同步（不自动补采）"
        else:
            where=" WHERE account='link' OR (peer GLOB '-[0-9]*' AND peer NOT GLOB '*[^0-9-]*') OR (account='bot' AND peer=?)"
            owner=str(binding[1]);total=self.db.rows("SELECT count(*) n FROM jobs"+where,(owner,))[0]["n"]
            rows=self.db.rows("SELECT * FROM jobs"+where+" ORDER BY created DESC,id LIMIT ? OFFSET ?",(owner,PAGE,offset))
            items=[tools.safe_job(r) for r in rows];result={"total":total,"items":items};text="下载管理（不删除文件、清理记录）"
        if section!="logs":
            for row in items:
                key=row.get("chat") if section=="sources" else row["id"]
                title=self.safe(row.get("title") or row.get("name") or key,45)
                state=row.get("status") or ("已启用" if row.get("enabled") else "已暂停")
                choices.append([self.button(title+" · "+str(state),"detail",section=section,key=key)])
            if section!="downloads":choices.append([self.button("添加"+({"sources":"来源","schedules":"定时任务","forwarding":"转发规则","history":"历史任务"}[section]),"form",section=section,key=None)])
        total=result["total"];text+="\n共 "+str(total)+" 项；当前 "+str(offset+1 if items else 0)+"–"+str(offset+len(items))
        if not items:text+="\n暂无记录"
        nav=[]
        if offset>0:nav.append(self.button("上一页","page",section=section,offset=max(0,offset-step)))
        if offset+step<total and (section=="logs" or offset+step<=5000):nav.append(self.button("下一页","page",section=section,offset=offset+step))
        if nav:choices.append(nav)
        choices.append(self.home_button())
        if section=="logs" and len(text.encode("utf-16-le"))//2>3600:
            # Both entries remain reachable without Telegram truncation.
            # Use a single-entry page for the current offset and following pages.
            return await self.log_long_page(event,binding,offset)
        await self.reply(event,binding,text,choices,temporary=True)

    async def detail(self,event,binding,section,key,*,temporary=True):
        self.guard(event,binding);buttons=[]
        if section=="downloads":
            row=self.job_row(key,binding);safe=tools.safe_job(row)
            text=f"{safe['name']}\n状态：{safe['status']}\n进度：{safe['bytes'] or 0}/{safe['total'] or 0} B"
            actions={"queued":("pause","cancel"),"running":("pause","cancel"),"paused":("resume","cancel"),"failed":("resume","cancel")}.get(row["status"],())
            for action in actions:buttons.append([self.button({"pause":"暂停","resume":"继续 / 重试","cancel":"取消下载"}[action],"job",key=key,action=action,status=row["status"])])
        else:
            row=self.group_row(section,key)
            if section=="sources":
                text=f"{self.safe(row['title'])} ({row['chat']})\n状态："+("已开启" if row["enabled"] else "已暂停")+f"\n保留天数：{row['retention_days']}\n关键词：{self.safe(row['keyword']) or '全部'}"
                buttons=[[self.button("编辑","form",section=section,key=key),self.button("暂停" if row["enabled"] else "开启","source_toggle",key=key,enabled=not bool(row["enabled"]))],[self.button("移除（保留归档）","confirm_remove",key=key)]]
            elif section=="history":
                text=f"{self.safe(row['title'])} ({row['chat']})\n{row['start']} 至 {row['end']}\n状态：{row['status']}\n扫描上限：{row['scan_limit']}"
                if row["status"] in ("failed","interrupted"):buttons.append([self.button("重试历史同步","confirm_history_retry",key=key)])
            else:
                text=f"{self.safe(row['name'])}\n目标：{self.safe(row.get('target_title'))} ({row['target']})\n状态："+("已启用" if row["enabled"] else "已暂停")
                if section=="schedules":text+="\n计划："+self.safe(row["cron"])+"\n发送内容："+self.safe(row["message"],500)
                else:text+="\n来源："+self.safe(row.get("source_title"))+" ("+row["source"]+")"
                buttons=[[self.button("编辑","form",section=section,key=key),self.button("暂停" if row["enabled"] else "启用","confirm_automation",section=section,key=key,action="pause" if row["enabled"] else "enable")]]
                if section=="schedules":buttons.append([self.button("立即执行","confirm_automation",section=section,key=key,action="run")])
        buttons.append([self.button("返回列表","page",section=section,offset=0),self.button("主菜单","home")]);await self.reply(event,binding,text,buttons,temporary=temporary)

    def fields(self,section,key):
        if section=="sources":return [("chat","会话数字 ID",32,False),("title","显示名称",150,True),("keyword","关键词",200,True)] if not key else [("title","显示名称",150,False),("keyword","关键词",200,True)]
        if section=="schedules":return [("name","任务名称",100,False),("target","目标会话数字 ID",32,False),("cron","Cron（例如 0 9 * * *）",128,False),("message","实际发送内容",4096,False)]
        if section=="forwarding":return [("name","规则名称",100,False),("source","来源会话数字 ID",32,False),("target","目标会话数字 ID",32,False),("include","包含正则",200,True),("exclude","排除正则",200,True),("prefix","消息前缀",300,True)]
        if section=="history" and not key:return [("chat","已添加来源数字 ID",32,False),("start","开始日期 YYYY-MM-DD",10,False),("end","结束日期 YYYY-MM-DD（最多31天）",10,False),("limit","扫描上限 1–1000",4,False)]
        raise MenuError("无效输入")

    async def form(self,event,binding,section,key):
        old=self.group_row(section,key) if key else None
        form={"section":section,"key":key,"old":old,"fields":self.fields(section,key),"values":{},"expires":time.monotonic()+TTL}
        while len(self.forms)>=MAX_FORMS:self.forms.pop(next(iter(self.forms)))
        self.forms[binding]=form;await self.prompt(event,binding,form)

    async def prompt(self,event,binding,form):
        name,label,_,optional=form["fields"][len(form["values"])]
        hint="回复这条消息输入，也可发送 /input 内容；/cancel 取消。"
        if optional:hint+=" 可发送 - 留空。"
        if form["old"] is not None:hint+=" 发送 = 保留当前值。"
        form["message"]=await self.reply(event,binding,"请输入："+label+"\n"+hint,force=True)
        form["expires"]=time.monotonic()+TTL

    async def input(self,event,binding,form,value):
        self.guard(event,binding)
        name,label,limit,optional=form["fields"][len(form["values"])]
        if value.strip()=="=" and form["old"] is not None:value=str(form["old"].get(name,""))
        elif value.strip()=="-" and optional:value=""
        if name!="message":value=value.strip()
        if len(value)>limit or (not optional and not value.strip()):
            await self.reply(event,binding,"输入为空或超过长度限制，请重试。")
            await self.prompt(event,binding,form);return
        if name in ("chat","source","target") and not PEER.fullmatch(value):
            await self.reply(event,binding,"请输入会话数字 ID（群组/频道为负数，个人/Bot 为正数）。")
            await self.prompt(event,binding,form);return
        if name=="limit":
            if not value.isdecimal() or not 1<=int(value)<=1000:
                await self.reply(event,binding,"请输入 1–1000 的整数。");await self.prompt(event,binding,form);return
            value=int(value)
        # Reject recognizable credentials in Bot-entered configuration.
        if isinstance(value,str) and self.safe(value,len(value))!=value:
            await self.reply(event,binding,"输入包含疑似凭据，请通过网页管理。");await self.prompt(event,binding,form);return
        form["values"][name]=value;form["message"]=None
        if len(form["values"])<len(form["fields"]):await self.prompt(event,binding,form);return
        self.forms.pop(binding,None)
        section=form["section"];key=form["key"];values=form["values"]
        epoch=self.temp_groups.get(binding,{}).get("epoch")
        if section=="history":
            await self.reply(event,binding,f"确认手动历史同步？\n来源：{values['chat']}\n日期：{values['start']} 至 {values['end']}\n扫描上限：{values['limit']} 条",[[self.button("确认同步","history_start",values=values),self.button("取消","home")]],temporary=True)
            return
        if key:
            current=self.group_row(section,key)
            old=form["old"]
            fields=("title","keyword","retention_days","enabled","archive_started_at") if section=="sources" else tuple(old)
            if any(current.get(k)!=old.get(k) for k in fields):raise MenuError("配置已变化，请重新打开编辑")
        if section=="sources":
            await self.save_source(event,binding,key,values)
            message="来源配置已保存" if key else "来源已添加，后续实时归档已开启"
        else:
            await self.save_automation(event,binding,section,key,values)
            message="任务已保存为暂停状态。请在详情中明确确认启用。"
        await self.reply(event,binding,message)
        await self.refresh(event,binding,section,key,epoch)

    async def confirm_automation(self,event,binding,section,key,action):
        row=self.group_row(section,key);epoch=self.temp_groups.get(binding,{}).get("epoch")
        if action=="pause":
            self.guard(event,binding)
            table="schedules" if section=="schedules" else "rules"
            self.db.write("UPDATE "+table+" SET enabled=0 WHERE id=?",(key,))
            self.db.log("schedule" if section=="schedules" else "forward","机器人暂停任务："+key)
            await self.reply(event,binding,"任务已暂停。");await self.refresh(event,binding,section,key,epoch);return
        if action not in ("run","enable") or (action=="run" and section!="schedules"):raise MenuError("无效操作")
        text="真实立即发送（不改变任务开关）" if action=="run" else "启用自动发送任务（总开关不变）"
        text+=f"\n任务：{self.safe(row['name'])}\n目标：{self.safe(row.get('target_title'))} ({row['target']})"
        if section=="schedules":
            message=str(row["message"])
            if self.safe(message,len(message))!=message:raise MenuError("消息包含疑似凭据，请通过网页查看并确认操作")
            text+="\n计划："+self.safe(row["cron"])+"\n实际发送内容：\n"+message
        else:text+="\n来源："+self.safe(row.get("source_title"))+" ("+row["source"]+")\n包含："+self.safe(row["include"])+"\n排除："+self.safe(row["exclude"])+"\n前缀："+self.safe(row["prefix"])
        await self.text(event,binding,text,temporary_part=True)
        await self.reply(event,binding,"确认以上完整目标与内容？",[[self.button("确认实际发送" if action=="run" else "确认启用","automation",section=section,key=key,action=action,snapshot=row),self.button("取消","home")]],temporary=True)

    async def automation(self,event,binding,section,key,action,snapshot,token):
        row=self.group_row(section,key);ctx=self.context(event,binding);epoch=self.temp_groups.get(binding,{}).get("epoch")
        if row!=snapshot:raise MenuError("任务配置已变化，请重新打开预览")
        kind="schedule" if section=="schedules" else "forward"
        async with tools.tg_scope(ctx,"message_send") as cli:
            target=await self.peer_entity(ctx,cli,row["target"],"message_send")
            if kind=="forward":await self.peer_entity(ctx,cli,row["source"],"message_send")
            if kind=="schedule":self.module.automation_store.next_runs(row["cron"],self.db.settings()["timezone"],1)
            tools.check_client(ctx,cli,"message_send")
            if row!=self.group_row(section,key):raise MenuError("任务配置已变化，请重新打开预览")
            if action=="enable":
                table="schedules" if kind=="schedule" else "rules"
                self.db.write("UPDATE "+table+" SET enabled=1 WHERE id=?",(key,))
                self.db.log(kind,"机器人明确确认启用任务："+key)
                answer="任务已启用；总开关保持原状。"
            elif action=="run" and kind=="schedule":
                dispatch_key="sched:"+key+":bot-"+token
                if not self.db.reserve(dispatch_key,"schedule"):raise MenuError("该发送已处理，请检查目标会话")
                try:
                    self.module.log_maintenance.dispatch_snapshot(dispatch_key,"schedule",task_id=key,name=row["name"],target=row["target"],target_title=row.get("target_title",""))
                    tools.check_client(ctx,cli,"message_send")
                except BaseException:
                    self.db.finish(dispatch_key,"failed","机器人手动发送未执行")
                    raise
                try:
                    msg=await asyncio.wait_for(cli.send_message(target,row["message"],parse_mode=None,link_preview=False),20)
                    if not getattr(msg,"id",None):raise RuntimeError("No Telegram acknowledgement")
                except BaseException:
                    self.db.finish(dispatch_key,"uncertain","机器人手动发送结果未确认，不会自动重发")
                    self.db.log("schedule","机器人手动发送结果未确认："+key,"warning")
                    answer="发送结果未确认，请先核实目标会话；不会自动重发。"
                    if not isinstance(sys.exc_info()[1],Exception):raise
                else:
                    self.db.finish(dispatch_key,"sent");self.db.log("schedule","机器人手动定时任务发送成功："+key)
                    answer="已真实发送，Telegram 确认消息 #"+str(msg.id)
            else:raise MenuError("无效操作")
        await self.reply(event,binding,answer)
        await self.refresh(event,binding,section,key,epoch)

    async def dispatch(self,event,binding,action,args,token):
        self.guard(event,binding)
        epoch=self.temp_groups.get(binding,{}).get("epoch")
        if action=="home":
            epoch=await self.switch(binding,"home")
            if self.temp_groups.get(binding,{}).get("epoch")==epoch:await self.home(event,binding)
        elif action=="ai":await self.ai_intro(event,binding)
        elif action=="select_model":
            from app import ai_service
            self.model_owner(event,binding)
            try:ai_service.activate_model(self.db.WORKSPACE_ID,args["profile_id"])
            except (ai_service.AIError,mcp_store.AccessError) as exc:raise MenuError(str(exc)) from None
            await self.model_menu(event,binding)
        elif action=="page":
            epoch=await self.switch(binding,args["section"])
            if self.temp_groups.get(binding,{}).get("epoch")==epoch:self.cancel(binding);await self.page(event,binding,**args)
        elif action=="detail":
            epoch=await self.switch(binding,args["section"])
            if self.temp_groups.get(binding,{}).get("epoch")==epoch:self.cancel(binding);await self.detail(event,binding,**args,temporary=True)
        elif action=="long_log":
            epoch=await self.switch(binding,"logs")
            if self.temp_groups.get(binding,{}).get("epoch")==epoch:await self.log_long_page(event,binding,**args)
        elif action=="form":
            epoch=await self.switch(binding,args["section"])
            if self.temp_groups.get(binding,{}).get("epoch")==epoch:self.cancel(binding);await self.form(event,binding,**args)
        elif action=="source_toggle":
            await self.toggle_source(event,binding,args["key"],args["enabled"])
            await self.reply(event,binding,"来源已开启。" if args["enabled"] else "来源已暂停。")
            await self.refresh(event,binding,"sources",args["key"],epoch)
        elif action=="confirm_remove":
            row=self.group_row("sources",args["key"]);snapshot={k:row[k] for k in ("chat","title","keyword","retention_days","enabled","archive_started_at")}
            await self.reply(event,binding,f"确认移除 {self.safe(row['title'])} ({row['chat']})？仅停止采集并移除来源，保留全部归档。",[[self.button("确认移除","remove",key=args["key"],snapshot=snapshot),self.button("取消","home")]],temporary=True)
        elif action=="remove":
            row=self.group_row("sources",args["key"])
            if any(row[k]!=v for k,v in args["snapshot"].items()):raise MenuError("来源配置已变化，请重新确认")
            self.guard(event,binding);await self.module.source_remove(args["key"],self.module.RemoveSource(erase=False))
            await self.reply(event,binding,"已移除来源，已有归档保留。")
            await self.refresh(event,binding,"sources",epoch=epoch)
        elif action=="job":
            row=self.job_row(args["key"],binding)
            if row["status"]!=args["status"]:raise MenuError("任务状态已变化，请重新查看")
            self.guard(event,binding);await self.module.job_action(row["id"],self.module.JobAction(action=args["action"]))
            await self.reply(event,binding,"下载任务操作已提交。")
            await self.refresh(event,binding,"downloads",row["id"],epoch)
        elif action=="history_start":
            result=await self.history_start(event,binding,args["values"])
            await self.reply(event,binding,"历史同步任务已"+("存在" if result.get("reused") else "创建")+"："+str(result["id"]))
            await self.refresh(event,binding,"history",epoch=epoch)
        elif action=="confirm_history_retry":
            row=self.group_row("history",args["key"])
            await self.reply(event,binding,f"确认重新同步 {self.safe(row['title'])} ({row['chat']}) 的 {row['start']} 至 {row['end']}？",[[self.button("确认同步","history_retry",key=row["id"]),self.button("取消","home")]],temporary=True)
        elif action=="history_retry":
            result=await self.history_retry(event,binding,args["key"])
            await self.reply(event,binding,"已重新提交历史同步："+str(result["id"]))
            await self.refresh(event,binding,"history",epoch=epoch)
        elif action=="confirm_automation":await self.confirm_automation(event,binding,**args)
        elif action=="automation":await self.automation(event,binding,**args,token=token)
        else:raise MenuError("无效操作")
