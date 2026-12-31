"""Explicit, one-use real automation tests. Preparation never sends messages."""
import asyncio, hashlib, json, re, secrets, time
from telethon import utils,types
from . import db,automation_store
from .engine import (UserError,source_ref,peer_ref,parse_message_link,archive_access_reason,
                     restricted,regex_match,diagnostic_label,diagnostic_reason,diagnostic_type,
                     download_kinds,LABELS,meta,size_label)

TTL=180
SCAN_LIMIT=50
SEND_COOLDOWN=10
MAX_PLANS=40

def _peer_id(entity):
    return str(utils.get_peer_id(entity))
def _peer_info(entity):
    return {"id":_peer_id(entity),"title":utils.get_display_name(entity) or _peer_id(entity)}
def _allowed(entity,label):
    if problem:=archive_access_reason(entity):
        raise UserError(label+"："+problem)
def _links(message):
    return [str(getattr(b,"url","")) for row in (getattr(message,"buttons",None) or []) for b in row if getattr(b,"url",None)]
def _prefix_text(message,prefix):
    return (prefix+"\n"+(message.raw_text or "")+"\n"+"\n".join(_links(message))).strip()
def _eligible(message,entity,include,exclude):
    if not message or isinstance(message,(types.MessageEmpty,types.MessageService)):return False
    if getattr(message,"out",False) or restricted(message,entity):return False
    body=message.raw_text or ""
    if not body and not getattr(message,"media",None):return False
    return regex_match(include,body) and not (exclude and regex_match(exclude,body))
def _fingerprint(message):
    media=getattr(message,"media",None)
    document=getattr(media,"document",None);photo=getattr(media,"photo",None)
    data=[message.id,message.raw_text or "",str(getattr(message,"edit_date",None)),
          type(media).__name__,getattr(document,"id",None),getattr(photo,"id",None),
          _links(message),bool(getattr(message,"out",False)),bool(restricted(message))]
    return hashlib.sha256(json.dumps(data,ensure_ascii=False,default=str).encode()).hexdigest()
def _media_summary(message):
    result=[]
    for kind in download_kinds(message):
        name,n=meta(message,kind)
        result.append(f"{LABELS.get(kind,'附件')} · {diagnostic_label(name,160)} · {size_label(n)}")
    if not result and getattr(message,"media",None):result.append("Telegram 消息附件")
    return result

class AutomationTest:
    def __init__(self,engine):
        self.engine=engine;self.plans={};self.lock=asyncio.Lock();self.last_send=None
    def _client(self):
        cli=self.engine.require_user()
        identity=self.engine.user_identity
        if not identity or not identity.get("id"):raise UserError("Telegram 个人账号身份尚未验证")
        cfg=db.settings()
        expected=(cfg["api_id"],cfg["api_hash"],cfg.get("proxy",""),cfg["user_enabled"])
        if not cfg["user_enabled"] or self.engine.user_key!=expected:raise UserError("个人账号配置正在更新，请稍后重试")
        return cli,str(identity["id"]),hashlib.sha256(repr(expected).encode()).hexdigest()
    def _same(self,plan):
        cli,uid,key=self._client()
        if cli is not plan["client"] or uid!=plan["uid"] or key!=plan["user_key"]:
            raise UserError("当前 Telegram 登录状态已变化，请重新准备测试")
        return cli
    async def _entity(self,cli,ref,label):
        entity=await asyncio.wait_for(cli.get_entity(source_ref(ref)),20)
        _allowed(entity,label)
        return entity
    def _trim_plans(self):
        now=time.monotonic()
        for token,p in list(self.plans.items()):
            if p["expires"]<=now:self.plans.pop(token,None)

    async def prepare(self,values,csrf):
        kind=values.get("kind")
        if kind not in ("forward","schedule"):raise UserError("未知测试类型")
        name=str(values.get("name") or "").strip()
        if not name or len(name)>100:raise UserError("请填写有效的任务名称")
        if not values.get("target"):raise UserError("请选择目标会话")
        cli,uid,user_key=self._client()
        target=await self._entity(cli,values["target"],"目标会话")
        plan={"kind":kind,"name":name,"target":_peer_info(target),"client":cli,"uid":uid,
              "user_key":user_key,"csrf":hashlib.sha256(csrf.encode()).hexdigest()}
        if kind=="schedule":
            message=values.get("message") or ""
            if not message.strip() or len(message)>4096:raise UserError("请填写有效的发送内容")
            # Test the exact configured message, not an unrelated test string.
            try:automation_store.validate_cron(values.get("cron",""))
            except ValueError as ex:raise UserError(str(ex)) from None
            plan["body"]=message
            preview={"mode":"立即发送","text":message,"attachments":[]}
        else:
            if not values.get("source"):raise UserError("请选择来源会话")
            source=await self._entity(cli,values["source"],"来源会话")
            if _peer_id(source)==_peer_id(target):raise UserError("来源与目标不能相同")
            include=values.get("include") or "";exclude=values.get("exclude") or "";prefix=values.get("prefix") or ""
            for pattern in (include,exclude):
                if len(pattern)>200:raise UserError("匹配正则过长")
                try:re.compile(pattern)
                except re.error:raise UserError("匹配正则格式错误") from None
            if len(prefix)>300:raise UserError("命令前缀过长")
            ref=str(values.get("message_ref") or "").strip()
            if ref:
                if re.fullmatch(r"[1-9]\d{0,9}",ref) and int(ref)<=2147483647:
                    mid=int(ref)
                else:
                    peer,mid,comment=parse_message_link(ref)
                    if comment:raise UserError("请使用来源会话内的直接消息链接或消息编号")
                    ref_entity=await asyncio.wait_for(cli.get_entity(peer),20)
                    if _peer_id(ref_entity)!=_peer_id(source):raise UserError("指定消息不属于当前来源会话")
                message=await asyncio.wait_for(cli.get_messages(source,ids=mid),20)
                if not message or message.id!=mid or not _eligible(message,source,include,exclude):
                    raise UserError("指定消息不可访问、受保护或不符合转发规则")
            else:
                async def find():
                    async for msg in cli.iter_messages(source,limit=SCAN_LIMIT):
                        if _eligible(msg,source,include,exclude):return msg
                    return None
                message=await asyncio.wait_for(find(),25)
                if message is None:raise UserError(f"最近 {SCAN_LIMIT} 条消息没有可安全转发的匹配项；可指定消息链接或编号")
            plan.update(source=_peer_info(source),mid=message.id,fingerprint=_fingerprint(message),
                        include=include,exclude=exclude,prefix=prefix)
            if prefix:
                outgoing=_prefix_text(message,prefix)
                if not outgoing or len(outgoing)>4096:raise UserError("添加前缀后的消息为空或超过发送长度限制")
                plan["body"]=outgoing
                preview={"mode":"添加前缀后发送文字","text":outgoing,"attachments":[]}
            else:
                preview={"mode":"转发原消息","text":message.raw_text or "（无文字正文）","attachments":_media_summary(message)}
            preview["source"]=plan["source"];preview["source_message_id"]=message.id
        self._same(plan)
        self._trim_plans()
        if len(self.plans)>=MAX_PLANS:self.plans.pop(next(iter(self.plans)),None)
        token=secrets.token_hex(24)
        plan["expires"]=time.monotonic()+TTL;self.plans[token]=plan
        return {"token":token,"expires_in":TTL,"kind":kind,"name":name,"target":plan["target"],**preview}

    async def send(self,token,csrf,confirm):
        if not confirm:raise UserError("请确认实际发送测试消息")
        async with self.lock:
            self._trim_plans();plan=self.plans.get(token)
            if not plan or not secrets.compare_digest(plan["csrf"],hashlib.sha256(csrf.encode()).hexdigest()):
                raise UserError("测试预览已过期或已使用，请重新准备")
            if self.last_send is not None and time.monotonic()-self.last_send<SEND_COOLDOWN:
                raise UserError("测试发送过于频繁，请稍候再试")
            # Consume before any await. Even a timeout cannot silently resend.
            self.plans.pop(token,None)
            cli=self._same(plan);kind=plan["kind"]
            label=f"手动{'转发' if kind=='forward' else '定时任务'}测试「{diagnostic_label(plan['name'],100)}」 · 目标「{diagnostic_label(plan['target']['title'],100)}」({diagnostic_label(plan['target']['id'],40)})"
            if kind=="forward":
                label+=f" · 来源「{diagnostic_label(plan['source']['title'],100)}」({diagnostic_label(plan['source']['id'],40)}) · 消息 #{plan['mid']}"
            # Re-resolve both peers with the same account and reject changes.
            try:
                target=await self._entity(cli,plan["target"]["id"],"目标会话")
                if _peer_id(target)!=plan["target"]["id"]:raise UserError("目标会话已变化，请重新准备测试")
                message=None
                if kind=="forward":
                    source=await self._entity(cli,plan["source"]["id"],"来源会话")
                    if _peer_id(source)!=plan["source"]["id"] or _peer_id(source)==_peer_id(target):
                        raise UserError("来源或目标会话已变化，请重新准备测试")
                    message=await asyncio.wait_for(cli.get_messages(source,ids=plan["mid"]),20)
                    if not message or message.id!=plan["mid"] or not _eligible(message,source,plan["include"],plan["exclude"]) or _fingerprint(message)!=plan["fingerprint"]:
                        raise UserError("来源消息已变化、受保护或不再匹配，请重新准备测试")
                    if plan["prefix"] and _prefix_text(message,plan["prefix"])!=plan["body"]:
                        raise UserError("来源内容已变化，请重新准备测试")
                self._same(plan)
            except asyncio.CancelledError:raise
            except Exception as ex:
                db.log(kind,label+" · 测试未发送："+diagnostic_label(str(ex) if isinstance(ex,UserError) else diagnostic_reason(ex),150),"warning")
                if isinstance(ex,UserError):raise
                raise UserError("测试未发送："+diagnostic_reason(ex)) from None
            # No unconfirmed fallback, no normal dispatch reservation, and no
            # writes to rules/schedules or enabled switches.
            started=time.monotonic();self.last_send=started
            db.log(kind,label+" · 开始实际发送")
            try:
                if kind=="schedule" or plan["prefix"]:
                    result=await asyncio.wait_for(cli.send_message(target,plan["body"],link_preview=False),25)
                else:
                    result=await asyncio.wait_for(cli.forward_messages(target,message),25)
                sent=result[0] if isinstance(result,(list,tuple)) and result else result
                mid=getattr(sent,"id",None)
                if not mid:raise RuntimeError("Missing message confirmation")
            except asyncio.CancelledError:
                db.log(kind,label+" · 发送中断，结果未确认，请检查目标会话","warning");raise
            except Exception as ex:
                reason=diagnostic_reason(ex)
                db.log(kind,label+" · 发送结果未确认："+reason+"（"+diagnostic_type(ex)+"）","warning")
                return {"ok":False,"status":"uncertain","message":"测试结果未确认，请先检查目标会话是否已收到；不会自动重发。"+reason}
            try:db.log(kind,label+f" · 实际测试成功 · 目标消息 #{mid} · 耗时 {time.monotonic()-started:.2f} 秒")
            except Exception:pass
            return {"ok":True,"status":"sent","message_id":mid,"message":"实际测试成功，Telegram 已确认发送"}
