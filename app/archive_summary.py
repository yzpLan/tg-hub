"""Shared read-only local archive digest queries (no Telegram history requests)."""
import json,re
from datetime import date,datetime,time,timedelta,timezone
from zoneinfo import ZoneInfo
from app import mcp_tools as mt

MAX_SNAPSHOT_BYTES=8*1024*1024
BATCH_BYTES=24*1024
PAGE_BYTES=12*1024

def _tz(ctx):return ZoneInfo(ctx.module.db.settings()["timezone"])

def catalog(ctx,period=None):
    ctx.guard("archive_read");found={}
    for table in ("sources","archive_tasks","archive_records"):
        protect,args=mt.blocked_filter(table);pred=mt.group_filter(ctx,table)+" AND "+protect
        if table=="archive_records":
            pred+=" AND NOT EXISTS(SELECT 1 FROM archive_hidden h WHERE h.scope=archive_records.scope AND h.batch=archive_records.batch AND h.chat=archive_records.chat AND h.mid=archive_records.mid)"
            if period:pred+=" AND date>=? AND date<?";args=(*args,period["start"],period["end"])
        for row in ctx.module.db.rows("SELECT chat,title FROM "+table+" WHERE "+pred+" GROUP BY chat,title",args):
            ref=str(row["chat"])
            if not re.fullmatch(r"-[1-9]\d{0,18}|[1-9]\d{0,18}",ref):continue
            title=mt.safe_text(row["title"],300).strip() or ref
            item=found.setdefault(ref,{"chat":ref,"title":title,"aliases":set()})
            item["aliases"].update((title.casefold(),ref))
    ctx.guard("archive_read")
    return found

def named_refs(ctx,names,all_sources=False,available=None):
    available=available if available is not None else catalog(ctx)
    if all_sources:return [ref for ref in available if ref.startswith("-")]
    refs=[]
    for value in names:
        value=value.strip().strip("「」『』“”").casefold()
        exact=[ref for ref,item in available.items() if value in item["aliases"]]
        if not exact and not re.fullmatch(r"-?\d+",value):
            exact=[ref for ref,item in available.items() if value and any(value in alias for alias in item["aliases"] if alias!=ref)]
        if not exact:
            if re.fullmatch(r"-[1-9]\d{0,18}",value) and not mt.blocked(ctx,value):exact=[value]
            else:raise mt.ToolError("未找到可读取的本地归档会话："+mt.safe_text(value,100))
        if len(exact)>1:raise mt.ToolError("会话名称不唯一，请用完整名称或数字ID")
        if exact[0] not in refs:refs.append(exact[0])
    return refs

def _range(ctx,start=None,end=None,days=1,hours=None,now=None):
    tz=_tz(ctx);today=(now.astimezone(tz) if now is not None else datetime.now(tz)).date()
    try:
        first=date.fromisoformat(start) if start else today-timedelta(days=days-1)
        last=date.fromisoformat(end) if end else (first if start else today)
    except ValueError:raise mt.ToolError("日期格式无效，请使用 YYYY-MM-DD") from None
    if last<first:raise mt.ToolError("开始日期不能晚于结束日期")
    lo=datetime.combine(first,time.min,tzinfo=tz);hi=datetime.combine(last+timedelta(days=1),time.min,tzinfo=tz)
    if hours:
        h1,m1,h2,m2=hours
        lo=datetime.combine(first,time(h1,m1),tzinfo=tz)
        hi=datetime.combine(last,time(h2,m2),tzinfo=tz) if h2<24 else datetime.combine(last+timedelta(days=1),time.min,tzinfo=tz)
        if hi<=lo:raise mt.ToolError("开始时间应早于结束时间")
    label=first.isoformat() if first==last else first.isoformat()+" 至 "+last.isoformat()
    if hours:label+=f" {hours[0]:02d}:{hours[1]:02d}–{hours[2]:02d}:{hours[3]:02d}"
    return {"start":lo.astimezone(timezone.utc).isoformat(),"end":hi.astimezone(timezone.utc).isoformat(),"range":label}

def _cn_number(token):
    if token.isdigit():return int(token)
    digits={"一":1,"二":2,"两":2,"三":3,"四":4,"五":5,"六":6,"七":7,"八":8,"九":9,"十":10}
    if token in digits:return digits[token]
    if "十" in token:
        a,b=token.split("十",1)
        if (not a or a in digits) and (not b or b in digits):return digits.get(a,1)*10+digits.get(b,0)
    return None

def natural_range(ctx,question,now=None):
    q=question.casefold();tz=_tz(ctx);now=now.astimezone(tz) if now is not None else datetime.now(tz);today=now.date();explicit=[]
    relative=re.search(r"(?:最近|近|过去)\s*([一二两三四五六七八九十\d]{1,3})\s*小时|last\s+(\d{1,3})\s+hours",q)
    if relative:
        n=_cn_number(next(x for x in relative.groups() if x is not None))
        if not n or n>8760:raise mt.ToolError("请输入有效小时范围")
        lo=(now.astimezone(timezone.utc)-timedelta(hours=n)).astimezone(tz)
        return {"start":lo.astimezone(timezone.utc).isoformat(),"end":now.astimezone(timezone.utc).isoformat(),"range":lo.strftime("%Y-%m-%d %H:%M")+" 至 "+now.strftime("%Y-%m-%d %H:%M")}
    if re.search(r"昨晚\s*(?:到|至)\s*(?:现在|今早|今天)",q):
        lo=datetime.combine(today-timedelta(days=1),time(18),tzinfo=_tz(ctx))
        return {"start":lo.astimezone(timezone.utc).isoformat(),"end":now.astimezone(timezone.utc).isoformat(),"range":lo.strftime("%Y-%m-%d %H:%M")+" 至 "+now.strftime("%Y-%m-%d %H:%M")}
    for m in re.finditer(r"(?<!\d)(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})(?:日)?(?!\d)",q):
        try:explicit.append(date(*map(int,m.groups())))
        except ValueError:raise mt.ToolError("日期格式无效") from None
    if not explicit:
        for m in re.finditer(r"(?<!\d)(\d{1,2})月(\d{1,2})日",q):
            try:explicit.append(date(today.year,*map(int,m.groups())))
            except ValueError:raise mt.ToolError("日期格式无效") from None
    a=b=None
    if explicit:a,b=explicit[0],explicit[-1]
    else:
        m=re.search(r"(?:最近|近|过去|前)\s*([一二两三四五六七八九十\d]{1,3})\s*天|last\s+(\d{1,3})\s+days",q)
        if not m:m=re.search(r"([一二两三四五六七八九十\d]{1,3})\s*天(?:内|的消息|的动态)?",q)
        if m:
            n=_cn_number(next(x for x in m.groups() if x is not None))
            if not n or n>365:raise mt.ToolError("请明确不超过365天的日期范围")
            a=today-timedelta(days=n-1);b=today
        elif re.search(r"上周|last week",q):b=today-timedelta(days=today.weekday()+1);a=b-timedelta(days=6)
        elif re.search(r"本周|这周|this week",q):a=today-timedelta(days=today.weekday());b=today
        elif re.search(r"前天\s*(?:到|至|[-~～])\s*(?:今天|今日)",q):a=today-timedelta(days=2);b=today
        elif re.search(r"(?:昨天|昨日)\s*(?:到|至|[-~～])\s*(?:今天|今日)",q):a=today-timedelta(days=1);b=today
        elif re.search(r"前天",q):a=b=today-timedelta(days=2)
        elif re.search(r"昨天|昨日|昨晚|yesterday",q):a=b=today-timedelta(days=1)
        elif re.search(r"今天|今日|今早|今晚|today",q):a=b=today
    if a is None:return None
    hours=None;times=re.findall(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)",q)
    if len(times)>=2:hours=tuple(map(int,times[0]+times[-1]))
    elif re.search(r"凌晨",q):hours=(0,0,6,0)
    elif re.search(r"上午|今早|早上",q):hours=(6,0,12,0)
    elif re.search(r"下午",q):hours=(12,0,18,0)
    elif re.search(r"晚上|今晚|昨晚",q):hours=(18,0,24,0)
    return _range(ctx,a.isoformat(),b.isoformat(),hours=hours,now=now)

def _rolling_default(ctx,now=None):
    tz=_tz(ctx);now=now.astimezone(tz) if now is not None else datetime.now(tz)
    lo=(now.astimezone(timezone.utc)-timedelta(hours=24)).astimezone(tz)
    return {"start":lo.astimezone(timezone.utc).isoformat(),"end":now.astimezone(timezone.utc).isoformat(),
            "range":lo.strftime("%Y-%m-%d %H:%M")+" 至 "+now.strftime("%Y-%m-%d %H:%M")+"（未指定日期，默认最近24小时）"}

def _recognize_direct(ctx,question,now=None):
    q=question.casefold()
    if not re.search(r"总结|摘要|概括|简报|汇总|有什么|有啥|聊了什么|聊些什么|值得|重点|好玩|有趣|都在聊|新消息|看下|看一下|看看|查下|查一下|回顾|动态|更新|summari|what.*(?:new|interesting)",q):return None
    if re.search(r"^(?:请|帮我|麻烦)?\s*(?:发送|转发|删除|清空|启用|暂停|添加|编辑|下载)|帮我(?:转发|发送|下载|删除)|发给|发送到",q):return None
    period=natural_range(ctx,question,now)
    if not period:
        if re.search(r"全部历史|所有历史|全部记录|所有记录|全部消息|从开始",q):
            period=_range(ctx,"1970-01-01",(now.astimezone(_tz(ctx)) if now is not None else datetime.now(_tz(ctx))).date().isoformat(),now=now)
        else:period=_rolling_default(ctx,now)
    available=catalog(ctx,period)
    all_sources=bool(re.search(r"(?:全部|所有|每个|各个|所有的)\s*(?:归档|采集)?\s*(?:群(?:组|聊)?|频道|来源|会话)|(?:全部|所有)\s*归档|all\s+(?:archived\s+)?(?:groups|channels|sources)",q))
    # A generic group digest does not require the user to name every source.
    # Do not interpret an unrelated singular software/support question as an
    # archive request; require a group/channel context and the digest gate above.
    generic_groups=bool(re.search(r"群(?:组|聊)?(?:里|内|中|的|最近|刚刚|现在|今天|昨天|有|都|在|消息|动态|更新|情况|讨论|聊|值得|没)|频道(?:里|内|中|的|最近|有|消息|动态|更新)|各群|各频道|\b(?:groups|channels|group chats)\b",q))
    # Qualify generic fallback by an unqualified group noun; an unknown
    # explicit name before "群里" must not silently become all groups.
    unqualified=bool(re.search(r"^(?:(?:请|麻烦|帮我|我想|想|再|就|只|看下|看一下|看看|看|查下|查一下|查询|总结|摘要|汇总|回顾|有什么|有啥|最近|近期|今天|今日|昨天|昨日|这几天|过去|近|前天|今早|今晚|昨晚|所有|全部|各个|我关注的|我的|归档|采集|[一二两三四五六七八九十\d]+(?:天|小时))\s*)*(?:群(?:组|聊)?(?:里|内|中|的|最近|有|都|消息|动态|更新|情况|讨论|聊)|频道(?:里|内|中|的|最近|有|消息|动态|更新)|各群|各频道)",q)
                     or re.search(r"\bwhat(?:'s| is| are)?.*\b(?:in|across)\s+(?:the\s+)?(?:groups|channels|group chats)\b",q))
    aggregate=all_sources
    if all_sources:refs=named_refs(ctx,[],True,available)
    else:
        hits=[]
        generic_aliases={"群里","群聊","群组","频道","群消息","群动态","归档群","采集群","聊天群","新消息","最近动态"}
        for ref,item in available.items():
            for alias in item["aliases"]:
                if len(alias)<2:continue
                quoted=any(left+alias+right in q for left,right in (("「","」"),("『","』"),("“","”"),('"','"')))
                # Generic group wording must never accidentally resolve a
                # private conversation, even for an actor with private_read.
                # An explicit quoted name/ID/private-chat request can still
                # use the existing authorized named-conversation path.
                if generic_groups and not quoted:
                    if alias in generic_aliases:continue
                    if not ref.startswith("-") and not re.search(r"私聊|私信|个人会话|private chat",q):continue
                pos=q.find(alias)
                if pos>=0:hits.append((pos,pos+len(alias),alias,ref))
        chosen=[]
        for hit in sorted(hits,key=lambda x:(-(x[1]-x[0]),x[0])):
            if any(hit[0]<other[1] and hit[1]>other[0] and hit[2]!=other[2] for other in chosen):continue
            if hit not in chosen:chosen.append(hit)
        if not chosen:
            if not generic_groups or not unqualified:return None
            refs=named_refs(ctx,[],True,available);aggregate=True
        else:
            refs=[]
            for _,_,alias,ref in sorted(chosen):
                if len({h[3] for h in chosen if h[2]==alias})>1:raise mt.ToolError("会话名称不唯一，请指定数字会话ID")
                if ref not in refs:refs.append(ref)
    return {"refs":refs,"catalog":available,"aggregate_groups":aggregate,**period}

# Only clearly date-only follow-ups inherit previous user scope. Do not
# infer an unrelated question's target from an assistant-generated answer.
_DATE_FOLLOWUP=re.compile(r"^(?:(?:那|再|就|只|改成|换成|帮我|请|看一下|看下|看看|看|查一下|查下|查询|总结|统计)\s*)*(?:(?:今天|今日|昨天|昨日|前天|昨晚|今早|今晚|上周|本周|这周)|(?:最近|近|过去|前)?[一二两三四五六七八九十\d]{1,3}(?:天|小时)|(?:20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}(?:日)?|\d{1,2}月\d{1,2}日)(?:\s*(?:到|至|[-~～])\s*(?:20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}(?:日)?|\d{1,2}月\d{1,2}日))?)(?:的(?:消息|动态|更新|情况)?|消息|动态|更新|情况|呢|吧|就行|啊|吗)*[？?。！!]*$")

def _period_followup(ctx,q,now):
    q=q.strip()
    return natural_range(ctx,q,now) if _DATE_FOLLOWUP.fullmatch(q) else None

_GENERIC_NAMES={"群里","群聊","群组","频道","群消息","群动态","归档群","采集群","聊天群","新消息","最近动态","另一个群"}

def _exact_scope(ctx,text,period,*,allow_generic=False):
    text=text.casefold().strip().strip("？?。！! ")
    quoted=any(text.startswith(left) and text.endswith(right) for left,right in (("「","」"),("『","』"),("“","”"),('"','"')))
    text=text.strip("「」『』“”\"").strip()
    if not text or (text in _GENERIC_NAMES and not quoted and not allow_generic):return None
    available=catalog(ctx,period)
    matches=[ref for ref,item in available.items() if text in item["aliases"]]
    if len(matches)>1:raise mt.ToolError("会话名称不唯一，请指定数字会话ID")
    if not matches:return None
    return {**period,"refs":matches,"catalog":available,"aggregate_groups":False}

def _group_followup(ctx,q,prior):
    text=q.casefold().strip().strip("？?。！! ")
    text=re.sub(r"^(?:(?:那|再看一下|再看下|再看看|再看|换成|换个|改成|看一下|看下|看看|看)\s*)+","",text)
    text=re.sub(r"(?:呢|吧|怎么样|如何)$","",text).strip()
    # Require an exact catalog alias. Generic "另一个群" or an absent/
    # ambiguous name never chooses a conversation by guess or by model text.
    return _exact_scope(ctx,text,prior)

def _continue(ctx,q,prior,now):
    period=_period_followup(ctx,q,now)
    if period:
        available=catalog(ctx,period)
        refs=named_refs(ctx,[],True,available) if prior.get("aggregate_groups") else [r for r in prior["refs"] if r in available]
        return {**prior,**period,"refs":refs,"catalog":available}
    return _group_followup(ctx,q,prior)

def recognize(ctx,question,now=None,previous_questions=()):
    direct=_recognize_direct(ctx,question,now)
    if direct is not None:return direct
    previous=tuple(previous_questions)[-12:]
    if not previous:return None
    # Ordinary unrelated questions should never replay catalog lookups or
    # inherit a prior scope. A continuation must be a date or exact name.
    if not _period_followup(ctx,question,now):
        if _group_followup(ctx,question,_rolling_default(ctx,now)) is None:return None
    # Replay a bounded tail of ONLY real prior user turns. An unrelated turn
    # clears the chain; bare exact group names can refine an earlier digest.
    prior=None
    for old in previous:
        if not isinstance(old,str):continue
        try:
            plan=_recognize_direct(ctx,old,now)
            if plan is None and prior is not None:plan=_continue(ctx,old,prior,now)
            # The user may have answered a clarification with simply the exact
            # group name. It is a valid scope anchor for a later date-only request
            # even if older context was trimmed; never inferred from AI text.
            if plan is None:plan=_exact_scope(ctx,old,_rolling_default(ctx,now))
            prior=plan
        except mt.ToolError:prior=None
    return _continue(ctx,question,prior,now) if prior is not None else None


def plan(ctx,*,names=(),all_sources=False,start="",end="",days=1):
    period=_range(ctx,start or None,end or None,days);available=catalog(ctx,period);refs=named_refs(ctx,names,all_sources,available)
    if not names and not all_sources:raise mt.ToolError("请选择会话或明确全部归档群")
    return {"refs":refs,"catalog":available,**period}

def _query(ctx,p):
    protect,p_args=mt.blocked_filter()
    where=" WHERE date>=? AND date<? AND chat IN(SELECT value FROM json_each(?)) AND "+mt.group_filter(ctx)+" AND "+protect+" AND NOT EXISTS(SELECT 1 FROM archive_hidden h WHERE h.scope=archive_records.scope AND h.batch=archive_records.batch AND h.chat=archive_records.chat AND h.mid=archive_records.mid)"
    args=[p["start"],p["end"],json.dumps(p["refs"]),*p_args]
    return "WITH visible AS (SELECT *,ROW_NUMBER() OVER(PARTITION BY chat,mid ORDER BY CASE scope WHEN 'live' THEN 0 ELSE 1 END,batch DESC) rn FROM archive_records"+where+") ",args

def _safe_full(value):
    text=str(value or "");return mt.safe_text(text,len(text))

def _item(ctx,row):
    return {"chat":row["chat"],"title":_safe_full(row["title"]),"message_id":row["mid"],"date":row["date"],"sender":_safe_full(row["sender"]),"text":_safe_full(row["body"]),"kind":row["kind"],"filename":_safe_full(row["filename"]),"reply_id":row["reply_id"],"reply_text":_safe_full(row["reply_text"]),"link":ctx.module.archive_store.record_link(row)}

def _meta(p,total):
    return {"range":p["range"],"groups":[{"chat":r,"title":p["catalog"].get(r,{}).get("title",r)} for r in p["refs"]],"total":total,"untrusted_content":True}

def page(ctx,p,offset=0,limit=50):
    ctx.guard("archive_read");sql,args=_query(ctx,p)
    with ctx.module.db.read_snapshot(visible=True) as c:
        total=c.execute(sql+"SELECT count(*) FROM visible WHERE rn=1",args).fetchone()[0];items=[];used=0
        for cur in c.execute(sql+"SELECT * FROM visible WHERE rn=1 ORDER BY date,chat,mid LIMIT ? OFFSET ?",(*args,limit,offset)):
            item=_item(ctx,dict(cur));n=len(json.dumps(item,ensure_ascii=False).encode())
            if items and used+n>PAGE_BYTES:break
            items.append(item);used+=n
    ctx.guard("archive_read");next_offset=offset+len(items)
    return {**_meta(p,total),"items":items,"offset":offset,"returned":len(items),"next_offset":next_offset if next_offset<total else None}

def snapshot(ctx,p):
    ctx.guard("archive_read");sql,args=_query(ctx,p)
    batches=[];batch=[];used=0;size=0;collected=0;partial=""
    with ctx.module.db.read_snapshot(visible=True) as c:
        total=c.execute(sql+"SELECT count(*) FROM visible WHERE rn=1",args).fetchone()[0]
        for cur in c.execute(sql+"SELECT * FROM visible WHERE rn=1 ORDER BY date,chat,mid",args):
            item=_item(ctx,dict(cur));n=len(json.dumps(item,ensure_ascii=False,separators=(",",":")).encode())
            if used+n>MAX_SNAPSHOT_BYTES:partial="归档范围过大，达到单请求内存保护上限";break
            if batch and size+n>BATCH_BYTES:batches.append(batch);batch=[];size=0
            batch.append(item);size+=n;used+=n;collected+=1
        if batch:batches.append(batch)
    ctx.guard("archive_read")
    return {**_meta(p,total),"batches":batches,"collected":collected,"partial_reason":partial}
