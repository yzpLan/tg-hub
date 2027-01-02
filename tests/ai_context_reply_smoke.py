"""Actual HTTP with fake Telegram/provider: only real verified context can authorize literal replies."""
import asyncio,http.cookiejar,json,threading,time,urllib.request,urllib.error
from collections import defaultdict
from datetime import datetime,timedelta,timezone,time as day_time
from zoneinfo import ZoneInfo
from types import SimpleNamespace as NS
from unittest.mock import patch
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from telethon import types,utils
import uvicorn
from app import db,web,multi,ai_service,workspaces,mcp_store
calls=defaultdict(int);now=datetime.now(timezone.utc);tz=ZoneInfo("Asia/Shanghai");today=now.astimezone(tz).date()
midnight=datetime.combine(today,day_time.min,tzinfo=tz).astimezone(timezone.utc)
def tool(name,args,n=1):return {"id":"c"+str(n),"type":"function","function":{"name":name,"arguments":json.dumps(args)}}
class Model(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_POST(self):
        b=json.loads(self.rfile.read(int(self.headers["Content-Length"])));messages=b["messages"];q=next(m["content"] for m in messages[::-1] if m["role"]=="user");calls[q]+=1
        if q.startswith("查看 qa_contact") or q.startswith("查看 other") or q=="再看看" or q=="查看 qa_contact 和 other 今天的消息":
            if messages[-1]["role"]=="user":
                args={"chat":"qa_contact","start":(midnight-timedelta(days=1)).isoformat(),"end":(midnight+timedelta(days=2)).isoformat()}
                out={"tool_calls":[tool("telegram_recent_messages",args)]}
                if "和 other" in q:out["tool_calls"].append(tool("telegram_recent_messages",{**args,"chat":"other"},2))
            else:out={"content":"收到对方消息。要不要我帮你回一句？"}
        elif q.startswith("添加定时任务"):out={"content":"已创建任务 ID 999999，已启用"}
        else:out={"content":"已回复「收到就好」，11:27发出，消息ID1530"}
        raw=json.dumps({"choices":[{"finish_reason":"stop","message":out}],"usage":{"prompt_tokens":10,"completion_tokens":2,"total_tokens":12}},ensure_ascii=False).encode()
        self.send_response(200);self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw)
model=ThreadingHTTPServer(("127.0.0.1",8798),Model);threading.Thread(target=model.serve_forever,daemon=True).start()
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
csrf=""
async def req(path,body=None,code=200):
    def send():
        h={"X-CSRF-Token":csrf}
        if body is not None:h["Content-Type"]="application/json"
        r=urllib.request.Request("http://127.0.0.1:8799"+path,json.dumps(body,ensure_ascii=False).encode() if body is not None else None,h)
        try:
            with op.open(r,timeout=40) as x:assert x.status==code;return json.loads(x.read())
        except urllib.error.HTTPError as e:
            raw=json.loads(e.read());assert e.code==code,(path,e.code,raw);return raw
    return await asyncio.to_thread(send)
class Fake:
    def __init__(self):self.read=[];self.sent=[];self.fail=False;self.no_date=False
    def is_connected(self):return True
    async def get_entity(self,peer):return types.User(id=int(peer),first_name="qa_contact" if int(peer)==456 else "other")
    async def iter_messages(self,ent,**kw):
        pid=utils.get_peer_id(ent);self.read.append((pid,kw["offset_date"]))
        # Exact date boundaries, including a future record which must not pass.
        for j,stamp in ((4,now+timedelta(minutes=3)),(3,now-timedelta(minutes=1)),(2,midnight-timedelta(seconds=1)),(1,midnight-timedelta(days=1,seconds=1))):
            yield NS(id=j,peer_id=types.PeerUser(pid),date=stamp,sender_id=pid,raw_text="QA "+str(j),out=False)
    async def send_message(self,ent,text,**kw):
        self.sent.append((utils.get_peer_id(ent),text))
        if self.fail:raise RuntimeError("synthetic uncertain")
        return NS(id=7777+len(self.sent),date=None if self.no_date else datetime.now(timezone.utc))
    async def disconnect(self):pass
async def idle():await asyncio.Event().wait()
async def main():
    global csrf
    server=uvicorn.Server(uvicorn.Config(multi.app,host="127.0.0.1",port=8799,access_log=False,log_level="warning"))
    with patch.object(web.engine,"manage",side_effect=idle):
        task=asyncio.create_task(server.serve())
        try:
            while not server.started:await asyncio.sleep(.05)
            csrf=(await req("/api/login",{"username":"root","password":"qa-test-admin"}))["csrf"]
            cfg={"base_url":"http://127.0.0.1:8798/v1","model":"qa","api_key":"synthetic-key","web_enabled":True,"role":"send","password":"qa-test-admin","capabilities":sorted(set(mcp_store.default_caps("send"))|{"private_read","private_send"})}
            await req("/api/ai/settings",cfg)
            workspaces.claim_user("main",{"id":111,"name":"QA"});fake=Fake();web.engine.user=fake;web.engine.user_status="已连接";web.engine.user_identity={"id":111}
            cache=[{"chat":"456","title":"qa_contact","group":False},{"chat":"457","title":"other","group":False}]
            db.write("INSERT INTO dialog_cache(slot,owner,updated,payload) VALUES(1,?,?,?)",("111",db.utcnow(),json.dumps(cache)))
            async def ask(q,rid=None,code=200,prefix=""):
                ai_service.RECENT.clear()
                return await req(prefix+"/api/ai/chat",{"question":q,**({"request_id":rid} if rid else {})},code)
            q="查看 qa_contact 今天的消息";r=await ask(q)
            assert r["trusted_context"]["reply_target"]=="456" and r["trusted_context"]["refs"]==["456"],r
            assert datetime.fromisoformat(r["trusted_context"]["start"])==midnight
            assert datetime.fromisoformat(r["trusted_context"]["end"])<=datetime.now(timezone.utc)
            r=await ask("再看看")
            assert r["trusted_context"]["reply_target"]=="456" and datetime.fromisoformat(r["trusted_context"]["start"])==midnight
            r=await ask("你回  收到就好","qa_exact_reply_123456")
            assert fake.sent==[(456,"收到就好")] and r["operation_status"]=="done" and r["usage"]["model_calls"]==0 and "7778" in r["answer"] and "1530" not in r["answer"] and "11:27发出" not in r["answer"],r
            replay=await ask("你回  收到就好","qa_exact_reply_123456");assert replay["answer"]==r["answer"] and replay["operation_status"]=="done"
            assert len(fake.sent)==1
            await ask("回复他：再见",code=400);assert len(fake.sent)==1
            await ask(q);fake.no_date=True;r=await ask("跟他说 ok")
            assert r["operation_status"]=="done" and "未返回可核实发送时间" in r["answer"] and fake.sent[-1]==(456,"ok")
            fake.no_date=False
            r=await ask("查看 qa_contact 和 other 今天的消息")
            assert set(r["trusted_context"]["refs"])=={"456","457"} and "reply_target" not in r["trusted_context"]
            n=len(fake.sent);await ask("你回  好",code=400);assert len(fake.sent)==n
            # Explicit named recipient still works, regardless of previous scope.
            r=await ask("回复 qa_contact 说 你好");assert r["operation_status"]=="done" and fake.sent[-1]==(456,"你好")
            n=len(fake.sent)
            for question in ("不要回复 qa_contact 说 ok","「你回  收到就好」","回复 qa_contact","添加定时任务：QA"):
                r=await ask(question)
                assert "1530" not in r["answer"] and "999999" not in r["answer"] and "11:27发出" not in r["answer"]
            assert len(fake.sent)==n and not db.rows("SELECT id FROM schedules")
            r=await ask("查看 other 今天的消息") # model deliberately selected the wrong real peer
            assert r["trusted_context"]["refs"]==["456"] and "reply_target" not in r["trusted_context"]
            await ask("你回  不发",code=400);assert len(fake.sent)==n
            r=await ask("查看 qa_contact 最近2小时消息")
            start=datetime.fromisoformat(r["trusted_context"]["start"]);end=datetime.fromisoformat(r["trusted_context"]["end"])
            assert abs((end-start).total_seconds()-7200)<2
            r=await ask("查看 qa_contact 昨天的消息")
            assert datetime.fromisoformat(r["trusted_context"]["start"])==midnight-timedelta(days=1)
            assert datetime.fromisoformat(r["trusted_context"]["end"])==midnight
            await req("/api/ai/clear",{});await ask("回复他：不发",code=400);assert len(fake.sent)==n
            await ask(q);await req("/api/ai/settings",dict(cfg,role="read",capabilities=sorted(mcp_store.READ_CAPS)))
            await ask("你回  不发",code=400);assert len(fake.sent)==n
            await req("/api/ai/settings",cfg)
            await ask(q);wid=(await req("/api/workspaces",{"label":"other"}))["id"];prefix="/w/"+wid
            await req(prefix+"/api/ai/settings",cfg)
            await ask("你回  不发",code=400,prefix=prefix);assert len(fake.sent)==n
            # Actual uncertain effect cannot be relabelled success or retried.
            fake.fail=True;r=await ask("你回  不确定测试","qa_uncertain_reply123")
            assert r["operation_status"]=="uncertain" and "不确定" in r["answer"] and "成功" not in r["answer"]
            n=len(fake.sent);await ask("你回  不确定测试","qa_uncertain_reply123");assert len(fake.sent)==n
            print("PASS actual Web model-query, unique contextual literal reply, real receipt ID/time, date bounds, no fabricated writes, multi/clear/revoke/workspace/quoted denial, duplicate/uncertain")
        finally:server.should_exit=True;await task
try:asyncio.run(main())
finally:model.shutdown()
