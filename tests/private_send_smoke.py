"""Opt-in private direct text only, real MCP HTTP and synthetic Telegram."""
import asyncio,json,urllib.request,urllib.error,http.cookiejar
from datetime import datetime,timezone
from types import SimpleNamespace as NS
from unittest.mock import patch
from telethon import types
from app import db,web,multi,workspaces,mcp_store,mcp_tools,mcp_service
import uvicorn

base="http://127.0.0.1:8784";csrf="";op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
async def req(path,body=None,status=200,token=None):
    def invoke():
        headers={"Accept":"application/json, text/event-stream","X-CSRF-Token":csrf}
        if token:headers["Authorization"]="Bearer "+token
        if body is not None:headers["Content-Type"]="application/json"
        r=urllib.request.Request(base+path,json.dumps(body,ensure_ascii=False).encode() if body is not None else None,headers=headers)
        try:
            with op.open(r,timeout=10) as x:
                data=json.load(x);assert x.status==status,(path,x.status,status,data);return data
        except urllib.error.HTTPError as e:
            data=json.load(e);assert e.code==status,(path,e.code,status,data);return data
    return await asyncio.to_thread(invoke)

async def discover(token):
    r=(await req("/mcp",{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}},token=token))["result"]
    return {x["name"]:x for x in r["tools"]}

async def call(token,name,args={},ok=True):
    r=(await req("/mcp",{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":name,"arguments":args}},token=token))["result"]
    assert bool(r.get("isError"))!=ok,(name,r)
    assert "Telegram查询超过速率限制" not in json.dumps(r,ensure_ascii=False),(name,r)
    return r.get("structuredContent",{})

class Fake:
    def __init__(self):self.sent=[];self.lookups=[];self.switch=False
    def is_connected(self):return True
    async def disconnect(self):pass
    async def get_entity(self,r):
        self.lookups.append(r)
        if r>0:
            if self.switch and self.lookups.count(r)>1:web.engine.user_identity={"id":999999}
            return types.User(id=r+1 if r==714 else r,first_name="QA recipient",bot=r==712,deleted=r==715,restricted=r==713,min=r==716)
        return types.Chat(id=abs(r),title="QA group",photo=types.ChatPhotoEmpty(),participants_count=1,date=datetime.now(timezone.utc),version=1,noforwards=r==-126)
    async def send_message(self,ent,text,**kw):
        self.sent.append((ent.id if isinstance(ent,types.User) else -ent.id,text,kw));return NS(id=100)
    async def forward_messages(self,*a,**kw):raise AssertionError("private forward must not be attempted")
    async def get_messages(self,*a,**kw):raise AssertionError("direct send must not read private messages")

def args(chat,text="exact private text",i=1):return {"chat":str(chat),"text":text,"operation_id":"private_op_"+str(i).zfill(10)}
async def main():
    global csrf
    async def idle():await asyncio.Event().wait()
    server=uvicorn.Server(uvicorn.Config(multi.app,host="127.0.0.1",port=8784,log_level="warning",access_log=False))
    with patch.object(web.engine,"manage",side_effect=idle):
        runner=asyncio.create_task(server.serve())
        try:
            for _ in range(100):
                if server.started:break
                await asyncio.sleep(.05)
            csrf=(await req("/api/login",{"username":"root","password":"qa-test-admin"}))["csrf"]
            workspaces.claim_user("main",{"id":123999,"name":"QA owner"})
            fake=Fake();web.engine.user=fake;web.engine.user_status="已连接";web.engine.user_identity={"id":123999}
            rows=[{"chat":str(i),"title":"QA "+str(i),"group":False} for i in (711,712,713,714,715,716)]
            rows.extend(({"chat":"-123","title":"QA group","group":True},
                         {"chat":"717","title":"Collision","group":False},
                         {"chat":"-124","title":"collision","group":True},
                         {"chat":"718","title":"Twin","group":False},
                         {"chat":"719","title":"TWIN","group":False}))
            db.write("INSERT INTO dialog_cache(slot,owner,updated,payload) VALUES(1,?,?,?)",("123999",db.utcnow(),json.dumps(rows)))
            await req("/api/mcp/settings",{"enabled":True})
            default=mcp_store.default_caps("send")
            assert "private_send" not in default
            full=sorted(set(default)|{"private_send"})
            assert "private_read" not in full
            await req("/api/mcp/keys",{"name":"bad-low","role":"manage","capabilities":["private_send"],"password":"qa-test-admin"},400)
            await req("/api/mcp/keys",{"name":"bad-no-send","role":"send","capabilities":["private_send"],"password":"qa-test-admin"},400)
            await req("/api/mcp/keys",{"name":"bad-no-password","role":"send","capabilities":full},403)
            key=await req("/api/mcp/keys",{"name":"QA highest","role":"send","password":"qa-test-admin"})
            token=key["token"];path="/api/mcp/keys/"+key["id"]
            assert "private_send" not in key["capabilities"]
            low=await req("/api/mcp/keys",{"name":"QA low","role":"read"})
            assert "send_message" not in await discover(low["token"])
            assert "send_message" in await discover(token)
            before=len(fake.lookups);await call(token,"send_message",args(711),False);await call(token,"send_message",args("QA 711"),False)
            assert len(fake.lookups)==before
            change={"name":"QA highest","role":"send","enabled":True,"capabilities":full}
            await req(path,change,403);await req(path,dict(change,password="wrong"),403)
            saved=await req(path,dict(change,password="qa-test-admin"))
            assert "private_send" in saved["capabilities"] and "private_read" not in saved["capabilities"]
            # Ordinary edits preserve explicit grant, not expand/regrant.
            assert "private_send" in (await req(path,dict(change,name="renamed")))["capabilities"]
            change["name"]="renamed"
            tool=(await discover(token))["send_message"]
            assert "private_send" in tool["description"] and "display name" in tool["inputSchema"]["properties"]["chat"]["description"]
            assert (await call(token,"send_message",args("qa 711")))["status"]=="done"
            assert fake.sent[-1]==(711,"exact private text",{"parse_mode":None,"link_preview":False})
            assert (await call(token,"send_message",args(711)))["status"]=="done" and len(fake.sent)==1
            assert (await call(token,"send_message",args("QA 711")))["status"]=="done" and len(fake.sent)==1
            await call(token,"send_message",args(711,"different"),False);assert len(fake.sent)==1
            assert (await call(token,"send_message",args("Qa 712","bot text",2)))["status"]=="done" and fake.sent[-1][0]==712
            assert (await call(token,"send_message",args(712,"bot text",2)))["status"]=="done" and len(fake.sent)==2
            # Private read is a separate capability.
            await call(token,"archive_search",{"chat":"711"},False)
            assert all(r["chat"].startswith("-") for r in (await call(token,"list_chats"))["items"])
            # Independent synthetic phases, not a test of throughput: reset
            # this key's in-memory network window; dedicated rate smoke covers
            # the unmodified production limit.
            mcp_service.WINDOWS.pop((key["id"],True),None)
            before=len(fake.lookups);await call(token,"send_message",args(799,"unknown",3),False)
            for n in ("QA 71","@qa711","https://t.me/qa711","unknown","Collision","Twin","QA group"):
                await call(token,"send_message",args(n,"ambiguous or unsupported",30),False)
            assert len(fake.lookups)==before
            # Name resolution must not reveal or select another workspace's cache.
            wid=(await req("/api/workspaces",{"label":"QA other"}))["id"]
            await req("/w/"+wid+"/api/mcp/settings",{"enabled":True})
            other=await req("/w/"+wid+"/api/mcp/keys",{"name":"other highest","role":"send","capabilities":full,"password":"qa-test-admin"})
            await call(other["token"],"send_message",args("QA 711","other workspace",31),False)
            assert len(fake.lookups)==before
            for i in (713,714,715,716):
                await call(token,"send_message",args(i,"blocked",i),False)
            assert len(fake.sent)==2
            await call(token,"forward_message",{"chat":"-123","target":"711","message_id":1,"operation_id":"private_forward_0001"},False)
            db.write("INSERT INTO schedules(id,name,target,message,cron,enabled) VALUES('private-schedule','QA schedule','711','text','0 10 * * *',0)")
            await call(token,"enable_automation",{"kind":"schedule","id":"private-schedule","operation_id":"private_enable_0001"},False)
            assert db.rows("SELECT enabled FROM schedules WHERE id='private-schedule'")[0]["enabled"]==0
            # Model-selected operations are not literal private-send authority.
            actor=mcp_store.authenticate(token)
            model=mcp_tools.Context(web,lambda:actor,direct_send=True)
            for recipient in (711,"QA 711"):
                try:await mcp_tools.execute(model,"send_message",args(recipient,"model selected",8))
                except mcp_tools.ToolError:pass
                else:raise AssertionError("model-selected private send allowed")
            mcp_service.WINDOWS.pop((key["id"],True),None)
            # Exact account identity rechecked between the preflight and
            # committed execution, not merely at cache lookup.
            fake.lookups.clear();fake.switch=True
            out=await call(token,"send_message",args(711,"account changed",9));assert out["status"]=="failed"
            fake.switch=False;web.engine.user_identity={"id":123999}
            assert len(fake.sent)==2
            assert (await call(token,"send_message",args(-123,"group unchanged",10)))["status"]=="done" and fake.sent[-1][0]==-123
            # Revocation between reservation and execution cannot deliver.
            actor=mcp_store.authenticate(token)
            claim=mcp_store.reserve_direct(actor,"send",{"target":"711","text":"revoked"},"private_reserve_0001")["claim"]
            await req(path,dict(change,capabilities=default))
            assert (await mcp_tools.execute_operation(web,claim))["status"]=="failed" and len(fake.sent)==3
            await req(path,change,403)
            await req(path,dict(change,password="qa-test-admin"))
            # Cache tied to verified connected owner, not another account.
            db.write("UPDATE dialog_cache SET owner='999999'")
            before=len(fake.lookups);await call(token,"send_message",args(711,"wrong cache owner",11),False)
            await call(token,"send_message",args("QA 711","wrong cache owner",12),False);assert len(fake.lookups)==before
            db.write("UPDATE dialog_cache SET owner='123999'")
            # First new policy migration strips accidental preexisting cap,
            # later restarts retain explicitly granted consent.
            with db.conn() as c:mcp_store.migrate_private_send(c)
            assert "private_send" in mcp_store.authenticate(token)["capabilities"]
            with db.conn() as c:
                c.execute("DELETE FROM mcp_policy WHERE version=11511")
                mcp_store.migrate_private_send(c)
            assert "private_send" not in mcp_store.authenticate(token)["capabilities"]
            assert len(fake.sent)==3
            print("PASS external MCP tool discovery and exact cached private display name/ID, canonical replay, ambiguous/fuzzy/username denied, separate private_read, protected/wrong peer/account/workspace isolation, direct flag, revocation, group unchanged, migration default off")
        finally:server.should_exit=True;await runner
asyncio.run(main())
