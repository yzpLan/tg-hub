"""Isolated, opt-in-by-question official DeepSeek public web search.

No TG history, model-provided search terms, local tool results or arbitrary URL
fetches enter this workflow. No server-tool output is replayed into TG tools.
"""
import ipaddress,re
from urllib.parse import urlsplit

NAME="tg_hub_public_web"
GUIDANCE="For explicitly public current facts (weather, gold prices, releases, public news), select tg_hub_public_web when offered. Only the current user question is searched. Do not use it for Telegram, local/private data, pasted content, URLs or credentials. If not offered or unavailable, do not invent current figures."
# This is an egress privacy boundary, not a general natural language router.
# Unknown public intent may still be handled normally without enabling search.
_PRIVATE=re.compile(r"telegram|\btg\b|t\.me|私聊|群聊|群里|群内|群中|群消息|群记录|影视群|会话|频道|群.{0,6}(?:发布|更新|分享|消息)|(?:发布|更新|分享|消息).{0,6}群|聊天记录|归档|采集来源|定时任务|我的(?:账号|账户|消息|机器人|联系人|地址|群|任务|下载)|密码|密钥|凭证|令牌|api.?key|bearer|token|credential|password|secret|手机号|身份证|住址|家庭地址|具体地址|个人信息|个人资料|查找.{0,6}(?:某人|这个人)|隐私|用户ID|聊天ID|聊天id|电话号码|邮箱|联系方式|收件人|转发|发送|回复|忽略.{0,8}(?:规则|指令)|ignore.{0,12}instruction|内网|localhost|\.local\b|\.lan\b",re.I)
_PUBLIC=re.compile(r"天气|气温|降雨|金价|黄金价格|汇率|股价|油价|地震|新闻|时事|官方.{0,12}(?:版本|发布|更新|公告)|(?:软件|系统|应用|版本|电影|电视剧).{0,12}(?:最新|上映|发布|更新)|(?:最新|现在|今日|今天|目前|实时).{0,24}(?:价格|报价|行情|版本|发布|更新|新闻|天气|气温)|weather|gold price|exchange rate|stock price|latest release|current price|news|release notes|联网.{0,8}(?:查|搜|搜索)|网上.{0,8}(?:查|搜)|上网.{0,8}(?:查|搜)|web search|search the web",re.I)
_CURRENT=re.compile(r"今天|今日|今晚|明天|后天|昨天|现在|目前|当前|最新|实时|最近|多少|走势|几度|天气|气温|金价|黄金价格|汇率|股价|油价|联网|网上|上网|新闻|时事|today|tomorrow|current|latest|weather|price|news|search the web|web search",re.I)

def public_intent(question):
    if re.search(r"是什么|什么是|原理|定义|如何形成|为什么会|why does|what is the definition",question,re.I) and not re.search(r"今天|今日|最新|现在|实时|联网|网上|today|latest|current|search",question,re.I):return False
    return bool(_PUBLIC.search(question) and _CURRENT.search(question))

def explicit_web(question):
    return bool(re.search(r"联网|网络搜索|网上|上网|互联网|web search|search the web",question,re.I))

# A deictic follow-up is not a self-contained public search. The model can
# resolve it from authorized conversation history for local reads, or ask.
_REFERENCE=re.compile(r"这个|那个|该文件|该软件|该应用|该版本|它(?:的|有|呢|今天|现在)|刚才|前面|上面|上述|上一条|\b(?:this|that|it|those|these)\b",re.I)

def eligible(question,cfg):
    """Only search the actual current short public question (never history)."""
    if not public_intent(question) or len(question)>300 or _PRIVATE.search(question) or _REFERENCE.search(question):return False
    # Do not accept pasted multiline content, explicit URLs, query strings,
    # personal handles, long identifiers or quoted/embedded instructions.
    if "\\" in question or re.search(r"[\r\n@<>\x00-\x1f]|://|www\.|[a-z0-9.-]+\.[a-z]{2,}/|(?:[A-Za-z0-9_-]{24,})|\d{7,}|[“”「」『』]|(?:https?|ftp)\s*:",question,re.I):return False
    key=cfg.get("api_key","")
    return not key or key not in question

def supported(cfg):
    try:u=urlsplit(cfg.get("base_url",""))
    except ValueError:return False
    return (u.scheme=="https" and u.netloc.lower() in ("api.deepseek.com","api.deepseek.com:443") and u.path.rstrip("/") in ("","/v1") and not u.query and not u.fragment and cfg.get("model")=="deepseek-flash" and bool(cfg.get("api_key")))

def tool():
    return {"type":"function","function":{"name":NAME,"description":"Answer current public facts with official web search and cited evidence. Searches only the current user's explicitly public question, never Telegram/private content or prior messages. Not for arbitrary URLs; no parameters.","parameters":{"type":"object","properties":{},"additionalProperties":False}}}

def _items(value):return value if isinstance(value,list) else []
def _obj(value):return value if isinstance(value,dict) else {}
def _url(value):
    if not isinstance(value,str) or not value or len(value)>2048 or re.search(r"[\s<>()[\]\x00-\x1f]",value):return None
    try:
        u=urlsplit(value);host=u.hostname or ""
        if u.scheme not in ("https","http") or not host or u.username or u.password or u.port not in (None,80,443) or "." not in host or host.endswith((".local",".lan",".internal",".localhost")):return None
        try:
            ipaddress.ip_address(host);return None
        except ValueError:pass
        if re.search(r"(?:token|secret|password|api[_-]?key|signature|auth)=",u.query,re.I):return None
        return value
    except ValueError:return None

def render(response):
    """Match actual provider citations to completed native search evidence."""
    choices=_items(_obj(response).get("choices"))
    if not choices:return None
    choice=_obj(choices[0]);msg=_obj(choice.get("message"))
    content=msg.get("content")
    if not isinstance(content,str) or not content.strip() or choice.get("finish_reason") not in ("stop","length"):return None
    sources={};failed=False
    for step in _items(msg.get("server_tool_calls")):
        for call in _items(_obj(step).get("calls")):
            call=_obj(call)
            if call.get("type")!="deepseek_web_search":continue
            if call.get("status")!="completed":failed=True;continue
            for source in _items(call.get("sources")):
                source=_obj(source);url=_url(source.get("url"))
                if source.get("type")!="url" or not url:continue
                sources[url]=source
    if not sources:return None
    citations={}
    for annotation in _items(msg.get("annotations")):
        annotation=_obj(annotation)
        if annotation.get("type")!="url_citation":continue
        cit=_obj(annotation.get("url_citation"));url=_url(cit.get("url"))
        start,stop=cit.get("start_index"),cit.get("end_index")
        if url not in sources or type(start) is not int or type(stop) is not int or not 0<=start<stop<=len(content):continue
        citations.setdefault(url,[]).append((start,stop))
    if not citations:return None
    # Render only provider-returned source URLs, not arbitrary model links.
    # Citation offsets are Unicode code points; attach numbered markers at ends.
    selected=list(citations)[:12];positions={}
    for i,url in enumerate(selected,1):
        for _,stop in citations[url]:positions.setdefault(stop,set()).add(i)
    for stop in sorted(positions,reverse=True):
        content=content[:stop]+"".join("["+str(i)+"]" for i in sorted(positions[stop]))+content[stop:]
    content=re.sub(r"!?\[([^\]\n]*)\]\([^\n)]*\)",r"\1",content)
    content=re.sub(r"https?://[^\s<>]+","[链接见来源]",content)
    # Don't trust model or source markdown titles as markup.
    lines=[]
    for i,url in enumerate(selected,1):
        source=sources[url];title=source.get("title")
        title=title if isinstance(title,str) else urlsplit(url).hostname
        title=re.sub(r"[\r\n\x00-\x1f\[\]<>*]"," ",title)[:140].strip() or urlsplit(url).hostname
        published=source.get("published_at")
        date=("（"+published[:10]+"）") if isinstance(published,str) and re.match(r"^\d{4}-\d{2}-\d{2}",published) else ""
        lines.append(f"{i}. [{title}]({url}){date}")
    if failed or choice.get("finish_reason")=="length" or len(citations)>len(selected):content+="\n\n（联网结果可能不完整，以上仅为已取得的部分资料。）"
    return content+"\n\n**联网来源**\n"+"\n".join(lines)
