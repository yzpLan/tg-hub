"""Shared read-only local archive digest queries (no Telegram history requests)."""
import hashlib,heapq,json,re,unicodedata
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
    if not re.search(r"总结|摘要|概括|简报|汇总|有什么|有啥|有哪些|有没有|聊了什么|聊些什么|值得|重点|好玩|有趣|都在聊|新消息|看下|看一下|看看|查下|查一下|回顾|动态|更新|summari|what.*(?:new|interesting)",q):return None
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
    unqualified=bool(re.search(r"^(?:(?:请|麻烦|帮我|我想|想|再|就|只|看下|看一下|看看|看|查下|查一下|查询|完整|全面|逐条|详细|全文|总结|摘要|汇总|回顾|有什么|有啥|最近|近期|今天|今日|昨天|昨日|这几天|过去|近|前天|今早|今晚|昨晚|所有|全部|各个|我关注的|我的|归档|采集|[一二两三四五六七八九十\d]+(?:天|小时))\s*)*(?:群(?:组|聊)?(?:里|内|中|的|最近|有|都|消息|动态|更新|情况|讨论|聊)|频道(?:里|内|中|的|最近|有|消息|动态|更新)|各群|各频道)",q)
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
    return {"refs":refs,"catalog":available,"aggregate_groups":aggregate,"highlights":highlight_intent(q),"focus_question":question,**period}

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
    result=_exact_scope(ctx,text,prior)
    if result is not None:result.update(highlights=prior.get("highlights",False),focus_question=prior.get("focus_question",""))
    return result

def _topic_followup(q):
    # Only clear topic refinements of a known archive question. System tasks,
    # new chat names, standalone web questions and action requests remain on
    # their existing routes; this never invents a previous scope.
    q=q.strip()
    if re.search(r"发送|转发|发给|删除|清空|启用|暂停|编辑|创建|定时任务|下载任务|搜索|检索|关键词|天气|股价|会话|群|频道",q):return False
    return bool(re.fullmatch(r"(?:那(?:么)?(?:有没有|有什么|有啥|有哪些|重点看|主要看|看看)|还有(?:没有|什么|啥|哪些)|重点(?:看(?:看|下)?|关注)|我(?:更)?(?:感兴趣的是|关注|关心)|主要(?:看|关注)|只(?:看|关注)|有没有发布)(?:.{1,80})[？?。！! ]*",q,re.I))

def _continue(ctx,q,prior,now):
    if re.fullmatch(r"(?:请|帮我|再|那|我要|我想|改成|换成|给我|麻烦|看)?\s*(?:完整|全面|全文|逐条|详细)(?:回顾|总结|阅读|分析|看)(?:一下|所有消息|全部消息|全部记录|所有记录|一遍)?[？?。！! ]*",q):
        return {**prior,"highlights":False}
    period=_period_followup(ctx,q,now)
    if period:
        available=catalog(ctx,period)
        refs=named_refs(ctx,[],True,available) if prior.get("aggregate_groups") else [r for r in prior["refs"] if r in available]
        return {**prior,**period,"refs":refs,"catalog":available}
    named=_group_followup(ctx,q,prior)
    if named is not None:return named
    if _topic_followup(q):return {**prior,"highlights":True,"focus_question":q}
    return None

def recognize(ctx,question,now=None,previous_questions=()):
    direct=_recognize_direct(ctx,question,now)
    if direct is not None:return direct
    previous=tuple(previous_questions)[-12:]
    if not previous:return None
    # Ordinary unrelated questions should never replay catalog lookups or
    # inherit a prior scope. A continuation must be a date or exact name.
    full_followup=bool(re.fullmatch(r"(?:请|帮我|再|那|我要|我想|改成|换成|给我|麻烦|看)?\s*(?:完整|全面|全文|逐条|详细)(?:回顾|总结|阅读|分析|看)(?:一下|所有消息|全部消息|全部记录|所有记录|一遍)?[？?。！! ]*",question))
    if not full_followup and not _topic_followup(question) and not _period_followup(ctx,question,now):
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

# Explicit completeness takes precedence over discovery.
def highlight_intent(q):
    if re.search(r"逐条|全文|完整|全面|每一条|全部消息|所有消息|全部记录|所有记录|全部历史|所有历史|不要(?:筛选|遗漏)|不(?:要)?漏|详细回顾|full\s+(?:summary|review)|all\s+messages",q,re.I):return False
    if re.search(r"关键词|搜索|检索|查找|包含.{0,30}的消息|精确匹配|exact match",q,re.I):return False
    return bool(re.search(r"好玩|有趣|值得|新鲜|新消息|有什么|有啥|有哪些|有没有|新工具|新软件|更新|发布|动态|interesting|what.*new",q,re.I))

_SIGNALS=tuple(re.compile(x,re.I) for x in (
    r"https?://|www\.|github\.com|gitlab\.com",
    r"(?:\bv?\d+\.\d+(?:\.\d+)?\b|版本|release|changelog)",
    r"发布|上线|更新|开源|新增|修复|推出|正式|工具|插件|软件|release|launch|update",
    r"突发|公告|通知|重要|停止|故障|安全|漏洞|政策|活动|比赛|发现|成功|宣布|取消|停运|新闻|事件|alert|breaking|announcement",
    r"教程|指南|经验|解决|方法|推荐|实测|对比|分享|how to|guide"))
_NOISE=re.compile(r"^(?:[哈呵嘿嘻呜啊哦嗯呀哇]+|[?？!！.。…~～]+|[0-9]+|(?:收到|好的|谢谢|签到|打卡|早安|晚安|不错|确实|支持|厉害|哈哈|赞|顶|666|ok|lol|thanks)[!！。~～ ]*)$",re.I)
def _normalized(text):
    return re.sub(r"\s+"," ",unicodedata.normalize("NFKC",text).casefold()).strip()
# Focus is metadata, never SQL, regex, commands or additional context scope.
# NFKC handles full-width spelling; ASCII tokens use word boundaries.
def normalize_focus(values):
    if not isinstance(values,list) or len(values)>12:raise ValueError("focus must contain at most 12 literal terms")
    out=[]
    for value in values:
        if not isinstance(value,str) or not 1<=len(value)<=40 or any(unicodedata.category(c).startswith("C") for c in value):raise ValueError("invalid focus term")
        term=_normalized(value)
        if not 1<=len(term)<=32 or not any(c.isalnum() for c in term) or not all(c.isalnum() or c in " +#-._" for c in term):raise ValueError("invalid focus term")
        if re.search(r"ignore (?:all |the |previous )?(?:instructions|prompt)|system prompt|忽略.{0,12}(?:指令|提示词)|执行.{0,8}(?:命令|脚本)|drop table|delete from",term,re.I):raise ValueError("instruction is not a focus term")
        if term not in out:out.append(term)
    return out

def _matches_focus(text,terms):
    matches=[]
    for i,term in enumerate(terms):
        start=0
        while True:
            pos=text.find(term,start)
            if pos<0:break
            end=pos+len(term)
            left=text[pos-1:pos];right=text[end:end+1]
            if (not term[0].isascii() or not term[0].isalnum() or not (left.isascii() and left.isalnum())) and (not term[-1].isascii() or not term[-1].isalnum() or not(right.isascii() and right.isalnum())):
                matches.append(i);break
            start=pos+1
    return matches

def count_visible(ctx,p):
    ctx.guard("archive_read");sql,args=_query(ctx,p)
    with ctx.module.db.read_snapshot(visible=True) as c:
        total=c.execute(sql+"SELECT count(*) FROM visible WHERE rn=1",args).fetchone()[0]
    ctx.guard("archive_read");return total

def _rank(item):
    text=_normalized(item["text"])
    if not text or _NOISE.fullmatch(text):return -10
    length=len(text)
    score=min(5,length//30)+sum(w for w,p in zip((3,3,4,4,2),_SIGNALS) if p.search(text))
    score+=min(2,len(set(re.findall(r"[\w\u3400-\u9fff]",text)))//18)
    if item.get("kind") not in ("","texts"):score+=1
    if length<8:score-=3
    if length>15 and len(set(text))<6:score-=5
    return score
def _compact(item):
    out={k:item[k] for k in ("chat","title","message_id","date","text","kind","filename","link")}
    for field,limit in (("text",1000),("title",200),("filename",150)):
        value=out[field] or ""
        if len(value)>limit:out[field]=value[:limit*3//4]+" …[本地节选]… "+value[-limit//4:]
    return out
def _fingerprint(item):
    norm=_normalized(item["text"])
    if not norm:norm="|".join(str(item[k]) for k in ("chat","message_id","kind","filename"))
    return hashlib.blake2b(norm.encode(),digest_size=16).digest()

def highlight_snapshot(ctx,p,force=False,focus=()):
    ctx.guard("archive_read");sql,args=_query(ctx,p)
    buckets={};general={};topics={};count=0
    per_group=max(1,min(120,1500//max(1,len(p["refs"]))))
    def add(pool,key,entry,limit):
        heap,seen=pool.setdefault(key,([],set()));fingerprint=entry[2]
        if fingerprint in seen:return
        if len(heap)<limit:heapq.heappush(heap,entry);seen.add(fingerprint)
        elif entry[:2]>heap[0][:2]:
            old=heapq.heapreplace(heap,entry);seen.remove(old[2]);seen.add(fingerprint)
    # Rank every visible authorized row in bounded per-source heaps.
    with ctx.module.db.read_snapshot(visible=True) as c:
        total=c.execute(sql+"SELECT count(*) FROM visible WHERE rn=1",args).fetchone()[0]
        if force or total>240:
            for row in c.execute(sql+"SELECT * FROM visible WHERE rn=1 ORDER BY date,chat,mid",args):
                count+=1;item=_item(ctx,dict(row));base=_rank(item);fingerprint=_fingerprint(item)
                if base<=-10:continue
                matches=_matches_focus(_normalized(item["text"]),focus)
                if base<0 and not matches:continue
                compact=_compact(item)
                # A strong but bounded topic boost. Reserve a separate pool
                # for noteworthy nonmatches so the planner cannot suppress all
                # unexpected events or reduce the authorized scope.
                boost=min(20,sum(10 if i<4 else 7 for i in matches))
                entry=(base+boost,count,fingerprint,compact)
                add(buckets,item["chat"],entry,per_group)
                if focus and not matches:add(general,item["chat"],(base,count,fingerprint,compact),min(8,per_group))
                for topic in matches:add(topics,topic,entry,4)
    ctx.guard("archive_read")
    if not force and total<=240:return snapshot(ctx,p)
    # Source diversity before global relevance. Exact repeated forwarded text
    # cannot occupy the final shortlist. A score is not factual verification.
    ranked=[sorted(heap,reverse=True) for heap,_ in buckets.values() if heap]
    ranked.sort(key=lambda h:h[0][:2],reverse=True)
    # If two groups repost the same leading message, find the next unique
    # representative rather than letting one duplicate consume both slots.
    representatives=[];reserved=set()
    for heap in ranked:
        item=next((entry for entry in heap if entry[2] not in reserved),None)
        if item is not None:representatives.append(item);reserved.add(item[2])
    topic_best=[max(heap) for _,(heap,_) in sorted(topics.items()) if heap]
    independent=sorted((max(heap) for heap,_ in general.values() if heap),reverse=True)[:20]
    ordered=topic_best+representatives+independent+sorted((e for h in ranked for e in h),reverse=True)
    unique=set();selected=[];used=0
    for _,_,fingerprint,item in ordered:
        if fingerprint in unique:continue
        n=len(json.dumps(item,ensure_ascii=False,separators=(",",":")).encode())
        if len(selected)>=120:break
        if used+n>48*1024:continue
        unique.add(fingerprint);selected.append(item);used+=n
    batches=[];batch=[];size=0
    for item in selected:
        n=len(json.dumps(item,ensure_ascii=False,separators=(",",":")).encode())
        if batch and size+n>BATCH_BYTES:batches.append(batch);batch=[];size=0
        batch.append(item);size+=n
    if batch:batches.append(batch)
    return {**_meta(p,total),"batches":batches,"collected":len(selected),"scanned":count,"highlights":True,"focused":bool(focus),"partial_reason":""}
