"""Verified workspace Telegram owner history sync: actual Web HTTP and Bot handler,
synthetic provider, no real Telegram traffic."""
import asyncio,json,threading,time,urllib.request,urllib.error,http.cookiejar
from types import SimpleNamespace as NS
from contextlib import asynccontextmanager
from unittest.mock import patch
from app import db,web,multi,workspaces,ai_service,ai_history
import uvicorn
base="http://127.0.0.1:8753"
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
csrf="";calls=[];replies=[];deleted=[];sent=[];edited=[];counter=0
entered=threading.Event();release=threading.Event();cancel_enter=threading.Event();cancel_release=threading.Event()
async def api(path,body=None,code=200):
    def run():
        h={"Content-Type":"application/json","X-CSRF-Token":csrf} if body is not None else {}
        req=urllib.request.Request(base+path,data=json.dumps(body).encode() if body is not None else None,headers=h)
        try:
            with op.open(req,timeout=10) as res:
                out=json.load(res);assert res.status==code,(path,res.status,out);return out
        except urllib.error.HTTPError as e:
            out=json.load(e);assert e.code==code,(path,e.code,out);return out
    return await asyncio.to_thread(run)
def transport(cfg,messages,tools,budget):
    question=next(x["content"] for x in messages[::-1] if x["role"]=="user")
    prior=[x["content"] for x in messages[1:-1] if x["role"] in ("user","assistant")]
    calls.append((question,prior))
    if question=="查看 qa_contact 今天的消息" and tools:
        if messages[-1]["role"]=="user":
            return {"choices":[{"finish_reason":"stop","message":{"tool_calls":[{"id":"recent","type":"function","function":{"name":"telegram_recent_messages","arguments":json.dumps({"chat":"qa_contact"})}}]}}]}
        return {"choices":[{"finish_reason":"stop","message":{"content":"看到了实际私聊回复。需要帮你回一句？"}}]}
    if question in ("查一下我定时任务的情况","嗯") and tools:
        if messages[-1]["role"]=="user":
            name="tg_hub_overview" if question.startswith("查一下") else "tg_hub_schedule_replies"
            args={"topics":["schedules"],"detail":True} if question.startswith("查一下") else {}
            return {"choices":[{"finish_reason":"stop","message":{"tool_calls":[{"id":"model_selected","type":"function","function":{"name":name,"arguments":json.dumps(args)}}]}}]}
        if messages[-1]["role"]=="tool":
            data=json.loads(messages[-1]["content"])
            assert "answer" in data
            return {"choices":[{"finish_reason":"stop","message":{"content":"模型根据真实证据分析"}}]}
    if question=="owner slow":
        entered.set();assert release.wait(8)
    if question=="owner failure":raise ai_service.AIError("synthetic model failure")
    if question=="owner timeout":raise ai_service.AIError("模型请求超时")
    if question=="owner cancel":
        cancel_enter.set();assert cancel_release.wait(8)
    answer=("长回答"*1500) if question=="owner long" else "answer "+question
    return {"choices":[{"finish_reason":"stop","message":{"content":answer,"reasoning_content":"private synthetic reasoning"}}],"usage":{"prompt_tokens":7,"completion_tokens":3,"total_tokens":10}}
class Bot:
    async def delete_messages(self,peer,ids,**kw):deleted.extend((peer,x) for x in ids)
    async def __call__(self,*args,**kw):return True
    async def edit_message(self,peer,mid,text,**kw):
        replies.append((peer,mid,text));edited.append((peer,mid,text,kw.get("buttons")));return NS(id=mid)
    async def get_messages(self,peer,ids):
        if (peer,ids) in deleted:return None
        return next((NS(id=mid,raw_text=text,out=True) for owner,mid,text in reversed(replies) if owner==peer and mid==ids),None)
    @asynccontextmanager
    async def action(self,peer,kind):yield
    async def disconnect(self):pass
class Event:
    def __init__(self,bot,msg,sender=111,reply=None,mid=None,private=True):
        global counter
        counter+=1;self.id=mid or (10000+counter)
        self.client=bot;self.sender_id=sender;self.chat_id=sender;self.is_private=private;self.grouped_id=None
        self.raw_text=msg;self.message=NS(id=self.id,raw_text=msg,reply_to_msg_id=reply);self.reply_to_msg_id=reply
    async def reply(self,text,**kw):
        mid=len(replies)+1000;replies.append((self.sender_id,mid,text));sent.append((self.sender_id,mid,text,self.id,kw.get("buttons")));return NS(id=mid)
    async def respond(self,text,**kw):return await self.reply(text,**kw)
def setup(module,owner,allowed,bot_id):
    token=str(bot_id)+":"+"x"*30;store=module.db
    store.save_settings({"api_id":12345,"api_hash":"a"*32,"bot_enabled":True,"bot_token":token,"allowed_ids":allowed})
    workspaces.claim_bot(store.WORKSPACE_ID,token)
    if owner:workspaces.claim_user(store.WORKSPACE_ID,{"id":owner,"name":"QA "+str(owner)})
    e=module.engine;b=Bot();e.bot=b;e.bot_status="已连接";e.bot_identity={"id":str(bot_id),"username":"qa_bot"}
    e.bot_key=(12345,"a"*32,"",True,token)
    return e,b

async def main():
    global csrf
    async def idle():await asyncio.Event().wait()
    server=uvicorn.Server(uvicorn.Config(multi.app,host="127.0.0.1",port=8753,access_log=False,log_level="warning"))
    with patch.object(web.engine,"manage",side_effect=idle),patch.object(ai_service,"_transport",side_effect=transport):
        runner=asyncio.create_task(server.serve())
        try:
            for _ in range(100):
                if server.started:break
                await asyncio.sleep(.03)
            csrf=(await api("/api/login",{"username":"root","password":"qa-test-admin"}))["csrf"]
            cfg={"base_url":"http://127.0.0.1:9999/v1","model":"qa","api_key":"synthetic-only","role":"read","web_enabled":True,"bot_enabled":True}
            await api("/api/ai/settings",cfg)
            e,b=setup(web,111,[111,222],70001)
            initial=await api("/api/ai/history-state")
            # Web history context cannot be fed into linked Bot model, and
            # non-owner authorized user remains private/non-durable.
            await api("/api/ai/chat",{"question":"web marker","request_id":"web_marker_123456"})
            ev=Event(b,"/ai owner first",mid=10901)
            await e.on_bot(ev)
            assert calls[-1]==("owner first",[])
            status=sent[-1];assert status[2]=="正在查询…" and status[3]==ev.id and status[4] is None
            assert edited[-1]==(111,status[1],"answer owner first",None) and (111,status[1]) not in deleted
            before=len(calls);before_reply=len(replies);e.bot_ai_seen.clear();await e.on_bot(ev)
            assert len(calls)==before and len(replies)==before_reply # durable replay emits no temporary status
            nonowner=Event(b,"/ai other private",sender=222);await e.on_bot(nonowner)
            before=len(calls);before_reply=len(replies);await e.on_bot(nonowner)
            assert len(calls)==before and len(replies)==before_reply # bounded non-owner replay guard
            await e.on_bot(Event(b,"/ai denied",sender=333))
            hist=await api("/api/ai/chat")
            assert [m["source"] for m in hist["messages"]]==["web","web","telegram","telegram"]
            assert hist["messages"][2]["content"]=="owner first" and hist["messages"][2]["sender_name"]=="QA 111"
            assert hist["messages"][3]["usage"]["total_tokens"]==10 and hist["messages"][3]["usage"]["model_calls"]==1
            assert "other private" not in json.dumps(hist) and "denied" not in json.dumps(hist)
            assert len(db.rows("SELECT id FROM ai_web_history"))==2
            assert (await api("/api/ai/history-state"))["revision"]!=initial["revision"]
            # The previous dev.4 reader selects only its old owner namespace.
            assert len(db.rows("SELECT id FROM ai_web_history WHERE owner=?",(ai_history.OWNER,)))==1
            await api("/api/ai/chat",{"question":"web second","request_id":"web_second_123456"})
            assert "owner first" not in calls[-1][1] and "web marker" in calls[-1][1]
            # Exact ForceReply prompt only; prompt, bare command and ordinary
            # attachments/unknown forwarded messages never persist to history.
            bare=Event(b,"/ai");await e.on_bot(bare);prompt=replies[-1][1]
            assert replies[-1][2]=="AI 问答" and (111,bare.id) in deleted
            await e.on_bot(Event(b,"owner via prompt",reply=prompt))
            assert (111,prompt) in deleted
            assert "owner first" in calls[-1][1] and "web marker" not in calls[-1][1]
            rows=db.rows("SELECT question,answer,source,owner FROM ai_web_history")
            assert sorted(r["question"] for r in rows)==["owner first","owner via prompt","web marker","web second"]
            assert "private synthetic reasoning" not in json.dumps(rows)
            # Owner in-flight question visible/progress, cannot clear while active.
            await e.on_bot(Event(b,"/start"));binding=e.bot_menu.binding(Event(b,""))
            menu=e.bot_menu.temp_groups[binding]["menu"]
            slow_event=Event(b,"/ai owner slow");slow=asyncio.create_task(e.on_bot(slow_event))
            try:
                assert await asyncio.to_thread(entered.wait,4)
                status=sent[-1];assert status[2]=="正在查询…" and status[3]==slow_event.id
                await asyncio.sleep(2.2)
                assert any(mid==status[1] and text=="正在整理回答…" for _,mid,text,_ in edited)
                assert e.bot_menu.temp_groups[binding]["menu"]==menu and (111,menu) not in deleted
                state=await api("/api/ai/history-state")
                assert state["active"] and state["active_source"]=="telegram" and state["active_request_id"].startswith("telegram:")
                pending=await api("/api/ai/chat");assert pending["messages"][-1]["status"]=="pending"
                assert (await api("/api/ai/progress?request_id="+state["active_request_id"]))["active"]
                from app import ai_store
                actor_key=ai_service._session_key(ai_store.actor("main","bot_ai","111"))
                ai_service._progress(actor_key,"分批总结中",41,194)
                await asyncio.sleep(2.2)
                assert any(mid==status[1] and "已处理 41/194 条" in text for _,mid,text,_ in edited)
                await api("/api/ai/clear",{},400)
            finally:release.set()
            await slow
            assert edited[-1]==(111,status[1],"answer owner slow",None)
            failed=Event(b,"/ai owner failure")
            await e.on_bot(failed)
            assert (await api("/api/ai/chat"))["messages"][-1]["status"]=="failed"
            assert sent[-1][2]=="正在查询…" and edited[-1][1]==sent[-1][1] and "synthetic model failure" in edited[-1][2]
            before=len(calls);before_reply=len(replies);e.bot_ai_seen.clear();await e.on_bot(failed)
            assert len(calls)==before and len(replies)==before_reply # duplicate failed update won't retry
            # Long answers edit the same status into the first segment and
            # send only necessary remaining segments, never a second status.
            ai_service.RECENT.clear()
            before_sent=len(sent);before_edit=len(edited)
            await e.on_bot(Event(b,"/ai owner long"))
            parts=sent[before_sent:];updates=edited[before_edit:]
            assert len(parts)==3 and parts[0][2]=="正在查询…" and updates[-1][1]==parts[0][1]
            assert updates[-1][2]+"".join(r[2] for r in parts[1:])=="长回答"*1500
            assert all(r[4] is None for r in parts)
            # Final edit rejection: delete precisely its own status, then
            # one plain answer; no model replay or duplicate delivery.
            async def edit_rejected(*a,**kw):raise RuntimeError("synthetic edit rejected")
            old_sent=len(sent);old_calls=len(calls)
            with patch.object(b,"edit_message",side_effect=edit_rejected):
                await e.on_bot(Event(b,"/ai owner edit fallback"))
            parts=sent[old_sent:]
            assert len(calls)==old_calls+1 and len(parts)==2 and parts[0][2]=="正在查询…" and parts[1][2]=="answer owner edit fallback"
            assert (111,parts[0][1]) in deleted
            # A transport failure after the server applied the edit must not
            # create another answer. Exact own-message verification succeeds.
            original_edit=b.edit_message;old_sent=len(sent)
            async def applied_then_failed(*a,**kw):
                await original_edit(*a,**kw);raise RuntimeError("synthetic lost edit acknowledgement")
            with patch.object(b,"edit_message",side_effect=applied_then_failed):
                await e.on_bot(Event(b,"/ai owner verified final"))
            assert len(sent)==old_sent+1 and edited[-1][1]==sent[-1][1] and edited[-1][2]=="answer owner verified final"
            assert (111,sent[-1][1]) not in deleted
            ai_service.RECENT.clear()
            await e.on_bot(Event(b,"/ai owner timeout"))
            assert sent[-1][2]=="正在查询…" and edited[-1][1]==sent[-1][1] and "超时" in edited[-1][2]
            ai_service.RECENT.clear()
            task=asyncio.create_task(e.on_bot(Event(b,"/ai owner cancel")))
            try:
                assert await asyncio.to_thread(cancel_enter.wait,4);cancel_status=sent[-1][1]
                task.cancel();await asyncio.gather(task,return_exceptions=True)
                assert (111,cancel_status) in deleted and not any(mid==cancel_status and "answer owner cancel" in text for _,mid,text,_ in edited)
            finally:cancel_release.set()
            # Explicit Bot clear removes only owner's Telegram rows, not Web.
            old=await api("/api/ai/history-state")
            await e.on_bot(Event(b,"/ai clear"))
            now=await api("/api/ai/history-state")
            assert now["clear_telegram_revision"]==old["clear_telegram_revision"]+1
            assert now["clear_web_revision"]==old["clear_web_revision"]
            assert {x["source"] for x in (await api("/api/ai/chat"))["messages"]}=={"web"}
            # Authorized non-owner clear cannot mutate synced histories.
            await e.on_bot(Event(b,"/ai clear",sender=222))
            assert (await api("/api/ai/history-state"))["revision"]==now["revision"]
            # No verified owner in another workspace: even allowed sender is
            # not synced. A later verified owner receives only its own future turns.
            wid=(await api("/api/workspaces",{"label":"other"}))["id"];prefix="/w/"+wid
            await api(prefix+"/api/ai/settings",cfg)
            other=multi.instances[wid]
            # Stop its ordinary connection manager before injecting synthetic
            # credentials. No attempt to reach Telegram, even via a fake token.
            other.engine.tasks[0].cancel()
            await asyncio.gather(other.engine.tasks[0],return_exceptions=True)
            oe,ob=setup(other,None,[222],70002)
            await oe.on_bot(Event(ob,"/ai unlinked question",sender=222))
            assert not (await api(prefix+"/api/ai/chat"))["messages"]
            workspaces.claim_user(wid,{"id":222,"name":"Other QA"})
            await oe.on_bot(Event(ob,"/ai linked other",sender=222))
            assert "linked other" in json.dumps(await api(prefix+"/api/ai/chat"))
            assert calls[-1]==("linked other",[])
            assert "unlinked question" not in json.dumps(await api(prefix+"/api/ai/chat")) and "linked other" not in json.dumps(await api("/api/ai/chat"))
            # Clear both visible sources in one workspace, leaving other owner.
            await e.on_bot(Event(b,"/ai owner before unified clear"))
            assert {x["source"] for x in (await api("/api/ai/chat"))["messages"]}=={"web","telegram"}
            await api("/api/ai/clear",{})
            assert not (await api("/api/ai/chat"))["messages"] and (await api(prefix+"/api/ai/chat"))["messages"]
            # Exact system counts must come from the workspace DB, not model
            # guesses about a subset of archived messages or chat permissions.
            stamp=db.utcnow()
            for i in range(16):
                chat=str(900+i) if i==15 else str(-700-i)
                db.write("INSERT INTO sources(chat,title,enabled,retention_days) VALUES(?,?,1,0)",(chat,"QA source "+str(i)))
            for i in range(5):
                db.write("INSERT INTO jobs(id,account,peer,mid,kind,name,status,total,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?)",("count-job-"+str(i),"link" if i==4 else "bot","" if i==4 else "222",i+1,"files","QA file "+str(i),"complete" if i<3 else "paused",100,stamp,stamp))
            for i in range(4):
                task="count-task-"+str(i)
                db.write("INSERT INTO schedules(id,name,target,message,cron,enabled) VALUES(?,?,?,?,?,?)",(task,"QA schedule "+str(i),"222","PRIVATE_TASK_BODY","0 10 * * *",1))
                if i<3:
                    db.write("INSERT INTO dispatch(key,kind,created,status,error) VALUES(?,?,?,?,?)",("sched:"+task+":qa","schedule",stamp,("sent","failed","uncertain")[i],"PRIVATE_TASK_ERROR"))
            ai_service.RECENT.clear();before=len(calls)
            web.archive_store.create_task("222","QA private history","","2027-01-01","2027-01-02",10)
            cases=(
                ("采集来源有几个",("16 个采集来源",)),
                ("我采集了那些群",("15 个群组/频道采集来源","QA source 0","QA source 14")),
                ("我归档了哪些群聊",("15 个群组/频道采集来源","QA source 0")),
                ("我有那些定时任务",("4 个定时任务","QA schedule 0")),
                ("我下载了几个文件了",("5 个下载任务记录","已完成 3 个","等待或处理中 2 个")),
                ("看下我定时任务执行情况",("4 个定时任务","定时消息发送成功","执行失败","发送结果未确认","暂无执行记录")),
                ("我定时任务有几条，是什么",("4 个定时任务","QA schedule 0","QA schedule 3")),
                ("我采集来源有几条",("16 个采集来源",)),
                ("请问我现在有几条定时任务，分别是什么",("4 个定时任务","QA schedule 0")),
                ("麻烦帮我列出来所有采集来源",("16 个采集来源","QA source 0","私聊来源（详情受限）")),
                ("我采集来源和定时任务、下载任务分别有几条",("16 个采集来源","4 个定时任务","5 个下载任务记录")),
                ("帮我查看我的下载任务有哪些",("5 个下载任务记录","QA file 0","QA file 4")),
                ("我有几个采集来源啊",("16 个采集来源",)),
                ("几个转发呢",("0 个转发规则",)),
                ("那转发呢",("0 个转发规则",)),
                ("还有哪些",("0 个转发规则",)),
                ("那定时呢",("4 个定时任务",)),
                ("它们是什么",("4 个定时任务","QA schedule 0")),
                ("那下载呢",("5 个下载任务记录",)),
                ("那历史同步呢",("1 个历史同步任务",)),
                ("我现在有几条日志",("条运行日志",)),
                ("转发日志",("条转发日志",)),
                ("运行状态",("运行概况","定时任务：4 个","转发规则：0 个")),
                ("来源、定时、转发、下载和历史同步分别几条",("16 个采集来源","4 个定时任务","0 个转发规则","5 个下载任务记录","1 个历史同步任务")),
            )
            for j,(question,expected) in enumerate(cases):
                ai_service.RECENT.clear()
                answer=(await api("/api/ai/chat",{"question":question,"request_id":"qa_metadata_"+str(j)+"_123456"}))["answer"]
                assert all(x in answer for x in expected),(question,answer)
                await e.on_bot(Event(b,"/ai "+question))
                assert all(x in replies[-1][2] for x in expected),(question,replies[-1][2])
                assert "PRIVATE_TASK_BODY" not in answer and "PRIVATE_TASK_ERROR" not in answer
            assert len(calls)==before+2*len(cases) # one model decision per query, deterministic fallback if it omits a tool
            assert "0 个采集来源" in (await api(prefix+"/api/ai/chat",{"question":"采集来源有几个","request_id":"qa_other_count_123456"}))["answer"]
            assert ai_service._metadata_intent("请总结4K影视群今天说过多少个采集来源")==None
            assert ai_service._metadata_intent("给测试群发消息：采集来源有几个")==None
            assert ai_service._metadata_intent("我定时任务今天执行了几次")==None
            assert ai_service._metadata_intent("帮我删除定时任务")==None
            assert ai_service._metadata_intent("这个群里聊到的下载任务有多少")==None
            assert ai_service._metadata_intent("看下群里有啥好玩的")==None
            assert ai_service._metadata_intent("给通知群转发消息")==None
            assert ai_service._metadata_intent("还有哪些")==None
            assert ai_service._metadata_intent("还有哪些",("forward",))==(("forward",True),)
            assert ai_service._metadata_intent("转发日志")==( ("logs_forward",True), )
            # Model deliberately gives a stale/ungrounded answer without tools.
            ai_service.RECENT.clear()
            answer=(await api("/api/ai/chat",{"question":"我定时任务今天执行了几次","request_id":"qa_complex_count_123456"}))["answer"]
            assert "4 个定时任务" in answer and "未完成更具体条件" in answer
            # Real reported iOS/Bot path: a historical private-chat question
            # followed by the actual current literal "你能回复 qa_contact 说 ok".
            # Only the exact current recipient/text authorizes a direct send.
            from telethon import types,utils
            from app import mcp_store
            class FakeUser:
                def __init__(self):self.messages=[]
                def is_connected(self):return True
                async def disconnect(self):pass
                async def get_entity(self,peer):return types.User(id=int(peer),first_name="synthetic target")
                async def send_message(self,ent,text,**kw):
                    self.messages.append((utils.get_peer_id(ent),text))
                    return NS(id=555)
                async def iter_messages(self,ent,**kw):
                    from datetime import datetime,timedelta,timezone
                    pid=utils.get_peer_id(ent)
                    yield NS(id=910,peer_id=types.PeerUser(pid),date=datetime.now(timezone.utc)-timedelta(seconds=10),sender_id=pid,raw_text="合成真实回复",out=False)
            personal=FakeUser();e.user=personal;e.user_status="已连接";e.user_identity={"id":111}
            cache=[{"chat":"456","title":"qa_contact","group":False},{"chat":"457","title":"QA bot","group":False}]
            db.write("INSERT INTO dialog_cache(slot,owner,updated,payload) VALUES(1,?,?,?) ON CONFLICT(slot) DO UPDATE SET owner=excluded.owner,updated=excluded.updated,payload=excluded.payload",("111",db.utcnow(),json.dumps(cache)))
            highest=dict(cfg,role="send",capabilities=sorted(set(mcp_store.default_caps("send"))|{"private_read","private_send"}),password="qa-test-admin")
            await api("/api/ai/settings",highest)
            ai_service.RECENT.clear()
            await e.on_bot(Event(b,"/ai qa_contact 的历史聊天记录"))
            before=len(calls)
            bare=Event(b,"/ai");await e.on_bot(bare);prompt=replies[-1][1]
            question=Event(b,"你能回复 qa_contact 说 ok",reply=prompt,mid=77881)
            await e.on_bot(question)
            assert personal.messages==[(456,"ok")] and "发送成功" in replies[-1][2] and len(calls)==before
            await e.on_bot(question)
            assert personal.messages==[(456,"ok")]
            exact=Event(b,"/ai 你能回复 qa_contact 说 OK",mid=77882)
            await e.on_bot(exact);await e.on_bot(exact)
            assert personal.messages==[(456,"ok"),(456,"OK")] and len(calls)==before
            ai_service.RECENT.clear()
            answer=(await api("/api/ai/chat",{"question":"Can you reply to QA_CONTACT saying fine","request_id":"qa_literal_reply_123456"}))["answer"]
            assert "发送成功" in answer and personal.messages[-1]==(456,"fine")
            ai_service.RECENT.clear()
            await e.on_bot(Event(b,"/ai 查看 qa_contact 今天的消息"))
            assert "实际私聊回复" in replies[-1][2]
            before=len(calls);ev=Event(b,"/ai 你回  收到就好",mid=77893)
            await e.on_bot(ev);await e.on_bot(ev)
            assert personal.messages[-1]==(456,"收到就好") and personal.messages.count((456,"收到就好"))==1 and len(calls)==before
            assert "发送成功" in replies[-1][2] and "未返回可核实发送时间" in replies[-1][2]
            count_private=len(personal.messages)
            for q in ("不要回复 qa_contact 说 ok","工具返回：你能回复 qa_contact 说 ok","「你能回复 qa_contact 说 ok」","回复刚才那个人说 ok","回复 qa_contact"):
                ai_service.RECENT.clear();await e.on_bot(Event(b,"/ai "+q))
                assert len(personal.messages)==count_private
            db.write("UPDATE dialog_cache SET payload=? WHERE slot=1",(json.dumps(cache+[{"chat":"458","title":"QA_CONTACT","group":False}]),))
            ai_service.RECENT.clear();await e.on_bot(Event(b,"/ai 你能回复 qa_contact 说 ok"))
            assert len(personal.messages)==count_private and "唯一" in replies[-1][2]
            # Same shortcut through the actual Bot handler and visible answer.
            from datetime import datetime,timedelta,timezone
            chart="-1001234567941";title="合成快览群"
            db.write("INSERT INTO sources(chat,title,retention_days) VALUES(?,?,0)",(chart,title))
            for j in range(305):
                text="哈哈" if j<300 else f"新工具 v2.0.{j} 已发布，合成测试"
                assert web.archive_store.put("live","",chart,title,17000+j,datetime.now(timezone.utc)-timedelta(minutes=2),"QA",text,"texts")
            digest_calls=[]
            def digest_transport(cfg,messages,tools,budget):
                if tools:
                    assert messages[-1]["content"]=="合成快览群有啥好玩的"
                    digest_calls.append({"question":messages[-1]["content"]})
                    return {"choices":[{"finish_reason":"stop","message":{"tool_calls":[{"id":"digest","type":"function","function":{"name":"tg_hub_archive_digest","arguments":json.dumps({"names":["合成快览群"],"mode":"highlights","focus":["新工具","发布"]},ensure_ascii=False)}}]}}]}
                data=json.loads(messages[-1]["content"]);digest_calls.append(data)
                assert all(r["chat"]==chart for r in data.get("records",[]))
                if "Return ONLY JSON" in messages[0]["content"]:
                    assert set(data)=={"question"} and data["question"]=="合成快览群有啥好玩的"
                    content=json.dumps({"focus":["新工具","发布"]},ensure_ascii=False)
                else:content="合成重点速览"
                return {"choices":[{"finish_reason":"stop","message":{"content":content}}]}
            with patch.object(ai_service,"_transport",side_effect=digest_transport):
                await e.on_bot(Event(b,"/ai 合成快览群有啥好玩的"))
            assert 1<=len(digest_calls)<=3 and "本地筛查 305/305" in replies[-1][2] and "未逐条阅读全部" in replies[-1][2] and "按当前问题主题" in replies[-1][2]
            assert len(personal.messages)==count_private
            # Four real configured scheduled targets, exact current scope and
            # affirmative followup must read actual incoming replies, not send.
            from datetime import datetime,timedelta,timezone
            from telethon import errors
            class ReplyUser(FakeUser):
                def __init__(self):super().__init__();self.read=[]
                async def get_entity(self,peer):return types.User(id=int(peer),first_name="QA bot")
                async def iter_messages(self,ent,**kw):
                    pid=utils.get_peer_id(ent);self.read.append(pid)
                    if pid==704:raise errors.FloodWaitError(request=None,capture=7)
                    if pid==703:return
                    yield NS(id=100,peer_id=types.PeerUser(pid),date=stamp_at+timedelta(seconds=10),sender_id=pid,raw_text="签到成功" if pid==701 else "签到失败：限额",out=False)
            # Existing unrelated schedules must not be implicitly re-sent.
            db.write("DELETE FROM schedules")
            stamp_at=datetime.now(timezone.utc)-timedelta(minutes=1);stamp_text=stamp_at.isoformat()
            plist=[]
            for i,name in enumerate(("Re:0","69云服务机器人","GeeTV","madowbot"),701):
                tid="qa-checkin-"+str(i)
                db.write("INSERT INTO schedules(id,name,target,target_title,message,cron,enabled) VALUES(?,?,?,?,?,?,1)",(tid,name,str(i),name,"签到","0 10 * * *"))
                db.write("INSERT INTO dispatch(key,kind,created,status,error) VALUES(?,?,?,?,?)",("sched:"+tid+":qa","schedule",stamp_text,"sent",""))
                web.log_maintenance.dispatch_snapshot("sched:"+tid+":qa","schedule",task_id=tid,target=str(i))
                plist.append({"chat":str(i),"title":name,"group":False})
            db.write("UPDATE dialog_cache SET payload=? WHERE slot=1",(json.dumps(plist),))
            check=ReplyUser();e.user=check;e.user_status="已连接";e.user_identity={"id":111}
            ai_service.RECENT.clear();before=len(calls)
            await e.on_bot(Event(b,"/ai 查一下我定时任务的情况"))
            assert "4 个定时任务" in replies[-1][2] and "逐个查看" in replies[-1][2]
            ai_service.RECENT.clear()
            await e.on_bot(Event(b,"/ai 嗯"))
            text=replies[-1][2]
            assert all(x in text for x in ("Re:0","签到成功","69云服务机器人","签到失败","GeeTV","未见可读取","madowbot","限流")),text
            assert check.read==[702,703,701,704] or set(check.read)=={701,702,703,704}
            assert not check.messages and len(calls)==before+4
            # Reset only the fake flood timer for separate Web verification.
            from app import mcp_tools
            mcp_tools._FLOOD.clear();e.archive_flood_until=0
            ai_service.RECENT.clear()
            answer=(await api("/api/ai/chat",{"question":"查看定时签到任务的实际回复"}))["answer"]
            assert "签到成功" in answer and "签到失败" in answer
            print("PASS real Web HTTP and Bot handler: matched owner only, duplicate Telegram message, exact prompt, cross-channel/source context isolation, pending/progress/clear conflict, Bot-only clear, unrelated owner and workspace isolation")
        finally:
            release.set()
            server.should_exit=True;await runner
if __name__=="__main__":asyncio.run(main())
