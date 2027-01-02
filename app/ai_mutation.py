"""Server-owned authorization for ordinary AI mutations.

The model can suggest one exact operation, never execute it. Unambiguous
current-user commands are bound to the server-derived target and action;
more complex proposals are shown verbatim with a short-lived, one-use code.
"""
import re,secrets,time,json,hashlib
from collections import OrderedDict
import unicodedata
from app import mcp_tools

PENDING=OrderedDict()
TTL=180
PROPOSALS={
    "archive_source_add":"添加并启用采集来源（仅后续实时消息）",
    "archive_source_edit":"修改归档来源名称/关键词",
    "archive_source_toggle":"改变采集来源状态",
    "archive_source_retry":"重新检查采集来源",
    "archive_flush":"立即落盘本地已收到的归档消息",
    "archive_history_start":"启动指定范围历史同步",
    "archive_history_retry":"重试历史同步任务",
    "download_action":"改变下载任务状态",
    "automation_save_rule":"保存转发规则（保存后停用）",
    "automation_save_schedule":"保存定时任务（保存后停用）",
    "automation_pause":"暂停转发/定时任务",
}
_PREFIX=r"^(?:你(?:能不能|能否|能|可以)(?:帮我)?|(?:能不能|能否|可以)(?:帮我)?|请(?:帮我)?|帮我|麻烦(?:你)?|给我|现在|直接)\s*"
def _target(q):
    text=q.strip()
    for l,r in (("「","」"),("『","』"),("“","”"),('"','"'),("'","'")):
        if text.startswith(l) and text.endswith(r):return text[1:-1].strip()
    return text

def _rows(module,table,value):
    # Table and column choices are local constants, never model arguments.
    columns={"jobs":"name","rules":"name","schedules":"name","sources":"title"}
    col=columns.get(table)
    if col is None:raise ValueError("unknown operation table")
    key="chat" if table=="sources" else "id"
    return module.db.rows("SELECT "+key+" FROM "+table+" WHERE "+key+"=? OR "+col+"=?",(value,value))

def _unique(module,tables,value):
    value=_target(value)
    if not value or value.casefold() in {"所有","全部","这个","那个","它","它们","刚才那个","all","it","them"}:
        raise mcp_tools.ToolError("请明确唯一任务名称或 ID，未执行")
    found=[]
    for table in tables:
        found.extend((table,row["chat" if table=="sources" else "id"]) for row in _rows(module,table,value))
    if len(found)!=1:raise mcp_tools.ToolError("任务或来源不存在或名称不唯一，请给出准确 ID，未执行")
    return found[0]

def literal_plan(module,question,chat_target):
    q=re.sub(_PREFIX,"",question.strip(),count=1)
    if re.fullmatch(r"(?:立即归档|手动归档|立即保存归档|马上归档)(?:当前工作空间(?:消息)?)?[。！!]?",q):
        return "archive_flush",{}
    # Match the whole user-supplied name, never a fuzzy substring. Ambiguous
    # compound commands fail the exact lookup, not a shorter accidental match.
    m=re.fullmatch(r"下载预览\s+([0-9a-f]{32})\s+((?:files|photos|videos|audios)(?:[,，](?:files|photos|videos|audios)){0,3})",q)
    if m:return "download_enqueue",{"preview_id":m[1],"kinds":list(dict.fromkeys(re.split(r"[,，]",m[2])))}
    # A signed public URL may legitimately contain '?'; accept only the
    # complete explicitly supplied URL and never a model-suggested probe.
    m=re.fullmatch(r"(?:下载\s*(?:链接|文件)?|(?:解析|检查|查看)\s*(?:下载)?链接)\s*[：:]?\s*(https?://[^\s]{1,2048})",q,re.I)
    if m:return "download_inspect",{"url":m[1]}
    if re.search(r"[？?\r\n]",q) or re.search(r"(?:有哪些|有几个|多少|是否成功|的状态|的情况)$",q):return None
    m=re.fullmatch(r"(暂停|恢复|重试|取消|停用|关闭|停止)\s*(下载任务|定时任务|计划任务|签到任务|转发任务|转发规则|任务)\s*[：:]?\s*(.{1,180})",q)
    if m:
        verb,category,value=m.groups()
        tables={"下载任务":("jobs",),"定时任务":("schedules",),"计划任务":("schedules",),"签到任务":("schedules",),"转发任务":("rules",),"转发规则":("rules",),"任务":("jobs","schedules","rules")}[category]
        table,ident=_unique(module,tables,value)
        if table=="jobs":
            action={"暂停":"pause","恢复":"resume","重试":"retry","取消":"cancel","停用":"pause","关闭":"pause","停止":"pause"}[verb]
            return "download_action",{"id":ident,"action":action}
        if verb not in ("暂停","停用","关闭","停止"):
            raise mcp_tools.ToolError("暂停与启用是不同操作；如需启用，请明确任务类型“启用定时任务/转发规则 + 名称”，未执行")
        return "automation_pause",{"id":ident,"kind":"schedule" if table=="schedules" else "forward"}
    m=re.fullmatch(r"(开启|启用|暂停|停用|关闭|停止|重试|重新检查|修复)\s*(?:采集来源|归档来源|采集源)\s*[：:]?\s*(.{1,150})",q)
    if m:
        verb,value=m.groups();_,chat=_unique(module,("sources",),value)
        if verb in ("重试","重新检查","修复"):return "archive_source_retry",{"chat":chat}
        return "archive_source_toggle",{"chat":chat,"enabled":verb in ("开启","启用")}
    m=re.fullmatch(r"(?:添加|新增)\s*(?:采集来源|归档来源|采集源)\s*[：:]?\s*(.{1,150})",q)
    if m:return "archive_source_add",{"chat":chat_target(module,_target(m[1]))}
    m=re.fullmatch(r"(?:重试|恢复)\s*(?:历史同步|历史补采)(?:任务)?\s*[：:]?\s*([A-Za-z0-9_-]{1,64})",q)
    if m:return "archive_history_retry",{"id":m[1]}
    return None

def download_requested(question):
    return re.fullmatch(r"下载\s*(?:链接|文件)?\s*[：:]?\s*https?://[^\s]{1,2048}",re.sub(_PREFIX,"",question.strip(),count=1),re.I) is not None

def clear_workspace(wid):
    for k in list(PENDING):
        if k[0]==wid:PENDING.pop(k,None)

def _prune():
    now=time.monotonic()
    for k,item in list(PENDING.items()):
        if item["expires"]<=now:PENDING.pop(k,None)
    while len(PENDING)>128:PENDING.popitem(last=False)

def _snapshot(module,name,args):
    # Revalidate existing objects before consuming a reviewed proposal; the
    # tool also does its independent live permission and concurrency checks.
    table=ident=key=None
    if name in ("automation_save_rule","automation_save_schedule") and args.get("id"):
        table="rules" if name=="automation_save_rule" else "schedules";ident=args["id"];key="id"
    elif name=="automation_pause":
        table="rules" if args["kind"]=="forward" else "schedules";ident=args["id"];key="id"
    elif name.startswith("archive_source_"):
        table="sources";ident=args["chat"];key="chat"
    elif name=="archive_history_retry":table="archive_tasks";ident=args["id"];key="id"
    elif name=="download_action":table="jobs";ident=args["id"];key="id"
    if table is None:return None
    rows=module.db.rows("SELECT * FROM "+table+" WHERE "+key+"=?",(ident,))
    if name=="archive_source_add":
        if rows:raise mcp_tools.ToolError("来源已经存在")
        return ("missing",table,ident)
    if len(rows)!=1:raise mcp_tools.ToolError("目标不存在，请先查询并明确目标")
    row=rows[0]
    if table=="jobs" and row.get("account")!="link":mcp_tools.group_id(str(row.get("peer","")))
    if table in ("rules","schedules"):
        mcp_tools.group_id(row.get("target",""))
        if table=="rules":mcp_tools.group_id(row.get("source",""))
    if table in ("sources","archive_tasks"):mcp_tools.group_id(str(row.get("chat","")))
    return hashlib.sha256(json.dumps(row,ensure_ascii=True,sort_keys=True,default=str).encode()).hexdigest()

def prepare(ctx,key,name,args,clean):
    if name not in PROPOSALS:raise mcp_tools.ToolError("此操作需要用户直接提供精确命令")
    spec=mcp_tools.TOOLS[name];ctx.guard(spec["cap"])
    try:bound=spec["model"].model_validate(args).model_dump()
    except ValueError:raise mcp_tools.ToolError("预览参数无效") from None
    # A preview must show all exact parameters. Never hide a credential
    # from the human while retaining it as an executable argument.
    for k in ("chat","source","target"):
        if k in bound:mcp_tools.group_id(bound[k])
    data=json.dumps(bound,ensure_ascii=False,sort_keys=True)
    if len(data)>1200 or clean(data)!=data or any(unicodedata.category(c)=="Cf" for c in data):
        raise mcp_tools.ToolError("操作参数过长或包含敏感内容，请到网页对应任务界面核对保存")
    snapshot=_snapshot(ctx.module,name,bound)
    _prune();code=secrets.token_hex(6)
    PENDING[key]={"code":code,"name":name,"args":bound,"snapshot":snapshot,"expires":time.monotonic()+TTL}
    _prune()
    label=PROPOSALS[name];target=""
    if name=="download_action":
        label={"pause":"暂停下载任务","resume":"继续下载任务","retry":"重试下载任务","cancel":"取消下载任务"}[bound["action"]]
        rows=ctx.module.db.rows("SELECT name FROM jobs WHERE id=?",(bound["id"],))
        if rows:
            title=clean(rows[0]["name"])[:100]
            target="\n任务名称："+json.dumps(title,ensure_ascii=any(unicodedata.category(c)=="Cf" for c in title))
    elif name=="automation_pause":
        label="暂停定时任务" if bound["kind"]=="schedule" else "暂停转发任务"
    elif name=="archive_source_toggle":
        label="开启实时采集来源" if bound["enabled"] else "暂停实时采集来源"
    # Put the confirmation at the start and the complete parameters in one
    # bounded Bot answer (1800 chars), never requiring blind confirmation.
    return "仅预览，尚未执行。请核对本次操作及下列全部参数；内容与目标均不可省略。\n操作："+label+target+"\n参数："+data+"\n确认这一个操作请在当前会话 3 分钟内单独回复：确认操作 "+code+"\n如不符合，请重新说明需求（旧预览会作废）。"

def confirmation(question):
    m=re.fullmatch(r"确认操作\s+([0-9a-f]{12})",question.strip())
    return m[1] if m else None

def consume(ctx,key,question):
    """Any new real user turn invalidates this actor's previous preview."""
    _prune();item=PENDING.pop(key,None);code=confirmation(question)
    if not code:return None
    if not item or not secrets.compare_digest(code,item["code"]):raise mcp_tools.ToolError("没有有效的当前预览，或已过期/使用；请重新确认操作")
    name,args=item["name"],item["args"]
    ctx.guard(mcp_tools.TOOLS[name]["cap"])
    if item["snapshot"]!=_snapshot(ctx.module,name,args):
        raise mcp_tools.ToolError("操作目标已经变化，请重新核对；未执行")
    return name,args
