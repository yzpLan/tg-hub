"""Offline actual Engine.on_bot/on_callback integration: no model/network."""
import asyncio,time
from datetime import datetime,timezone
from types import SimpleNamespace as NS
from unittest.mock import patch
from app import db,web,workspaces,archive_store,ai_service
from telethon import types
assert not db.DB.exists()
db.init()
token="70001:"+"x"*30
db.save_settings({"api_id":12345,"api_hash":"a"*32,"bot_enabled":True,"bot_token":token,"allowed_ids":[111,222]})
workspaces.claim_bot("main",token);workspaces.claim_user("main",{"id":90001,"name":"QA"})
class FakeBot:
    def __init__(self):self.requests=[]
    async def __call__(self,req):self.requests.append(req);return True
class FakeUser:
    def __init__(self):self.sent=[];self.protected={-126};self.history=0
    def is_connected(self):return True
    async def get_entity(self,ref):
        return types.Chat(id=abs(ref),title="QA group "+str(ref),photo=types.ChatPhotoEmpty(),participants_count=1,date=datetime.now(timezone.utc),version=1,noforwards=ref in self.protected)
    async def send_message(self,ent,text,**kw):self.sent.append((-ent.id,text,kw));return NS(id=800)
    async def iter_messages(self,*a,**kw):
        self.history+=1
        if False:yield
    async def get_messages(self,*a,**kw):self.history+=1;return None
e=web.engine;bot=FakeBot();user=FakeUser();e.bot=bot;e.bot_status="已连接";e.bot_identity={"id":"70001","username":"qa_bot"};e.bot_key=(12345,"a"*32,"",True,token)
e.user=user;e.user_status="已连接";e.user_identity={"id":90001}
messages=[];answers=[]
class Event:
    def __init__(self,text="",sender=111,private=True,client=bot,reply=None,data=None,mid=None):
        self.raw_text=text;self.sender_id=sender;self.chat_id=sender;self.is_private=private;self.client=client;self.grouped_id=None
        self.message=NS(raw_text=text,reply_to_msg_id=reply);self.reply_to_msg_id=reply
        self.message_id=mid;self.data=data
    async def reply(self,text,**kw):
        mid=len(messages)+1;messages.append(NS(id=mid,text=text,buttons=kw.get("buttons"),sender=self.sender_id));return NS(id=mid)
    respond=reply
    async def answer(self,*a,**kw):answers.append((a,kw))

def choose(label):
    for m in reversed(messages):
        if isinstance(m.buttons,list):
            for line in m.buttons:
                for b in line:
                    if label in b.text:return (m.id,getattr(b,"data",None) or b.type.data)
    raise AssertionError(("button",label,[(x.text,x.buttons) for x in messages[-4:]]))
async def command(text,**kw):await e.on_bot(Event(text,**kw))
async def click(label=None,*,choice=None,**kw):
    mid,data=choice or choose(label);await e.on_callback(Event(data=data,mid=mid,**kw));return mid,data
async def form(*values):
    for v in values:await command("/input "+v)
def source(chat="-123"):return db.rows("SELECT * FROM sources WHERE chat=?",(chat,))[0]
def rows(table):return db.rows("SELECT * FROM "+table)
async def main():
    with patch.object(ai_service,"_transport",side_effect=AssertionError("menu must not call AI model")):
        await command("/start",sender=999);await command("/start",private=False);assert not messages
        await command("/start");assert bot.requests and bot.requests[0].commands[0].command=="ai"
        await command("/start");assert len(bot.requests)==1
        # Binding checks: wrong sender, message, bot, expired, and replay.
        choice=choose("采集来源")
        before=len(messages);await click(choice=choice,sender=222);await click(choice=(choice[0]+100,choice[1]));await click(choice=choice,client=object());assert len(messages)==before
        await click(choice=choice);assert len(messages)>before
        before=len(messages);await click(choice=choice);assert len(messages)==before
        await command("/start");expired=choose("采集来源");e.bot_menu.tokens[expired[1].decode()[3:]]["expires"]=time.monotonic()-1
        before=len(messages);await click(choice=expired);assert len(messages)==before
        # Source Add via wizard explicit fallback; no history, no model/AI config.
        await command("/sources");await click("添加来源");await form("-123","QA source","-")
        assert source()["enabled"]==1 and source()["archive_started_at"] and user.history==0
        await command("/sources");await click("QA source");await click("编辑")
        # Normal reply to exact force-reply prompt is also supported.
        prompt=messages[-1].id;await command("updated",reply=prompt);await form("wanted")
        assert source()["title"]=="updated" and source()["keyword"]=="wanted"
        await command("/sources");await click("updated");await click("暂停");assert source()["enabled"]==0
        await click("开启");assert source()["enabled"]==1
        archive_store.put("live","","-123","QA",1,datetime.now(timezone.utc),"QA","existing group archive","texts")
        await click("移除（保留归档）");assert source()
        await click("确认移除");assert not rows("sources") and archive_store.has_live("-123",1)
        # Fresh protected group is refused and no source gets created.
        await command("/sources");await click("添加来源");await form("-126","-","-");assert not rows("sources")
        assert user.history==0
        # Schedule wizard saves paused. Run requires preview and callback.
        await command("/schedules");await click("添加定时任务");await form("QA scheduled","-124","0 9 * * *","exact scheduled text")
        assert rows("schedules"),[m.text for m in messages[-12:]]
        schedule=rows("schedules")[0];assert schedule["enabled"]==0 and not user.sent
        await command("/schedules");await click("QA scheduled");await click("立即执行")
        assert any("exact scheduled text" in m.text and "-124" in m.text for m in messages[-3:]) and not user.sent
        send=choose("确认实际发送")
        await click(choice=send,sender=222);assert not user.sent
        await click(choice=send);assert len(user.sent)==1 and user.sent[0][:2]==(-124,"exact scheduled text")
        await click(choice=send);assert len(user.sent)==1
        # New protection after preview blocks actual send; no duplicate.
        await command("/schedules");await click("QA scheduled");await click("立即执行")
        send=choose("确认实际发送");user.protected.add(-124)
        await click(choice=send);assert len(user.sent)==1;user.protected.remove(-124)
        await command("/schedules");await click("QA scheduled");await click("启用");assert not rows("schedules")[0]["enabled"]
        await click("确认启用");assert rows("schedules")[0]["enabled"]==1
        await command("/schedules");await click("QA scheduled");await click("暂停");assert rows("schedules")[0]["enabled"]==0
        # Forward configuration is saved paused and independently enabled.
        await command("/forwarding");await click("添加转发规则");await form("QA rule","-123","-124","-","-","-")
        assert rows("rules")[0]["enabled"]==0
        await command("/forwarding");await click("QA rule");await click("启用");await click("确认启用");assert rows("rules")[0]["enabled"]==1 and len(user.sent)==1
        await command("/forwarding");await click("QA rule");await click("暂停");assert rows("rules")[0]["enabled"]==0
        # Current sender's own Bot download is manageable; never expose other
        # sender's private attachment metadata.
        one=db.enqueue("bot","111",10,"files","owned.apk",20)
        db.enqueue("bot","222",11,"files","other-private.apk",20)
        before=len(messages);await command("/downloads");assert "other-private" not in repr(messages[before:])
        await click("owned.apk");await click("取消下载")
        assert db.rows("SELECT status FROM jobs WHERE id=?",(one["id"],))[0]["status"]=="cancelled"
        # History is a deliberate bounded operation, not automatic on Add.
        await command("/sources");await click("添加来源");await form("-123","new source","-")
        await command("/history");await click("添加历史任务");await form("-123","2027-01-01","2027-01-01","10")
        assert not rows("archive_tasks") and user.history==0
        await click("确认同步");assert rows("archive_tasks")
        await asyncio.gather(*list(web.history_active.values()),return_exceptions=True)
        # Explicit status/log and fallback input never invokes the model.
        await command("/status");await command("/logs")
        await command("/input stray");assert "没有待输入操作" in messages[-1].text
        await command("/start");choice=choose("采集来源")
        db.save_settings({"allowed_ids":[222]});before=len(messages);await click(choice=choice);assert len(messages)==before
        db.save_settings({"allowed_ids":[111,222]})
        await command("/start");choice=choose("采集来源")
        # Another real workspace module with the same permitted sender but a
        # separately verified Bot cannot use this workspace's token.
        import importlib,sys,types as pytypes
        from pathlib import Path
        wid=workspaces.create("QA secondary");pkgname="_qa_menu_"+wid
        pkg=pytypes.ModuleType(pkgname);pkg.__path__=[str(Path(web.__file__).parent)];pkg.__package__=pkgname;pkg.WORKSPACE_ID=wid
        sys.modules[pkgname]=pkg
        second=importlib.import_module(pkgname+".web");second.db.init()
        token2="70002:"+"y"*30;second.db.save_settings({"api_id":12345,"api_hash":"b"*32,"bot_enabled":True,"bot_token":token2,"allowed_ids":[111]})
        workspaces.claim_bot(wid,token2);workspaces.claim_user(wid,{"id":90002,"name":"QA second"})
        e2=second.engine;e2.bot=FakeBot();e2.bot_status="已连接";e2.bot_identity={"id":"70002"};e2.bot_key=(12345,"b"*32,"",True,token2)
        cross=Event(data=choice[1],mid=choice[0],client=e2.bot);assert e2.bot_menu.binding(cross)[0]==wid
        before=len(messages);await e2.on_callback(cross);assert len(messages)==before
        e.bot=FakeBot();await click(choice=choice,client=e.bot);assert len(messages)==before
    print("PASS native commands /ai first; private identity-bound one-use menu; source, automation, download/history, status/logs; exact send confirmation, no model calls or automatic history")
asyncio.run(main())
