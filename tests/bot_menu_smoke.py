"""Offline actual Engine.on_bot/on_callback integration: no model/network."""
import asyncio,time
from contextlib import asynccontextmanager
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
    def __init__(self):self.requests=[];self.deleted=[];self.typing=[]
    async def delete_messages(self,owner,ids,**kw):self.deleted.extend((owner,mid) for mid in ids)
    async def send_message(self,owner,text,**kw):return NS(id=99001)
    async def edit_message(self,owner,mid,text,**kw):
        edits.append(mid);messages.append(NS(id=mid,text=text,buttons=kw.get("buttons"),sender=owner));return NS(id=mid)
    @asynccontextmanager
    async def action(self,peer,kind):
        self.typing.append(("start",peer,kind))
        try:yield
        finally:self.typing.append(("stop",peer,kind))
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
    async def respond(self,text,**kw):
        mid=len(messages)+1;messages.append(NS(id=mid,text=text,buttons=kw.get("buttons"),sender=self.sender_id,unquoted=True));return NS(id=mid)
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
def assert_single_frame(owner=111):
    deleted={mid for sender,mid in bot.deleted if sender==owner}
    current={m.id:m for m in messages if m.sender==owner and m.id not in deleted}
    frames=[m for m in current.values() if isinstance(m.buttons,list)]
    assert len(frames)<=1,[(m.id,m.text) for m in frames]
    return frames[0].id if frames else None

async def command(text,**kw):
    await e.on_bot(Event(text,**kw));assert_single_frame(kw.get("sender",111))
async def click(label=None,*,choice=None,**kw):
    mid,data=choice or choose(label);await e.on_callback(Event(data=data,mid=mid,**kw));assert_single_frame(kw.get("sender",111));return mid,data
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
        assert (111,choice[0]) not in bot.deleted and messages[-1].id==choice[0]
        assert choice[1].decode()[3:] not in e.bot_menu.tokens # old feature controls revoked
        await click("主菜单");assert messages[-1].id==choice[0]
        await click("定时任务");assert messages[-1].id==choice[0]
        await command("/sources");pure=incoming[-1][0]
        assert messages[-1].id==choice[0] and (111,pure) in bot.deleted
        await command("/start");expired=choose("采集来源");e.bot_menu.tokens[expired[1].decode()[3:]]["expires"]=time.monotonic()-1
        before=len(messages);await click(choice=expired);assert len(messages)==before
        # Source Add via wizard explicit fallback; no history, no model/AI config.
        await command("/sources");source_menu=messages[-1].id;await click("添加来源");await form("-123","QA source","-")
        assert messages[-1].id==source_menu and edits[-1]==source_menu and choose("QA source")[0]==source_menu
        assert source()["enabled"]==1 and source()["archive_started_at"] and user.history==0
        await command("/sources");source_menu=messages[-1].id;await click("QA source")
        assert messages[-1].id==source_menu
        binding=e.bot_menu.binding(Event());deadline=e.bot_menu.temp_groups[binding]["deadline"]
        e.bot_menu.temp_groups[binding]["deadline"]=deadline-10
        await click("返回列表")
        assert messages[-1].id==source_menu and e.bot_menu.temp_groups[binding]["deadline"]>deadline-1
        await click("QA source")
        nav=choose("返回列表");before=len(messages);await click(choice=nav);await click(choice=nav)
        assert len(messages)==before+2 and edits[-1]==nav[0]
        await click("QA source");await click("编辑")
        # Normal reply to exact force-reply prompt is also supported.
        prompt=messages[-1].id;await command("updated",reply=prompt);await form("wanted")
        assert source()["title"]=="updated" and source()["keyword"]=="wanted"
        assert messages[-1].id==source_menu and "updated" in messages[-1].text
        saved_row=next(m for m in reversed(messages) if m.text=="来源配置已保存")
        saved=saved_row.id
        assert saved_row.buttons is None and saved!=source_menu and assert_single_frame()==source_menu
        await command("/sources");assert messages[-1].id==source_menu and (111,source_menu) not in bot.deleted and (111,saved) not in bot.deleted
        await click("updated");await click("暂停");assert source()["enabled"]==0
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
        result=next(m for m in reversed(messages) if m.text.startswith("已真实发送"))
        assert result.buttons is None and result.id!=send[0] and assert_single_frame()==send[0]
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
        # Minimal unquoted ForceReply with exact one-time reply binding.
        questions=[]
        async def ask(module,kind,subject,question,**kw):
            await kw["on_started"]("synthetic-request")
            assert bot.typing[-1]==("start",int(subject),"typing")
            questions.append((subject,question,kw.get("direct_send",False)));return {"answer":"synthetic answer"}
        with patch.object(ai_store,"actor",return_value={"revision":"qa"}),patch.object(ai_service,"ask",side_effect=ask):
            before=len(messages);await command("/ai@qa_bot");old=incoming[-1][0];old_prompt=messages[-1].id
            assert e.bot_menu.ai_waiting and len(messages)==before+1 and messages[-1].text=="AI 问答" and messages[-1].unquoted
            assert isinstance(messages[-1].buttons,types.ReplyKeyboardForceReply)
            assert (111,old) in bot.deleted and (111,old_prompt) not in bot.deleted
            await command("/ai");cmd=incoming[-1][0];prompt=messages[-1].id
            assert {(111,old),(111,old_prompt),(111,cmd)}<=set(bot.deleted) and (111,prompt) not in bot.deleted
            await command("other sender",sender=222,reply=prompt)
            await command("ordinary text");await command("stale reply",reply=old_prompt);assert not questions
            before=len(bot.deleted);await command("send should not send",reply=prompt);question_id=incoming[-1][0]
            assert set(bot.deleted[before:])=={(111,prompt)} and (111,question_id) not in bot.deleted
            await command("replayed reply",reply=prompt);assert questions==[("111","send should not send",False)]
            assert bot.typing[-1]==("stop",111,"typing")
            await command("/start");ordinary_menu=messages[-1].id
            assert all(b.text!="AI 问答" for row in messages[-1].buttons for b in row)
            before=len(messages);await command("/ai");prompt=messages[-1].id
            assert len(messages)==before+1 and messages[-1].text=="AI 问答" and messages[-1].unquoted
            assert (111,ordinary_menu) not in bot.deleted
            await command("/sources");assert messages[-1].id==ordinary_menu and (111,prompt) not in bot.deleted
            await command("/cancel");await command("stale question",reply=prompt);assert len(questions)==1 and (111,prompt) in bot.deleted
            await command("/ai direct explicit");direct_id=incoming[-1][0];assert questions[-1]==("111","direct explicit",False)
            assert (111,direct_id) not in bot.deleted
            await command("/ai");prompt=messages[-1].id
            forwarded=Event("forwarded text",reply=prompt);forwarded.message.fwd_from=NS()
            await e.on_bot(forwarded);assert len(questions)==2
            async def inspect(url,via):return {"external":True,"items":[{"kind":"files","name":"qa.apk","size":1}]}
            with patch.object(e,"inspect_download",side_effect=inspect):await command("https://example.test/qa.apk",reply=prompt)
            attachment=Event("caption",reply=prompt);attachment.message.photo=NS()
            with patch("app.engine.download_kinds",return_value=["photos"]),patch.object(e,"bot_batch") as batch:
                await e.on_bot(attachment);batch.assert_awaited_once()
            assert len(questions)==2 and e.batches
            await command("real question",reply=prompt);assert questions[-1]==("111","real question",False)
            # Ordinary menu expires after 60s, but the independent AI prompt
            # survives hours of virtual time and unrelated commands.
            await command("/ai");prompt=messages[-1].id;binding=e.bot_menu.binding(Event())
            assert (binding,prompt) not in e.bot_menu.temporary and "expires" not in e.bot_menu.ai_waiting[binding]
            ordinary_menu=e.bot_menu.temp_groups[binding]["menu"]
            await e.bot_menu.expire_temp(time.monotonic()+3600*24)
            assert (111,ordinary_menu) in bot.deleted and (111,prompt) not in bot.deleted and e.bot_menu.ai_waiting[binding]["message"]==prompt
            await command("plain after hours");assert len(questions)==3
            await command("/sources");await click("Positive updated");await click("编辑")
            ordinary_prompt=messages[-1].id
            assert ordinary_prompt!=prompt and binding in e.bot_menu.forms
            await command("long waited AI question",reply=prompt)
            assert questions[-1]==("111","long waited AI question",False) and binding in e.bot_menu.forms
            await command("=",reply=ordinary_prompt);await form("=")
            assert len(questions)==4 and source("555")["title"]=="Positive updated"
            # A delayed AI prompt survives an unrelated ordinary command.
            ev=Event("/ai");entered=asyncio.Event();release=asyncio.Event()
            original_respond=ev.respond
            async def slow_respond(*a,**kw):
                entered.set();await release.wait();return await original_respond(*a,**kw)
            ev.respond=slow_respond
            task=asyncio.create_task(e.on_bot(ev));await entered.wait()
            await command("/status");release.set();await task
            live_prompt=messages[-1].id
            assert e.bot_menu.ai_waiting[binding]["message"]==live_prompt and (111,live_prompt) not in bot.deleted
            # Explicit retrigger while the old prompt is in flight prevents
            # it from rearming after the newer prompt.
            ev=Event("/ai");entered=asyncio.Event();release=asyncio.Event();original_respond=ev.respond
            ev.respond=slow_respond
            task=asyncio.create_task(e.on_bot(ev));await entered.wait()
            await command("/ai");new_prompt=messages[-1].id;release.set();await task
            stale=messages[-1].id
            assert stale!=new_prompt and (111,stale) in bot.deleted and e.bot_menu.ai_waiting[binding]["message"]==new_prompt
            await command("stale while retriggered",reply=stale);assert len(questions)==4
            # Duplicate exact reply while deletion is in flight cannot call
            # the model twice; new group remains independent of old cleanup.
            await command("/ai");prompt=messages[-1].id;entered=asyncio.Event();release=asyncio.Event()
            original=bot.delete_messages
            async def slow_delete(*a,**kw):entered.set();await release.wait();await original(*a,**kw)
            with patch.object(bot,"delete_messages",side_effect=slow_delete):
                task=asyncio.create_task(command("during cleanup",reply=prompt));await entered.wait()
                await command("duplicate while cleaning",reply=prompt);assert len(questions)==4
                release.set();await task
            assert questions[-1]==("111","during cleanup",False)
            await command("after consumed",reply=prompt);assert len(questions)==5
            # Typing feedback is best effort: the model runs exactly once
            # even if entering or leaving the Telegram action fails.
            async def simple_ask(*a,**kw):
                await kw["on_started"]("synthetic-request")
                questions.append(("typing failure",a[-1],False));return {"answer":"synthetic answer"}
            @asynccontextmanager
            async def bad_enter(*a):
                raise RuntimeError("typing unavailable")
                yield
            @asynccontextmanager
            async def bad_exit(*a):
                yield
                raise RuntimeError("typing cleanup unavailable")
            with patch.object(ai_service,"ask",side_effect=simple_ask):
                for unavailable in (bad_enter,bad_exit):
                    with patch.object(bot,"action",side_effect=unavailable):
                        await command("/ai direct query despite typing")
                        assert messages[-1].text=="synthetic answer"
            assert len(questions)==7
            await command("/ai") # leave one unused prompt across ordinary expiry
            unused_ai=messages[-1].id
        # Virtual expiry deletes only ordinary temporary UI + exact commands;
        # actual results, questions, answers and independent AI prompt remain.
        expected={mid for (binding,mid) in e.bot_menu.temporary if binding[1]==111}
        ordinary={mid for mid,text in incoming if text in ("ordinary text","real question","send should not send")}
        assert expected and not expected&ordinary
        answer_ids={m.id for m in messages if m.text=="synthetic answer"}
        assert not expected&answer_ids
        deadlines={deadline for (binding,mid),deadline in e.bot_menu.temporary.items() if binding[1]==111}
        assert len(deadlines)==1 and 0<next(iter(deadlines))-time.monotonic()<=60
        await e.bot_menu.expire_temp(next(iter(deadlines))-.01)
        assert e.bot_menu.ai_waiting and expected&{mid for (binding,mid) in e.bot_menu.temporary if binding[1]==111}==expected
        await e.bot_menu.expire_temp(next(iter(deadlines))+.01)
        assert e.bot_menu.ai_waiting and expected<={mid for owner,mid in bot.deleted if owner==111}
        assert (111,unused_ai) not in bot.deleted
        await command("/cancel");assert not e.bot_menu.ai_waiting and (111,unused_ai) in bot.deleted
        assert not ordinary&{mid for _,mid in bot.deleted} and not answer_ids&{mid for _,mid in bot.deleted}
        # Cleanup retry is bounded (one retry), not persistent/polling.
        await command("/status");binding=e.bot_menu.binding(Event())
        original_delete=bot.delete_messages;attempts=[]
        async def fail_once(owner,ids,**kw):
            attempts.append(ids)
            if len(attempts)==1:raise RuntimeError("simulated transient delete")
            await original_delete(owner,ids,**kw)
        with patch.object(bot,"delete_messages",side_effect=fail_once):
            await command("/sources");assert e.bot_menu.temp_retries and len(attempts)==1
            await e.bot_menu.expire_temp(time.monotonic()+3)
            assert len(attempts)==2 and not e.bot_menu.temp_retries
        # Callback ACK racing a feature switch must never execute stale
        # mutation (even while its one-shot token was already consumed).
        await command("/sources");await click("Positive updated")
        action=choose("暂停");entered=asyncio.Event();release=asyncio.Event()
        race=Event(data=action[1],mid=action[0])
        async def delayed_ack(*a,**kw):entered.set();await release.wait()
        race.answer=delayed_ack
        runner=asyncio.create_task(e.on_callback(race));await entered.wait()
        await command("/status");release.set();await runner
        assert source("555")["enabled"]==1
        # Old mutation on the same reused frame is also stale after a new
        # page rendered during callback ACK. Read-only navigation still works.
        await command("/sources");await click("Positive updated")
        action=choose("暂停");nav=choose("返回列表");entered=asyncio.Event();release=asyncio.Event()
        race=Event(data=action[1],mid=action[0])
        async def delayed_ack_same(*a,**kw):entered.set();await release.wait()
        race.answer=delayed_ack_same
        runner=asyncio.create_task(e.on_callback(race));await entered.wait()
        await click(choice=nav);assert assert_single_frame()==nav[0]
        release.set();await runner
        assert source("555")["enabled"]==1
        # Explicit status/log and fallback input never invokes the model.
        await command("/status")
        db.write("INSERT INTO events(date,level,kind,detail) VALUES(?,?,?,?)",("2090-01-01T01:02:03.456000+00:00","warning","archive","QA private source log details password=hidden-secret https://example.test/path?q=secret"))
        await command("/logs")
        assert "QA private source log details" in messages[-1].text and "详细内容需私聊读取授权" not in messages[-1].text
        assert "2090/01/01 09:02:03.456" in messages[-1].text and "聊天归档 · 警告" in messages[-1].text
        assert "hidden-secret" not in messages[-1].text and "example.test" not in messages[-1].text
        log_menu=messages[-1].id;nextpage=choose("下一页")
        await click(choice=nextpage);assert messages[-1].id==log_menu
        await click("上一页");assert messages[-1].id==log_menu
        stale=choose("下一页");old_delete=len(bot.deleted)
        ev=Event(data=stale[1],mid=stale[0])
        async def absent(*a,**kw):raise RuntimeError("message removed externally")
        ev.edit=absent
        await e.on_callback(ev);replacement=messages[-1].id
        assert replacement!=log_menu and (111,log_menu) in bot.deleted[old_delete:]
        assert stale[1].decode()[3:] not in e.bot_menu.tokens
        before=len(messages);await click(choice=stale);assert len(messages)==before
        await click("主菜单");assert messages[-1].id==replacement and (111,replacement) not in bot.deleted
        await click("定时任务");assert messages[-1].id==replacement
        await command("/logs");bare_log=incoming[-1][0]
        assert messages[-1].id==replacement and (111,bare_log) in bot.deleted
        binding=e.bot_menu.binding(Event());deadline=e.bot_menu.temp_groups[binding]["deadline"]
        await e.bot_menu.expire_temp(deadline+.01)
        assert (111,replacement) in bot.deleted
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
        await e.bot_menu.expire_temp(time.monotonic()+61)
        assert not e.bot.deleted
    await e.bot_menu.stop()
    print("PASS native commands /ai first; private identity-bound one-use menu; source, automation, download/history, status/logs; exact send confirmation, no model calls or automatic history")
async def run():
    try:await main()
    finally:await e.bot_menu.stop()
asyncio.run(run())
