"""Actual Web HTTP and fake provider: tool schema routing, evidence and usage."""
import asyncio,http.cookiejar,json,threading,time,urllib.request,urllib.error
from collections import defaultdict
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from unittest.mock import patch
import uvicorn
from app import ai_service,db,web,multi,mcp_tools
calls=defaultdict(list)
def tool(name,args,idx):
    return {"tool_calls":[{"id":"c"+str(idx),"type":"function","function":{"name":name,"arguments":json.dumps(args)}}]}
class Model(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_POST(self):
        b=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        q=next(m["content"] for m in b["messages"][::-1] if m["role"]=="user")
        names={x["function"]["name"] for x in b.get("tools",[])}
        calls[q].append((names,len(json.dumps(b.get("tools",[]),ensure_ascii=False))))
        n=len(calls[q]);usage={"prompt_tokens":100,"completion_tokens":20,"total_tokens":120}
        finish="stop";out={"content":"合成普通回答"}
        if "模型猜测" in q:
            out={"content":"虚构已查到99条"};usage=None if n==2 else usage
        elif "跨组" in q:
            if n==1:
                assert "telegram_search" not in names;out=tool("telegram_search",{"query":"never actual Telegram"},n)
            elif n==2:
                assert "telegram_search" in names;out=tool("archive_search",{"query":"QA"},n)
            else:out={"content":"根据本地查询"}
        elif "查询失败" in q:
            if n==1:out=tool("archive_search",{"chat":"12345","query":"QA"},n)
            else:out={"content":"虚构已查到99条"}
        elif "Telegram在线" in q and "本地归档" not in q:
            if n==1:out=tool("telegram_search",{"query":"isolated"},n)
            else:out={"content":"根据在线查询"}
        elif "今天定时任务" in q:
            if n==1:out=tool("automation_list",{"kind":"schedule"},n)
            else:out={"content":"根据任务记录"}
        elif "本地归档" in q:
            if n==1:out=tool("archive_search",{"query":"QA"},n)
            else:out={"content":"根据真实本地查询"};usage={"prompt_tokens":80,"completion_tokens":10,"total_tokens":90}
        elif "截断" in q and n==1:
            finish="length";out={"content":"不完整"}
        elif "模型失败" in q:
            self.send_response(429);self.end_headers();return
        elif "未知用量" in q:usage=None
        elif "部分字段" in q:usage={"prompt_tokens":5}
        elif "并发甲" in q:
            time.sleep(.08);usage={"prompt_tokens":11,"completion_tokens":2,"total_tokens":13}
        elif "并发乙" in q:
            time.sleep(.03);usage={"prompt_tokens":21,"completion_tokens":3,"total_tokens":24}
        result={"choices":[{"finish_reason":finish,"message":out}]}
        if usage is not None:result["usage"]=usage
        raw=json.dumps(result).encode();self.send_response(200);self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw)
model=ThreadingHTTPServer(("127.0.0.1",8798),Model);threading.Thread(target=model.serve_forever,daemon=True).start()
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
csrf=""
async def req(path,body=None,code=200):
    def send():
        headers={"X-CSRF-Token":csrf}
        if body is not None:headers["Content-Type"]="application/json"
        r=urllib.request.Request("http://127.0.0.1:8799"+path,json.dumps(body,ensure_ascii=False).encode() if body is not None else None,headers)
        try:
            with op.open(r,timeout=30) as x:
                assert x.status==code;return json.loads(x.read())
        except urllib.error.HTTPError as e:
            raw=json.loads(e.read());assert e.code==code,(path,e.code,raw);return raw
    return await asyncio.to_thread(send)
async def idle():await asyncio.Event().wait()
async def main():
    global csrf
    server=uvicorn.Server(uvicorn.Config(multi.app,host="127.0.0.1",port=8799,access_log=False,log_level="warning"))
    with patch.object(web.engine,"manage",side_effect=idle):
        task=asyncio.create_task(server.serve())
        try:
            while not server.started:await asyncio.sleep(.05)
            csrf=(await req("/api/login",{"username":"root","password":"qa-test-admin"}))["csrf"]
            cfg={"base_url":"http://127.0.0.1:8798/v1","model":"qa","api_key":"synthetic-key","web_enabled":True,"role":"read"}
            await req("/api/ai/settings",cfg)
            async def ask(q,rid=None,prefix="",code=200):
                ai_service.RECENT.clear()
                return await req(prefix+"/api/ai/chat",{"question":q,**({"request_id":rid} if rid else {})},code)
            q="查询本地归档消息中的 QA"
            r=await ask(q,"qa_usage_12345678")
            assert r["answer"]=="根据真实本地查询"
            u=r["usage"];assert u["model_calls"]==2 and u["total_tokens"]==210 and u["prompt_tokens"]==180 and u["completion_tokens"]==30 and u["usage_status"]=="complete"
            assert u["elapsed_ms"]>=u["model_elapsed_ms"]>=0
            n=len(calls[q]);again=await ask(q,"qa_usage_12345678");assert again["usage"]==u and len(calls[q])==n
            assert (await req("/api/ai/chat"))["messages"][-1]["usage"]==u
            general="普通闲聊未知用量";r=await ask(general)
            assert r["usage"]["usage_status"]=="unknown" and r["usage"]["total_tokens"] is None
            assert len(calls[q][0][0])<len(calls[general][0][0]) and calls[q][0][1]<calls[general][0][1]
            assert "archive_search" in calls[q][0][0] and "automation_list" not in calls[q][0][0]
            original=mcp_tools.execute
            async def fake_online(ctx,name,args):
                if name=="telegram_search":
                    ctx.guard("telegram_read");return {"items":[],"limited":True}
                return await original(ctx,name,args)
            with patch.object(mcp_tools,"execute",side_effect=fake_online):
                online="查询Telegram在线消息";r=await ask(online)
                assert r["answer"]=="根据在线查询" and "telegram_search" in calls[online][0][0] and "automation_list" not in calls[online][0][0]
            mixed="查询本地归档消息和Telegram在线消息";r=await ask(mixed)
            assert set(calls[mixed][0][0])==set(calls[general][0][0])
            metadata="查看今天定时任务执行情况";r=await ask(metadata)
            assert r["answer"]=="根据任务记录" and "automation_list" in calls[metadata][0][0] and "archive_search" not in calls[metadata][0][0]
            partial=await ask("部分字段用量");assert partial["usage"]["usage_status"]=="partial" and partial["usage"]["prompt_tokens"]==5 and partial["usage"]["total_tokens"] is None
            q2="查询本地归档消息跨组";r=await ask(q2)
            assert r["answer"]=="根据本地查询" and r["usage"]["model_calls"]==3
            q3="查询本地归档消息模型猜测";r=await ask(q3)
            assert "未取得" in r["answer"] and "99" not in r["answer"] and r["usage"]["usage_status"]=="partial" and r["usage"]["total_tokens"]==120
            assert len(calls[q3])==2 and len(calls[q3][1][0])>len(calls[q3][0][0])
            q4="查询本地归档消息查询失败";r=await ask(q4)
            assert "未取得" in r["answer"] and "99" not in r["answer"]
            r=await ask("截断后重试");assert r["usage"]["model_calls"]==2 and r["usage"]["total_tokens"]==240
            r=await ask("我有几条定时任务");assert r["usage"]["model_calls"]==1 and r["usage"]["usage_status"]=="complete" and r["usage"]["total_tokens"]==120
            await ask("模型失败",code=400)
            r=(await req("/api/ai/chat"))["messages"][-1]
            assert r["status"]=="failed" and r["usage"]["model_calls"]==1 and r["usage"]["usage_status"]=="unknown"
            wid=(await req("/api/workspaces",{"label":"other synthetic"}))["id"];prefix="/w/"+wid
            await req(prefix+"/api/ai/settings",cfg)
            a,b=await asyncio.gather(ask("并发甲"),ask("并发乙",prefix=prefix))
            assert a["usage"]["total_tokens"]==13 and b["usage"]["total_tokens"]==24
            assert (await req(prefix+"/api/ai/chat"))["messages"][-1]["usage"]["total_tokens"]==24
            print("PASS routed schema chars",calls["查询本地归档消息中的 QA"][0][1],"/ online",calls[online][0][1],"/ metadata",calls[metadata][0][1],"/ mixed/full",calls[general][0][1],"; scoped read fallback, successful vs failed/unknown evidence, usage actual/retry/partial/unknown/zero/replay/concurrency and durable metadata")
        finally:server.should_exit=True;await task
try:asyncio.run(main())
finally:model.shutdown()
