"""Explicit private Bot menus. Not an AI actor and no model calls.

All operations use the current workspace's services; callbacks are short,
single-use, expiring capabilities bound to the exact bot, sender and message.
"""
import asyncio, hashlib, re, secrets, sys, time
from telethon import Button, functions, types, utils
from app import mcp_tools as tools, mcp_store, workspaces

COMMANDS=[
    ("ai","AI 问答"),("start","TG Hub 主菜单"),("sources","采集来源"),
    ("schedules","定时任务"),("forwarding","转发规则"),("downloads","下载任务"),
    ("history","历史同步"),("status","运行状态"),("logs","运行日志"),
    ("cancel","取消当前操作"),
]
TTL=300
PAGE=6
MAX_TOKENS=512
MAX_FORMS=32
GROUP=re.compile(r"-[1-9]\d{0,18}")
MENUS={"sources":"采集来源","schedules":"定时任务","forwarding":"转发规则","downloads":"下载任务","history":"历史同步","status":"运行状态","logs":"运行日志"}

class MenuError(Exception):pass

class BotMenu:
    def __init__(self,engine):
        self.engine=engine;self.tokens={};self.forms={};self.registration_key=None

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

    async def register(self,*,explicit=False):
        """At connection/config transition, not per incoming message/tick."""
        e=self.engine;cfg=self.db.settings();identity=e.bot_identity or {}
        if not e.bot or not identity.get("id") or e.bot_status!="已连接":return
        key=(id(e.bot),str(identity["id"]),tuple(sorted(cfg["allowed_ids"])),tuple(COMMANDS))
        if self.registration_key==key:return
        if self.registration_key is not None:
            self.tokens.clear();self.forms.clear()
        self.registration_key=key # /start may retry a prior registration failure
        try:
            await asyncio.wait_for(e.bot(functions.bots.SetBotCommandsRequest(scope=types.BotCommandScopeDefault(),lang_code="",commands=[types.BotCommand(command=c,description=d) for c,d in COMMANDS])),12)
        except asyncio.CancelledError:raise
        except Exception:
            # Do not keep retrying every manage tick; explicit /start retries.
            self.registration_failed=True
        else:self.registration_failed=False

    async def reply(self,event,binding,text,choices=None,*,force=False):
        self.guard(event,binding);self.prune()
        ids=[];buttons=None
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
            send=getattr(event,"respond",None) if getattr(event,"data",None) is not None else None
            send=send or event.reply
            message=await send(text,buttons=buttons,parse_mode=None,link_preview=False)
            mid=getattr(message,"id",None)
            if not mid:
                for token in ids:self.tokens.pop(token,None)
                return None
            for token in ids:
                if token in self.tokens:self.tokens[token]["message"]=mid
            return mid
        except BaseException:
            for token in ids:self.tokens.pop(token,None)
            raise

    async def text(self,event,binding,text):
        # Split the exact confirmed outgoing text when needed. No formatting,
        # link previews or arbitrary executable command interpretation.
        for start in range(0,len(text),1800):await self.reply(event,binding,text[start:start+1800])

    def button(self,label,verb,**args):return (label,verb,args)
    def home_button(self):return [self.button("主菜单","home")]

    def cancel(self,binding):
        self.forms.pop(binding,None)
        for k,v in list(self.tokens.items()):
            if v["binding"]==binding:self.tokens.pop(k,None)

    async def home(self,event,binding):
        self.cancel(binding)
        rows=[[self.button("AI 问答","ai")]]
        keys=list(MENUS)
        for i in range(0,len(keys),2):rows.append([self.button(MENUS[k],"page",section=k,offset=0) for k in keys[i:i+2]])
        await self.reply(event,binding,"TG Hub 已连接。点击菜单管理当前工作空间，或直接发送文件、图片、视频、音频或下载链接。群组/频道操作受 Telegram 权限与内容保护限制。",rows)

    async def handle_message(self,event):
        text=(event.raw_text or "").strip()
        match=re.match(r"^/([a-z_]+)(?:@([A-Za-z0-9_]+))?(?:\s+(.*))?$",text,re.S)
        cmd=match[1] if match else None
        if match and match[2] and match[2].lower()!=str((self.engine.bot_identity or {}).get("username","")).lower():return False
        binding=self.binding(event)
        if not binding:
            # Legacy /start help is generic, never reveals workspace state.
            if cmd=="start":
                await event.reply("TG Hub 已连接。发送文件、图片、视频、音频，或粘贴下载链接。确认后保存到 NAS。",parse_mode=None,link_preview=False)
                return True
            return cmd in MENUS or cmd in ("menu","cancel","input")
        self.prune()
        try:
            if cmd in ("start","menu"):
                if cmd=="start":
                    if getattr(self,"registration_failed",False):self.registration_key=None
                    await self.register(explicit=True)
                await self.home(event,binding);return True
            if cmd in MENUS:
                self.cancel(binding)
                await self.page(event,binding,cmd,0);return True
            if cmd=="cancel":
                self.cancel(binding);await self.reply(event,binding,"已取消当前输入。",[self.home_button()]);return True
            form=self.forms.get(binding)
            replyid=getattr(event,"reply_to_msg_id",None) or getattr(event.message,"reply_to_msg_id",None)
            if cmd=="input" or (form and replyid==form.get("message")):
                if not form:await self.reply(event,binding,"没有待输入操作，请先打开菜单。",[self.home_button()]);return True
                value=(match[3] or "") if cmd=="input" else (event.raw_text or "")
                await self.input(event,binding,form,value);return True
            return False
        except (MenuError,tools.ToolError) as ex:
            if self.binding(event)==binding:await self.reply(event,binding,str(ex),[self.home_button()])
            return True
        except asyncio.CancelledError:raise
        except Exception:
            if self.binding(event)==binding:await self.reply(event,binding,"操作未完成，请检查连接或配置。目前未确认的发送不会自动重试。",[self.home_button()])
            return True

    async def callback(self,event):
        binding=self.binding(event);self.prune()
        try:token=event.data.decode()[3:]
        except (UnicodeError,AttributeError):return
        entry=self.tokens.get(token)
        if not binding or not entry or entry["binding"]!=binding or entry["message"]!=getattr(event,"message_id",None):
            await event.answer("选择已失效，请重新打开菜单",alert=True);return
        self.tokens.pop(token,None) # consume before any await, including sends
        await event.answer()
        try:
            self.guard(event,binding)
            await self.dispatch(event,binding,entry["action"],entry["args"],token)
        except (MenuError,tools.ToolError) as ex:
            if self.binding(event)==binding:await self.reply(event,binding,str(ex),[self.home_button()])
        except asyncio.CancelledError:raise
        except Exception:
            if self.binding(event)==binding:await self.reply(event,binding,"操作未完成，请检查连接或配置。未确认的发送不会自动重试。",[self.home_button()])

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
        if not all(isinstance(x,str) and GROUP.fullmatch(x) for x in peers):raise MenuError("该项目不属于群组/频道")
        return row

    def job_row(self,key,binding):
        rows=self.db.rows("SELECT * FROM jobs WHERE id=?",(key,))
        if not rows:raise MenuError("下载任务不存在")
        row=rows[0]
        if not (row["account"]=="link" or GROUP.fullmatch(str(row["peer"])) or (row["account"]=="bot" and str(row["peer"])==str(binding[1]))):
            raise MenuError("下载任务不属于当前授权范围")
        return row

    async def page(self,event,binding,section,offset=0):
        if section not in MENUS or not 0<=offset<=5000:raise MenuError("无效菜单")
        choices=[];ctx=self.context(event,binding)
        if section=="status":
            result=await tools.execute(ctx,"system_status",{})
            text="运行状态\n版本："+str(result["version"])+"\n个人账号："+("已连接" if result["personal_connected"] else "未连接")+"\n机器人："+("已连接" if result["bot_connected"] else "未连接")+"\n待归档："+str(result["pending_archive_messages"])+" 条\n消息归档间隔："+str(result["archive_interval_minutes"])+" 分钟\n群组/频道来源："+str(result["sources"])+"\n待下载："+str(result["waiting_downloads"])+"\n转发总开关："+("开启" if result["forward_master"] else "关闭")+"\n定时总开关："+("开启" if result["schedule_master"] else "关闭")
            await self.reply(event,binding,text,[self.home_button()]);return
        if section=="logs":
            result=await tools.execute(ctx,"logs_search",{"limit":PAGE,"offset":offset})
            items=result["items"];text="最近运行日志\n"+"\n".join(f"{x['date']} · {x['kind']} · {x['level']}\n{self.safe(x['detail'],180)}" for x in items)
        elif section=="sources":
            result=await tools.execute(ctx,"archive_sources",{"limit":PAGE,"offset":offset});items=result["items"];text="实时采集来源"
        elif section in ("schedules","forwarding"):
            kind="schedule" if section=="schedules" else "forward"
            result=await tools.execute(ctx,"automation_list",{"kind":kind,"limit":PAGE,"offset":offset});items=result["items"];text=MENUS[section]+"（总开关设置请见网页）"
        elif section=="history":
            result=await tools.execute(ctx,"archive_history_tasks",{"limit":PAGE,"offset":offset});items=result["items"];text="手动历史同步（不自动补采）"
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
        if offset>0:nav.append(self.button("上一页","page",section=section,offset=max(0,offset-PAGE)))
        if offset+PAGE<total and offset+PAGE<=5000:nav.append(self.button("下一页","page",section=section,offset=offset+PAGE))
        if nav:choices.append(nav)
        choices.append(self.home_button());await self.reply(event,binding,text,choices)

    async def detail(self,event,binding,section,key):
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
        buttons.append([self.button("返回列表","page",section=section,offset=0),self.button("主菜单","home")]);await self.reply(event,binding,text,buttons)

    def fields(self,section,key):
        if section=="sources":return [("chat","群组/频道数字 ID",32,False),("title","显示名称",150,True),("keyword","关键词",200,True)] if not key else [("title","显示名称",150,False),("keyword","关键词",200,True)]
        if section=="schedules":return [("name","任务名称",100,False),("target","目标群组/频道数字 ID",32,False),("cron","Cron（例如 0 9 * * *）",128,False),("message","实际发送内容",4096,False)]
        if section=="forwarding":return [("name","规则名称",100,False),("source","来源群组/频道数字 ID",32,False),("target","目标群组/频道数字 ID",32,False),("include","包含正则",200,True),("exclude","排除正则",200,True),("prefix","消息前缀",300,True)]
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
        if name in ("chat","source","target") and not GROUP.fullmatch(value):
            await self.reply(event,binding,"请输入群组或频道数字 ID（负数）。")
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
        if section=="history":
            await self.reply(event,binding,f"确认手动历史同步？\n来源：{values['chat']}\n日期：{values['start']} 至 {values['end']}\n扫描上限：{values['limit']} 条",[[self.button("确认同步","history_start",values=values),self.button("取消","home")]])
            return
        if key:
            current=self.group_row(section,key)
            old=form["old"]
            fields=("title","keyword","retention_days","enabled","archive_started_at") if section=="sources" else tuple(old)
            if any(current.get(k)!=old.get(k) for k in fields):raise MenuError("配置已变化，请重新打开编辑")
        if section=="sources":
            if key:values["chat"]=key
            await self.execute(event,binding,"archive_source_edit" if key else "archive_source_add",**values)
            message="来源配置已保存" if key else "来源已添加，后续实时归档已开启"
        else:
            if key:values["id"]=key
            await self.execute(event,binding,"automation_save_schedule" if section=="schedules" else "automation_save_rule",**values)
            message="任务已保存为暂停状态。请在详情中明确确认启用。"
        await self.reply(event,binding,message,[[self.button("返回列表","page",section=section,offset=0)],self.home_button()])

    async def confirm_automation(self,event,binding,section,key,action):
        row=self.group_row(section,key)
        if action=="pause":
            await self.execute(event,binding,"automation_pause",kind="schedule" if section=="schedules" else "forward",id=key)
            await self.detail(event,binding,section,key);return
        if action not in ("run","enable") or (action=="run" and section!="schedules"):raise MenuError("无效操作")
        text="真实立即发送（不改变任务开关）" if action=="run" else "启用自动发送任务（总开关不变）"
        text+=f"\n任务：{self.safe(row['name'])}\n目标：{self.safe(row.get('target_title'))} ({row['target']})"
        if section=="schedules":
            message=str(row["message"])
            if self.safe(message,len(message))!=message:raise MenuError("消息包含疑似凭据，请通过网页查看并确认操作")
            text+="\n计划："+self.safe(row["cron"])+"\n实际发送内容：\n"+message
        else:text+="\n来源："+self.safe(row.get("source_title"))+" ("+row["source"]+")\n包含："+self.safe(row["include"])+"\n排除："+self.safe(row["exclude"])+"\n前缀："+self.safe(row["prefix"])
        await self.text(event,binding,text)
        await self.reply(event,binding,"确认以上完整目标与内容？",[[self.button("确认实际发送" if action=="run" else "确认启用","automation",section=section,key=key,action=action,snapshot=row),self.button("取消","home")]])

    async def automation(self,event,binding,section,key,action,snapshot,token):
        row=self.group_row(section,key);ctx=self.context(event,binding)
        if row!=snapshot:raise MenuError("任务配置已变化，请重新打开预览")
        kind="schedule" if section=="schedules" else "forward"
        async with tools.tg_scope(ctx,"message_send") as cli:
            target=await tools.entity(ctx,cli,row["target"],"message_send")
            if kind=="forward":await tools.entity(ctx,cli,row["source"],"message_send")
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
        await self.reply(event,binding,answer,[[self.button("返回列表","page",section=section,offset=0)],self.home_button()])

    async def dispatch(self,event,binding,action,args,token):
        self.guard(event,binding)
        if action=="home":await self.home(event,binding)
        elif action=="ai":await self.reply(event,binding,"使用 /ai 问题 发起问答；AI 权限在网页单独设置。点击菜单不会调用模型。",[self.home_button()])
        elif action=="page":await self.page(event,binding,**args)
        elif action=="detail":await self.detail(event,binding,**args)
        elif action=="form":await self.form(event,binding,**args)
        elif action=="source_toggle":
            self.group_row("sources",args["key"])
            await self.execute(event,binding,"archive_source_toggle",chat=args["key"],enabled=args["enabled"])
            await self.detail(event,binding,"sources",args["key"])
        elif action=="confirm_remove":
            row=self.group_row("sources",args["key"]);snapshot={k:row[k] for k in ("chat","title","keyword","retention_days","enabled","archive_started_at")}
            await self.reply(event,binding,f"确认移除 {self.safe(row['title'])} ({row['chat']})？仅停止采集并移除来源，保留全部归档。",[[self.button("确认移除","remove",key=args["key"],snapshot=snapshot),self.button("取消","home")]])
        elif action=="remove":
            row=self.group_row("sources",args["key"])
            if any(row[k]!=v for k,v in args["snapshot"].items()):raise MenuError("来源配置已变化，请重新确认")
            self.guard(event,binding);await self.module.source_remove(args["key"],self.module.RemoveSource(erase=False))
            await self.reply(event,binding,"已移除来源，已有归档保留。",[self.home_button()])
        elif action=="job":
            row=self.job_row(args["key"],binding)
            if row["status"]!=args["status"]:raise MenuError("任务状态已变化，请重新查看")
            self.guard(event,binding);await self.module.job_action(row["id"],self.module.JobAction(action=args["action"]))
            await self.detail(event,binding,"downloads",row["id"])
        elif action=="history_start":
            result=await self.execute(event,binding,"archive_history_start",**args["values"])
            await self.reply(event,binding,"历史同步任务已"+("存在" if result.get("reused") else "创建")+"："+str(result["id"]),[self.home_button()])
        elif action=="confirm_history_retry":
            row=self.group_row("history",args["key"])
            await self.reply(event,binding,f"确认重新同步 {self.safe(row['title'])} ({row['chat']}) 的 {row['start']} 至 {row['end']}？",[[self.button("确认同步","history_retry",key=row["id"]),self.button("取消","home")]])
        elif action=="history_retry":
            result=await self.execute(event,binding,"archive_history_retry",id=args["key"])
            await self.reply(event,binding,"已重新提交历史同步："+str(result["id"]),[self.home_button()])
        elif action=="confirm_automation":await self.confirm_automation(event,binding,**args)
        elif action=="automation":await self.automation(event,binding,**args,token=token)
        else:raise MenuError("无效操作")
