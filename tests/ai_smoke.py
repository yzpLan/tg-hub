"""Actual ASGI HTTP and OpenAI-compatible HTTP loopback test; synthetic Telegram bot."""
import asyncio,json,threading,time,urllib.request,urllib.error,http.cookiejar
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from types import SimpleNamespace as NS
from unittest.mock import patch
from pathlib import Path
from app import db,web,multi,ai_store,ai_service,mcp_store
import uvicorn
assert not db.DB.exists()
APIKEY="synthetic-provider-secret"
calls=[]
model_calls=[]
class Model(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
        model_calls.append((self.path,self.headers.get("Authorization")))
        if self.path=="/redirect/models":
            self.send_response(302);self.send_header("Location","http://127.0.0.1:8790/leak/models");self.end_headers();return
        body=json.dumps({"data":[{"id":"test-model"},{"id":"other-model"},{"id":self.headers.get("Authorization","").removeprefix("Bearer ")},{"id":"test-model"}]}).encode()
        self.send_response(200);self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
    def do_POST(self):
        assert self.path=="/v1/chat/completions"
        assert self.headers.get("Authorization")=="Bearer "+APIKEY
        raw=self.rfile.read(int(self.headers["Content-Length"]));assert APIKEY.encode() not in raw
        d=json.loads(raw);calls.append(d)
        assert d["model"]=="test-model" and d["stream"] is False
        assert 1<=d["max_tokens"]<=16384 and "thinking" not in d # custom generic provider gets no DeepSeek extension
        messages=d["messages"];last=messages[-1]
        if q_clock:=messages[0].get("content"):
            if d.get("tools") or "local timezone" in q_clock:assert "local timezone is Asia/Shanghai" in q_clock
        q=next((m["content"] for m in messages[::-1] if m["role"]=="user"),"")
        tools={t["function"]["name"] for t in d.get("tools",[])}
        text="OK"
        out={"role":"assistant","content":text}
        if q=="toolquery" and last["role"]=="user":
            assert "archive_search" in tools
            out={"role":"assistant","content":None,"reasoning_content":"synthetic-reasoning-private","tool_calls":[{"id":"call1","type":"function","function":{"name":"archive_search","arguments":"{}"}}]}
        elif q=="toolquery":
            assert last["role"]=="tool" and json.loads(last["content"])["total"]==0
            assert any(m.get("reasoning_content")=="synthetic-reasoning-private" for m in messages if m["role"]=="assistant")
            out["content"]="archive result"
        elif q=="botquery":
            assert "local timezone is Asia/Shanghai" in messages[0]["content"]
            assert "archive_search" in tools and "archive_source_add" not in tools and "send_message" not in tools
            out["content"]="bot result"
        elif q=="denied" and last["role"]=="user":
            assert "send_message" not in tools
            out={"role":"assistant","tool_calls":[{"id":"call2","type":"function","function":{"name":"send_message","arguments":json.dumps({"chat":"-123","text":"never","operation_id":"denied_operation_123"})}}]}
        elif q=="denied":
            assert "error" in json.loads(last["content"])
            out["content"]="denied safely"
        elif q=="approve" and last["role"]=="user":
            assert "send_message" in tools
            out={"role":"assistant","tool_calls":[{"id":"send1","type":"function","function":{"name":"send_message","arguments":json.dumps({"chat":"-123","text":"approved","operation_id":"direct_ai_123456"})}}]}
        elif q=="approve":
            assert json.loads(last["content"])["status"]=="done"
            out["content"]="sent once"
        elif q=="repeat":
            out={"role":"assistant","tool_calls":[{"id":"call"+str(len(messages)),"type":"function","function":{"name":"archive_search","arguments":"{}"}}]}
        elif q=="slow":
            time.sleep(.8);out["content"]="revoked result"
        elif q=="leak":
            out["content"]="echo "+APIKEY
        body=json.dumps({"choices":[{"message":out}]}).encode()
        self.send_response(200);self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
model=ThreadingHTTPServer(("127.0.0.1",8790),Model)
threading.Thread(target=model.serve_forever,daemon=True).start()
base="http://127.0.0.1:8789"
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
csrf=""
async def request(path,body=None,status=200,auth=True):
    def invoke():
        h={}
        if body is not None:
            h["Content-Type"]="application/json"
            if csrf and auth:h["X-CSRF-Token"]=csrf
        r=urllib.request.Request(base+path,json.dumps(body).encode() if body is not None else None,h)
        try:
            with op.open(r,timeout=12) as x:
                assert x.status==status,(path,x.status,status);return json.loads(x.read())
        except urllib.error.HTTPError as e:
            raw=e.read();assert e.code==status,(path,e.code,status,raw);return json.loads(raw)
    return await asyncio.to_thread(invoke)
def cfg(web_enabled=True,bot_enabled=True,web_role="read"):
    return {"base_url":"http://127.0.0.1:8790/v1","model":"test-model","web_enabled":web_enabled,"bot_enabled":bot_enabled,"role":web_role}
class Event:
    def __init__(self,text,sender=111,private=True):
        self.raw_text=text;self.sender_id=sender;self.is_private=private;self.grouped_id=None;self.message=NS(raw_text=text);self.replies=[]
    async def reply(self,text,**kw):self.replies.append(text)

async def main():
    global csrf
    async def idle():await asyncio.Event().wait()
    server=uvicorn.Server(uvicorn.Config(multi.app,host="127.0.0.1",port=8789,access_log=False,log_level="warning"))
    with patch.object(web.engine,"manage",side_effect=idle):
        task=asyncio.create_task(server.serve())
        try:
            for _ in range(100):
                if server.started:break
                await asyncio.sleep(.05)
            else:raise AssertionError("server failed")
            csrf=(await request("/api/login",{"username":"root","password":"qa-test-admin"}))["csrf"]
            s=await request("/api/ai/settings")
            assert not s["web_enabled"] and not s["bot_enabled"] and not s["has_key"]
            assert s["max_output_tokens"]==0 and s["question_timeout_seconds"]==300
            await request("/api/ai/chat",{"question":"disabled"},status=400)
            assert not calls
            await request("/api/ai/settings",dict(cfg(),api_key=APIKEY),status=403,auth=False)
            s=await request("/api/ai/settings",dict(cfg(),api_key=APIKEY))
            # A password manager inserting a username into the model API URL
            # must never replace the stored endpoint or discard its credential.
            await request("/api/ai/settings",dict(cfg(web_role="send"),base_url="qa-browser-user",password="qa-test-admin"),status=400)
            assert ai_store.provider("main")["api_key"]==APIKEY
            assert (await request("/api/ai/settings"))["base_url"]==cfg()["base_url"]
            await request("/api/ai/settings",dict(cfg(web_role="send"),password="wrong"),status=403)
            assert ai_store.provider("main")["api_key"]==APIKEY
            assert s["has_key"] and APIKEY not in json.dumps(s) and s["role"]=="read" and s["web_enabled"] and s["bot_enabled"]
            # Explicit advanced settings persist; an older client does not reset them.
            s=await request("/api/ai/settings",dict(cfg(),max_output_tokens=8192,question_timeout_seconds=600))
            assert s["max_output_tokens"]==8192 and s["question_timeout_seconds"]==600
            s=await request("/api/ai/settings",cfg())
            assert s["max_output_tokens"]==8192 and s["question_timeout_seconds"]==600
            for invalid in ({"max_output_tokens":1},{"max_output_tokens":16385},{"question_timeout_seconds":29},{"question_timeout_seconds":901},{"max_output_tokens":"8192"}):
                try:await request("/api/ai/settings",dict(cfg(),**invalid),status=400 if invalid=={"max_output_tokens":1} else 422)
                except AssertionError:raise
            s=await request("/api/ai/settings",dict(cfg(),max_output_tokens=0,question_timeout_seconds=300))
            assert s["max_output_tokens"]==0 and s["question_timeout_seconds"]==300
            # Discovery and testing use draft configuration without saving or redirecting keys.
            draft={"base_url":"http://127.0.0.1:8790/v1/","model":"test-model"}
            await request("/api/ai/models",draft,status=403,auth=False)
            r=await request("/api/ai/models",draft)
            assert r["models"]==["other-model","test-model"] and model_calls[-1]==("/v1/models","Bearer "+APIKEY)
            other={"base_url":"http://127.0.0.1:8790/other","api_key":"draft-key"}
            await request("/api/ai/models",other)
            assert model_calls[-1]==("/other/models","Bearer draft-key")
            await request("/api/ai/models",{"base_url":other["base_url"]})
            assert model_calls[-1]==("/other/models",None)
            await request("/api/ai/models",{"base_url":"http://127.0.0.1:8790/redirect","api_key":"draft-key"},status=400)
            assert model_calls[-1]==("/redirect/models","Bearer draft-key")
            assert ai_store.provider("main")["api_key"]==APIKEY
            assert APIKEY not in json.dumps(await request("/api/config/export"))
            from app import credential_backup
            assert APIKEY not in json.dumps(credential_backup.snapshot())
            assert not (await request("/api/mcp/settings"))["keys"]
            assert not (await request("/api/mcp/settings"))["enabled"]
            assert (await request("/api/ai/test",{}))["ok"]
            assert len(calls)==1 and not calls[0].get("tools")
            assert (await request("/api/ai/test",draft))["ok"]
            # Save address change without a key: previous secret must never follow.
            s=await request("/api/ai/settings",dict(cfg(),base_url=other["base_url"]))
            assert not s["has_key"] and ai_store.provider("main")["api_key"]==""
            s=await request("/api/ai/settings",dict(cfg(),api_key=APIKEY))
            assert s["has_key"]

            wal=Path(str(db.DB)+"-wal");before=wal.stat().st_size
            assert (await request("/api/ai/chat",{"question":"toolquery"}))["answer"]=="archive result"
            stored=db.rows("SELECT question,answer,status FROM ai_web_history")
            assert stored==[{"question":"toolquery","answer":"archive result","status":"completed"}]
            after=wal.stat().st_size
            history=await request("/api/ai/chat");assert len(history["messages"])==2 and "synthetic-reasoning-private" not in json.dumps(history)
            assert wal.stat().st_size==after # reading history is read-only; accepted question + final answer intentionally persist
            assert (await request("/api/ai/chat",{"question":"denied"}))["answer"]=="denied safely"
            assert (await request("/api/ai/chat",{"question":"leak"}))["answer"]=="echo [凭据已隐藏]"
            assert (await request("/api/ai/clear",{}))["ok"]
            assert not (await request("/api/ai/chat"))["messages"]
            # Per-workspace config does not leak or implicitly enable.
            wid=(await request("/api/workspaces",{"label":"second"}))["id"]
            assert not (await request("/w/"+wid+"/api/ai/settings"))["has_key"]
            await request("/w/"+wid+"/api/ai/chat",{"question":"test"},status=400)
            from app import workspaces
            workspaces.claim_user(wid,{"id":99122,"name":"Second QA"})
            await request("/w/"+wid+"/api/ai/settings",dict(cfg(bot_enabled=False),api_key="synthetic-second"))
            assert (await request("/w/"+wid+"/api/ai/chat"))["display_name"]=="Second QA"
            assert ai_store.provider(wid)["max_output_tokens"]==0 and ai_store.provider(wid)["question_timeout_seconds"]==300
            assert (await request("/api/ai/chat"))["display_name"]=="我"
            # Disable during outstanding model response; result must not escape.
            rid="revoked_request_123456"
            pending=asyncio.create_task(request("/api/ai/chat",{"question":"slow","request_id":rid},status=400))
            await asyncio.sleep(.2)
            progress=await request("/api/ai/progress?request_id="+rid)
            assert progress["active"] and progress["request_id"]==rid and progress["stage"]=="等待模型响应"
            await request("/api/ai/settings",cfg(web_enabled=False))
            assert not (await request("/api/ai/progress?request_id="+rid))["active"]
            await pending
            assert not any(v.get("request_id")==rid for v in ai_service.PROGRESS.values())
            assert not (await request("/api/ai/chat"))["enabled"]
            await request("/api/ai/settings",cfg())
            # Shared role and independent Bot entry; existing /start behavior.
            await request("/api/ai/settings",cfg(web_role="manage"))
            db.write("UPDATE settings SET value='true' WHERE key='bot_enabled'")
            db.write("UPDATE settings SET value='[111]' WHERE key='allowed_ids'")
            web.engine.bot_status="已连接"
            before=len(calls)
            for e in (Event("/ai botquery",999),Event("/ai botquery",111,False)):
                await web.engine.on_bot(e);assert not e.replies
            assert len(calls)==before
            e=Event("/start");await web.engine.on_bot(e);assert "下载链接" in e.replies[0]
            assert len(calls)==before
            await request("/api/ai/settings",dict(cfg(web_role="manage"),max_output_tokens=8192,question_timeout_seconds=600))
            e=Event("/ai botquery");await web.engine.on_bot(e);assert e.replies==["bot result"]
            assert calls[-1]["max_tokens"]==8192
            e=Event("/ai clear");await web.engine.on_bot(e);assert "清空" in e.replies[0]
            assert not ai_service.history("main","bot_ai","111")["messages"]
            # Revoking allowed IDs prevents AI and all old commands.
            db.write("UPDATE settings SET value='[]' WHERE key='allowed_ids'")
            e=Event("/ai botquery");await web.engine.on_bot(e);assert not e.replies
            # Model loop remains bounded independently of persisted visible chat.
            repeat=await request("/api/ai/chat",{"question":"repeat"})
            assert repeat["answer"] and repeat["tool_calls"]<=2
            assert len(calls)<25
            from app import workspaces
            from telethon import types
            from datetime import datetime,timezone
            workspaces.claim_user("main",{"id":99999,"name":"Synthetic"})
            class Fake:
                def __init__(self):self.sent=[]
                def is_connected(self):return True
                async def get_entity(self,r):return types.Chat(id=abs(r),title="QA",photo=types.ChatPhotoEmpty(),participants_count=1,date=datetime.now(timezone.utc),version=1)
                async def send_message(self,ent,text,**kw):self.sent.append(text);return NS(id=40)
                async def disconnect(self):pass
            fake=Fake();web.engine.user=fake;web.engine.user_status="已连接";web.engine.user_identity={"id":99999}
            await request("/api/ai/settings",cfg(web_role="send"),status=403)
            await request("/api/ai/settings",dict(cfg(web_role="send"),password="qa-test-admin"))
            s=await request("/api/ai/settings",dict(cfg(web_role="send"),max_output_tokens=4096,question_timeout_seconds=300))
            assert s["role"]=="send" and s["max_output_tokens"]==4096 and s["question_timeout_seconds"]==300
            answer=await request("/api/ai/chat",{"question":"给-123发消息：approved","request_id":"same_request_for_approval"})
            assert "发送成功" in answer["answer"] and fake.sent==["approved"]
            await request("/api/ai/chat",{"question":"给-123发消息：approved","request_id":"same_request_for_approval"})
            assert fake.sent==["approved"]
            assert APIKEY not in json.dumps(await request("/api/ai/settings"))
            # A failed history-finalization must not obscure an actual
            # confirmed answer or cause the model/action to be repeated.
            from app import ai_history
            before_calls=len(calls)
            with patch.object(ai_history,"finish",side_effect=OSError("synthetic storage failure")):
                result=await request("/api/ai/chat",{"question":"history write failure","request_id":"history_failure_1234"})
            assert result["answer"]=="OK" and not result["history_saved"] and len(calls)==before_calls+1
            state=await request("/api/ai/chat")
            assert not state["active"] and state["messages"][-1]["status"]=="interrupted"
            print("AI HTTP, provider, Web/Bot permission, no idle writes, revocation and bounds passed")
        finally:
            server.should_exit=True;await task
try:asyncio.run(main())
finally:model.shutdown()
