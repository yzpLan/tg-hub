"""Stateless JSON Streamable HTTP transport. No background polling or session ACL cache."""
import asyncio,json,time,ipaddress,math
from collections import deque
from starlette.requests import Request
from starlette.responses import JSONResponse,Response
from app import mcp_store,mcp_tools
from app.version import VERSION
VERSIONS=("2025-03-26","2025-06-18","2025-11-25")
WINDOWS={}
HTTP_WINDOWS={}
ACTIVE={}
MAX_BODY=65536
HEADERS={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"}
class ProtocolError(Exception):
    def __init__(self,code,message):self.code=code;self.message=message

def json_pairs(pairs):
    out={}
    for k,v in pairs:
        if k in out:raise ValueError("duplicate")
        out[k]=v
    return out

def json_constant(v):raise ValueError("invalid number")

def admit(key,network=True):
    now=time.monotonic()
    for k,q in list(WINDOWS.items()):
        while q and q[0]<=now-60:q.popleft()
        if not q:WINDOWS.pop(k,None)
    q=WINDOWS.setdefault((key,network),deque())
    if len(q)>=15:return False
    q.append(now);return True

def http_retry_after(actor):
    """Per-key rolling minute; zero is untracked. A changed rate starts a new window."""
    limit=actor["requests_per_minute"]
    key=(actor["workspace"],actor["id"])
    if not limit:
        HTTP_WINDOWS.pop(key,None)
        return 0
    now=time.monotonic();revision=actor["rate_revision"]
    for k,(r,q) in list(HTTP_WINDOWS.items()):
        while q and q[0]<=now-60:q.popleft()
        if not q:HTTP_WINDOWS.pop(k,None)
    existing=HTTP_WINDOWS.get(key)
    if existing is None or existing[0]!=revision:
        existing=(revision,deque());HTTP_WINDOWS[key]=existing
    q=existing[1]
    if len(q)>=limit:return max(1,math.ceil(q[0]+60-now))
    q.append(now)
    return 0

async def rpc(req,ctx,actor):
    data=bytearray()
    async for chunk in req.stream():
        if len(data)+len(chunk)>MAX_BODY:raise ProtocolError(-32600,"Request too large")
        data.extend(chunk)
    try:x=json.loads(data,object_pairs_hook=json_pairs,parse_constant=json_constant)
    except (ValueError,UnicodeError,RecursionError):raise ProtocolError(-32700,"Parse error") from None
    if not isinstance(x,dict) or x.get("jsonrpc")!="2.0" or not isinstance(x.get("method"),str):
        raise ProtocolError(-32600,"Invalid request")
    ident=x.get("id");notification="id" not in x
    if not notification and (isinstance(ident,bool) or not isinstance(ident,(int,str))):raise ProtocolError(-32600,"Invalid request ID")
    method=x["method"];p=x.get("params",{})
    def error(code,message):return {"jsonrpc":"2.0","id":ident,"error":{"code":code,"message":message}}
    if not isinstance(p,dict):return None if notification else error(-32602,"Invalid params")
    if notification:return None
    try:
        if method=="initialize":
            v=p.get("protocolVersion")
            if not isinstance(v,str):return error(-32602,"Invalid protocol version")
            result={"protocolVersion":v if v in VERSIONS else VERSIONS[-1],"serverInfo":{"name":"tg-hub","version":VERSION},"capabilities":{"tools":{"listChanged":False}},"instructions":mcp_tools.UNTRUSTED}
        elif method=="ping":result={}
        elif method=="tools/list":result={"tools":mcp_tools.definitions(ctx.guard())}
        elif method=="tools/call":
            name=p.get("name");args=p.get("arguments",{})
            if not isinstance(name,str) or not isinstance(args,dict):return error(-32602,"Invalid tool arguments")
            spec=mcp_tools.TOOLS.get(name)
            if not spec:return error(-32602,"Unknown tool")
            try:
                ctx.guard(spec["cap"])
                if spec["network"] and not admit(actor["id"],True):raise mcp_tools.ToolError("Telegram查询超过速率限制")
                r=await asyncio.wait_for(mcp_tools.execute(ctx,name,args),45)
                msg=json.dumps(r,ensure_ascii=False,separators=(",",":"),default=str)
                if len(msg.encode())>256000:raise mcp_tools.ToolError("结果过大，请减少查询数量")
                result={"content":[{"type":"text","text":msg}]}
                if isinstance(r,dict):result["structuredContent"]=r
            except (mcp_tools.ToolError,mcp_store.AccessError) as e:
                result={"content":[{"type":"text","text":str(e)}],"isError":True}
            except (Exception,asyncio.TimeoutError):
                result={"content":[{"type":"text","text":"操作未完成，请检查连接和参数；不会自动重试"}],"isError":True}
        else:return error(-32601,"Method not found")
        return {"jsonrpc":"2.0","id":ident,"result":result}
    except (mcp_store.AccessError,mcp_tools.ToolError):
        return error(-32001,"Access revoked")

async def handle(scope,receive,send,instances,inflight,deleting,primary):
    req=Request(scope,receive)
    def respond(obj,status=200,headers=None):return JSONResponse(obj,status_code=status,headers={**HEADERS,**(headers or {})})
    origin=req.headers.get("origin")
    # Configured public origins only; desktop clients normally omit Origin.
    def origin_ok():
        if not origin:return True
        parsed=primary.origin_key(origin)
        if not parsed:return False
        if parsed in primary.PUBLIC_ORIGINS:return True
        try:
            from urllib.parse import urlsplit
            host=urlsplit(origin).hostname
            local=host=="localhost" or ipaddress.ip_address(host).is_private
        except (ValueError,TypeError):return False
        return local and primary.origin_key(parsed[0]+"://"+req.headers.get("host",""))==parsed
    if not origin_ok():
        await respond({"detail":"Invalid Origin"},403)(scope,receive,send);return
    bearer=req.headers.get("authorization","")
    actor=mcp_store.authenticate(bearer[7:]) if bearer.startswith("Bearer ") else None
    if not actor:
        await respond({"detail":"Unauthorized"},401,{"WWW-Authenticate":"Bearer"})(scope,receive,send);return
    wid=actor["workspace"];kid=actor["id"]
    if wid not in instances or wid in deleting:
        await respond({"detail":"Workspace unavailable"},503)(scope,receive,send);return
    if req.method!="POST":
        await respond({"detail":"Stateless server supports POST only"},405,{"Allow":"POST"})(scope,receive,send);return
    if req.headers.get("mcp-protocol-version") and req.headers["mcp-protocol-version"] not in VERSIONS:
        await respond({"detail":"Unsupported protocol version"},400)(scope,receive,send);return
    if req.headers.get("content-type","").split(";")[0].strip().lower()!="application/json":
        await respond({"detail":"Expected application/json"},415)(scope,receive,send);return
    accept=req.headers.get("accept","*/*").lower()
    use_sse="text/event-stream" in accept and "application/json" not in accept and "*/*" not in accept
    if not use_sse and "application/json" not in accept and "*/*" not in accept:
        await respond({"detail":"Unsupported Accept"},406)(scope,receive,send);return
    if ACTIVE.get(kid,0)>=3:
        await respond({"detail":"Concurrency limit"},429,{"Retry-After":"1"})(scope,receive,send);return
    retry_after=http_retry_after(actor)
    if retry_after:
        await respond({"detail":"Rate limit"},429,{"Retry-After":str(retry_after)})(scope,receive,send);return
    token=bearer[7:];module=instances[wid]
    def authorize():
        if wid in deleting or instances.get(wid) is not module:return None
        return mcp_store.authenticate(token)
    ctx=mcp_tools.Context(module,authorize,direct_send=True,private_send_explicit=True)
    ACTIVE[kid]=ACTIVE.get(kid,0)+1;inflight[wid]=inflight.get(wid,0)+1
    try:
        try:result=await rpc(req,ctx,actor)
        except ProtocolError as e:
            response=respond({"jsonrpc":"2.0","id":None,"error":{"code":e.code,"message":e.message}},400)
        else:
            if result is None:response=Response(status_code=202,headers=HEADERS)
            elif use_sse:response=Response("event: message\ndata: "+json.dumps(result,ensure_ascii=False,default=str)+"\n\n",media_type="text/event-stream",headers=HEADERS)
            else:response=respond(result)
        await response(scope,receive,send)
    finally:
        for mapping,key in ((ACTIVE,kid),(inflight,wid)):
            mapping[key]-=1
            if not mapping[key]:mapping.pop(key,None)
