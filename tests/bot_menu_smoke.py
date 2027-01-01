"""Offline actual Engine.on_bot/on_callback integration: no model/network."""
import asyncio,time
from datetime import datetime,timezone
from types import SimpleNamespace as NS
from unittest.mock import patch
from app import db,web,workspaces,archive_store,ai_service,ai_store
from telethon import types
assert not db.DB.exists()
db.init()
token="70001:"+"x"*30
db.save_settings({"api_id":12345,"api_hash":"a"*32,"bot_enabled":True,"bot_token":token,"allowed_ids":[111,222]})
workspaces.claim_bot("main",token);workspaces.claim_user("main",{"id":90001,"name":"QA"})
class FakeBot:
    def __init__(self):self.requests=[];self.deleted=[]
    async def delete_messages(self,owner,ids,**kw):self.deleted.extend((owner,mid) for mid in ids)
    async def send_message(self,owner,text,**kw):return NS(id=99001)
    async def __call__(self,req):self.requests.append(req);return True
class FakeUser:
    def __init__(self):self.sent=[];self.protected={-126};self.history=0
    def is_connected(self):return True
    async def get_entity(self,ref):
        if ref>0:return types.User(id=ref,first_name="QA Bot "+str(ref),bot=True,deleted=ref in self.protected)
        return types.Chat(id=abs(ref),title="QA group "+str(ref),photo=types.ChatPhotoEmpty(),participants_count=1,date=datetime.now(timezone.utc),version=1,noforwards=ref in self.protected)
    async def send_message(self,ent,text,**kw):self.sent.append((ent.id if isinstance(ent,types.User) else -ent.id,text,kw));return NS(id=800)
    async def iter_messages(self,*a,**kw):
        self.history+=1
        if False:yield
    async def get_messages(self,*a,**kw):self.history+=1;return None
e=web.engine;bot=FakeBot();user=FakeUser();e.bot=bot;e.bot_status="已连接";e.bot_identity={"id":"70001","username":"qa_bot"};e.bot_key=(12345,"a"*32,"",True,token)
e.user=user;e.user_status="已连接";e.user_identity={"id":90001}
messages=[];answers=[];edits=[];incoming=[]
class Event:
    def __init__(self,text="",sender=111,private=True,client=bot,reply=None,data=None,mid=None):
        self.raw_text=text;self.sender_id=sender;self.chat_id=sender;self.is_private=private;self.client=client;self.grouped_id=None
        self.id=10000+len(incoming);incoming.append((self.id,text))
        self.message=NS(raw_text=text,reply_to_msg_id=reply,id=self.id);self.reply_to_msg_id=reply
        self.message_id=mid;self.data=data
    async def reply(self,text,**kw):
        mid=len(messages)+1;messages.append(NS(id=mid,text=text,buttons=kw.get("buttons"),sender=self.sender_id));return NS(id=mid)
    respond=reply
    async def edit(self,text,**kw):
        edits.append(self.message_id);messages.append(NS(id=self.message_id,text=text,buttons=kw.get("buttons"),sender=self.sender_id));return NS(id=self.message_id)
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
        before=len(messages);await click(choice=choice);assert len(messages)>before and edits[-1]==choice[0]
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
        # Manual Bot lists and writes include configured positive IDs, with
        # no widening of the AI/MCP role or private archive access.
        await command("/sources");await click("添加来源");await form("555","Positive source","-")
        assert source("555")["enabled"]==1
        await command("/sources");await click("Positive source");await click("暂停");assert source("555")["enabled"]==0
        await click("开启");assert source("555")["enabled"]==1
        await command("/sources");await click("Positive source");await click("编辑");await form("Positive updated","-")
        assert source("555")["title"]=="Positive updated"
        await command("/schedules");await click("添加定时任务");await form("Positive schedule","777","0 9 * * *","positive exact")
        await command("/schedules");await click("Positive schedule");await click("立即执行")
        send=choose("确认实际发送");assert not any(x[0]==777 for x in user.sent)
        await click(choice=send);await click(choice=send)
        assert [x[:2] for x in user.sent if x[0]==777]==[(777,"positive exact")]
        await command("/schedules");await click("Positive schedule");await click("启用");await click("确认启用")
        assert db.rows("SELECT enabled FROM schedules WHERE name='Positive schedule'")[0]["enabled"]==1
        await command("/forwarding");await click("添加转发规则");await form("Positive rule","555","777","-","-","-")
        await command("/forwarding");await click("Positive rule");await click("启用");await click("确认启用")
        assert db.rows("SELECT enabled FROM rules WHERE name='Positive rule'")[0]["enabled"]==1
        # AI one-shot exact ForceReply: no persistent ordinary chat, no mutation.
        questions=[]
        async def ask(module,kind,subject,question,**kw):
            questions.append((subject,question,kw.get("direct_send",False)));return {"answer":"synthetic answer"}
        with patch.object(ai_store,"actor",return_value={"revision":"qa"}),patch.object(ai_service,"ask",side_effect=ask):
            await command("/ai");prompt=messages[-1].id
            assert e.bot_menu.ai_prompts and messages[-1].buttons is not None
            await command("ordinary text");await command("wrong reply",reply=prompt+123)
            await command("other sender",reply=prompt,sender=222);assert not questions
            await command("send should not send",reply=prompt)
            await command("replayed reply",reply=prompt);assert questions==[("111","send should not send",False)]
            await command("/start");await click("AI 问答");prompt=messages[-1].id
            await command("/cancel");await command("stale question",reply=prompt);assert len(questions)==1
            await command("/ai direct explicit");assert questions[-1]==("111","direct explicit",False)
            await command("/ai");prompt=messages[-1].id
            async def inspect(url,via):return {"external":True,"items":[{"kind":"files","name":"qa.apk","size":1}]}
            with patch.object(e,"inspect_download",side_effect=inspect):await command("https://example.test/qa.apk",reply=prompt)
            assert len(questions)==2 and e.batches
            await command("real question",reply=prompt);assert questions[-1]==("111","real question",False)
        # Virtual expiry deletes only tracked temporary UI + exact commands;
        # actual task results, questions and answers were never tracked.
        expected={mid for (binding,mid) in e.bot_menu.temporary if binding[1]==111}
        ordinary={mid for mid,text in incoming if text in ("ordinary text","real question","send should not send")}
        assert expected and not expected&ordinary
        answer_ids={m.id for m in messages if m.text=="synthetic answer"}
        assert not expected&answer_ids
        await e.bot_menu.expire_temp(time.monotonic()+301)
        assert expected<={mid for owner,mid in bot.deleted if owner==111}
        assert not ordinary&{mid for _,mid in bot.deleted} and not answer_ids&{mid for _,mid in bot.deleted}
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
    await e.bot_menu.stop()
    print("PASS native commands /ai first; private identity-bound one-use menu; source, automation, download/history, status/logs; exact send confirmation, no model calls or automatic history")
asyncio.run(main())
