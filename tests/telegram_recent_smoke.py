"""Actual MCP HTTP plus fake Telegram for authorized recent private reads."""
import json,threading,time,http.cookiejar,urllib.request,urllib.error,asyncio
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace as NS
from unittest.mock import patch
from telethon import types,utils
from app import db,web,multi,workspaces,mcp_store
import uvicorn
now=datetime.now(timezone.utc)
class Fake:
    def __init__(self):
        self.entities={701:types.User(id=701,first_name="Re:0"),702:types.User(id=702,first_name="Duplicate"),703:types.User(id=703,first_name="Protected"),704:types.User(id=704,first_name="Duplicate"),-123:types.Chat(id=123,title="Group",photo=types.ChatPhotoEmpty(),participants_count=2,date=now,version=1)}
        self.entities[703].noforwards=True
        self.resolved=[];self.read=[];self.msgs={}
        self.revoke=None
        for chat in self.entities:
            p=types.PeerUser(chat) if chat>0 else types.PeerChat(-chat)
            self.msgs[chat]=[NS(id=mid,peer_id=p,date=now-timedelta(minutes=30-mid),sender_id=chat,raw_text="QA reply "+str(mid),out=False,noforwards=mid==4,ttl_period=1 if mid==5 else None,reply_to_msg_id=1 if mid==2 else None) for mid in range(1,6)]
            self.msgs[chat].append(NS(id=9,peer_id=p,date=now-timedelta(days=2),sender_id=chat,raw_text="OUTSIDE",out=False))
    def is_connected(self):return True
    async def get_entity(self,ref):
        assert type(ref) is int
        self.resolved.append(ref);return self.entities[ref]
    async def get_messages(self,ent,ids):
        data={x.id:x for x in self.msgs[utils.get_peer_id(ent)]}
        if isinstance(ids,list):return [data.get(i) for i in ids]
        return data.get(ids)
    async def iter_messages(self,ent,**kw):
        chat=utils.get_peer_id(ent);self.read.append(chat)
        rows=sorted(self.msgs[chat],key=lambda x:x.date,reverse=True)
        if kw.get("offset_date"):rows=[r for r in rows if r.date<kw["offset_date"]]
        if kw.get("offset_id"):rows=[r for r in rows if r.id<kw["offset_id"]]
        if kw.get("reply_to"):rows=[r for r in rows if getattr(r,"reply_to_msg_id",None)==kw["reply_to"]]
        if self.revoke:self.revoke();self.revoke=None
        for row in rows[:kw.get("limit",50)]:yield row
    async def disconnect(self):pass
fake=Fake()
async def idle():await asyncio.Event().wait()
server=uvicorn.Server(uvicorn.Config(multi.app,host="127.0.0.1",port=8797,log_level="warning",access_log=False))
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
csrf=""
def req(path,body=None,token=None,code=200):
    h={"Accept":"application/json, text/event-stream"}
    if csrf:h["X-CSRF-Token"]=csrf
    if token:h["Authorization"]="Bearer "+token
    if body is not None:h["Content-Type"]="application/json"
    r=urllib.request.Request("http://127.0.0.1:8797"+path,json.dumps(body).encode() if body is not None else None,h)
    try:
        with op.open(r,timeout=15) as x:assert x.status==code;return json.loads(x.read())
    except urllib.error.HTTPError as e:
        raw=json.loads(e.read());assert e.code==code,(path,e.code,raw);return raw
def rpc(token,method,params={}):return req("/mcp",{"jsonrpc":"2.0","id":1,"method":method,"params":params},token)["result"]
def call(token,name,args,ok=True):
    r=rpc(token,"tools/call",{"name":name,"arguments":args})
    assert bool(r.get("isError"))!=ok,r
    return r.get("structuredContent") if ok else r["content"][0]["text"]
with patch.object(web.engine,"manage",side_effect=idle):
    thread=threading.Thread(target=server.run,daemon=True);thread.start()
    try:
        for _ in range(100):
            try:req("/healthz");break
            except OSError:time.sleep(.05)
        csrf=req("/api/login",{"username":"root","password":"qa-test-admin"})["csrf"]
        req("/api/mcp/settings",{"enabled":True})
        workspaces.claim_user("main",{"id":999900,"name":"synthetic"})
        web.engine.user=fake;web.engine.user_status="已连接";web.engine.user_identity={"id":999900}
        cache=[{"chat":str(k),"title":utils.get_display_name(v),"group":k<0} for k,v in fake.entities.items()]
        db.write("INSERT INTO dialog_cache(slot,owner,updated,payload) VALUES(1,?,?,?)",("999900",db.utcnow(),json.dumps(cache)))
        low=req("/api/mcp/keys",{"name":"low","role":"read"})["token"]
        private=req("/api/mcp/keys",{"name":"granted","role":"read","capabilities":["status_read","telegram_read","archive_read","private_read"],"password":"qa-test-admin"})
        token=private["token"]
        assert "telegram_recent_messages" in {x["name"] for x in rpc(token,"tools/list")["tools"]}
        assert "私聊读取" in call(low,"telegram_recent_messages",{"chat":"701"},False)
        before=len(fake.resolved)
        assert call(low,"telegram_recent_messages",{"chat":"Re:0"},False)==call(low,"telegram_recent_messages",{"chat":"unknown"},False)
        assert len(fake.resolved)==before
        for value in ("Re","@Re:0","Duplicate","not cached"):
            call(token,"telegram_recent_messages",{"chat":value},False)
        assert len(fake.resolved)==before
        assert "缓存" in call(token,"telegram_recent_messages",{"chat":"999999"},False)
        assert len(fake.resolved)==before
        x=call(token,"telegram_recent_messages",{"chat":"re:0","start":(now-timedelta(hours=1)).isoformat(),"end":now.isoformat(),"limit":3})
        assert x["chat"]=="701" and x["limited"] and x["next_before_id"]==3 and [r["message_id"] for r in x["items"]]==[3]
        y=call(token,"telegram_recent_messages",{"chat":"701","start":(now-timedelta(hours=1)).isoformat(),"end":now.isoformat(),"before_id":x["next_before_id"]})
        assert [r["message_id"] for r in y["items"]]==[2,1] and not y["limited"]
        z=call(token,"telegram_message_context",{"chat":"Re:0","message_id":2})
        assert z["reply_parent"]["message_id"]==1 and z["target"]["chat"]=="701"
        assert call(token,"telegram_message_replies",{"chat":"Re:0","message_id":1})["items"][0]["message_id"]==2
        assert call(token,"telegram_search",{"chat":"Re:0","query":"QA"})["items"]
        before=len(fake.read);call(token,"telegram_recent_messages",{"chat":"Protected"},False);assert len(fake.read)==before
        assert call(low,"telegram_recent_messages",{"chat":"Group"})["chat"]=="-123"
        future=call(token,"telegram_recent_messages",{"chat":"701","start":(now-timedelta(hours=1)).isoformat(),"end":(now+timedelta(days=1)).isoformat()})
        assert datetime.fromisoformat(future["end"])<=datetime.now(timezone.utc)
        call(token,"telegram_recent_messages",{"chat":"701","start":(now+timedelta(hours=1)).isoformat(),"end":(now+timedelta(days=1)).isoformat()},False)
        db.write("UPDATE dialog_cache SET owner='888888' WHERE slot=1")
        call(token,"telegram_recent_messages",{"chat":"701"},False)
        db.write("UPDATE dialog_cache SET owner='999900' WHERE slot=1")
        wid=req("/api/workspaces",{"label":"separate"})["id"];prefix="/w/"+wid
        req(prefix+"/api/mcp/settings",{"enabled":True})
        other=req(prefix+"/api/mcp/keys",{"name":"other","role":"read"})["token"]
        call(other,"telegram_recent_messages",{"chat":"Re:0"},False)
        fake.revoke=lambda:mcp_store.update_key("main",private["id"],capabilities=sorted(mcp_store.READ_CAPS))
        call(token,"telegram_recent_messages",{"chat":"701"},False)
        print("PASS MCP actual HTTP recent/date/pagination, exact cached display names/default private refusal, no lookup of malformed/unknown, protected/TTL, owner/workspace/revocation, ordinary group, exact replies/context/search")
    finally:server.should_exit=True;thread.join(20)
