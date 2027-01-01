"""Real HTTP fake model; complete local archive summarization and bounded fallback."""
import asyncio,json,threading,time,urllib.request,urllib.error,http.cookiejar
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from unittest.mock import patch
from app import db,web,multi,ai_service,mcp_tools,ai_store
import uvicorn

seen={};stages={};calls={};budgets={};lock=threading.Lock();base="http://127.0.0.1:8799"
class Model(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_POST(self):
        assert self.path=="/v1/chat/completions" and self.headers.get("Authorization")=="Bearer synthetic-key"
        body=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        m=body["messages"];sys=m[0]["content"];tools=body.get("tools",[])
        q=next((x["content"] for x in m[::-1] if x["role"]=="user"),"")
        try:data=json.loads(q)
        except Exception:data={}
        question=data.get("question",q) if isinstance(data,dict) else q
        with lock:
            calls[question]=calls.get(question,0)+1
            budgets.setdefault(question,[]).append(body["max_tokens"])
        if "Summarize ALL supplied" in sys:
            assert not tools
            records=data["records"]
            with lock:
                seq=stages.setdefault(question,[]);seq.append("batch")
                count=seq.count("batch")
            if "内容审核" in question:
                raw=json.dumps({"choices":[{"finish_reason":"content_filter","message":{"content":None}}]}).encode()
                self.send_response(200);self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw);return
            if ("思考截断" in question or "正文截断" in question) and count==1:
                assert body["max_tokens"]>=4096
                raw=json.dumps({"choices":[{"finish_reason":"length","message":{"content":None if "思考截断" in question else "不完整正文","reasoning_content":"synthetic-reasoning-never-display"}}]}).encode()
                self.send_response(200);self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw);return
            if ("思考截断" in question or "正文截断" in question) and count==2:assert body["max_tokens"]>=8192
            if "首批限流" in question or ("部分结果" in question and count==2):
                self.send_response(429);self.end_headers();return
            with lock:
                seen.setdefault(question,[]).extend((r["chat"],r["message_id"]) for r in records)
            assert not any(any(token in r["text"] for token in ("SECRET_PRIVATE","SECRET_PROTECTED","SECRET_HIDDEN","OUTSIDE_RANGE","DUPLICATE_HISTORY")) for r in records)
            assert all(r["text"].startswith("MSG_") for r in records)
            assert all(len(r["text"])>=600 for r in records if r["message_id"]<9000)
            link=next((r["link"] for r in records if r["link"]),"")
            # Large synthetic batch summaries exercise hierarchical merge.
            text="批次涵盖 "+str(len(records))+" 条 "+link+" "+("要点"*900)
            time.sleep(.035)
            out={"content":text}
        elif "Merge every supplied" in sys:
            assert not tools;stages.setdefault(question,[]).append("merge")
            out={"content":"合并分批要点 "+str(sum(x["records"] for x in data["summaries"]))}
        elif "Answer the user's question" in sys:
            assert not tools;stages.setdefault(question,[]).append("final")
            assert data["processed"]==len(seen.get(question,[]))
            out={"content":"完整归纳本地内容 [来源](https://t.me/c/1234567890/1) [虚构](https://t.me/c/9999999999/2)"}
        elif "Give a final answer now" in sys:
            assert not tools;stages.setdefault(question,[]).append("forced")
            out={"content":"依据已取得的证据总结，未查询其余内容。"}
        elif question=="普通搜索":
            if m[-1]["role"]=="user":
                assert tools;out={"tool_calls":[{"id":"search1","type":"function","function":{"name":"archive_search","arguments":json.dumps({"limit":1})}}]}
            else:out={"content":"普通搜索完成"}
        elif question=="截断工具参数":
            if body["max_tokens"]<8192:
                raw=json.dumps({"choices":[{"finish_reason":"length","message":{"content":None,"tool_calls":[{"invalid":"truncated"}]}}]}).encode()
                self.send_response(200);self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw);return
            out={"content":"重试后已完成，无工具执行"}
        elif question in ("循环查询","预算耗尽"):
            assert tools
            offset=0 if question=="循环查询" else len(m)*20
            count=1 if question=="循环查询" else 8
            out={"tool_calls":[{"id":"r"+str(len(m))+"_"+str(i),"type":"function","function":{"name":"archive_search","arguments":json.dumps({"limit":1,"offset":offset+i})}} for i in range(count)]}
        else:out={"content":"普通问题"}
        raw=json.dumps({"choices":[{"message":out}]},ensure_ascii=False).encode()
        self.send_response(200);self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw)
model=ThreadingHTTPServer(("127.0.0.1",8798),Model);threading.Thread(target=model.serve_forever,daemon=True).start()
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
csrf=""
async def req(path,body=None,status=200):
    def send():
        h={"X-CSRF-Token":csrf}
        if body is not None:h["Content-Type"]="application/json"
        r=urllib.request.Request(base+path,json.dumps(body,ensure_ascii=False).encode() if body is not None else None,h)
        try:
            with op.open(r,timeout=50) as x:
                result=json.loads(x.read());assert x.status==status,(path,x.status,status,result);return result
        except urllib.error.HTTPError as e:
            result=json.loads(e.read());assert e.code==status,(path,e.code,status,result);return result
    return await asyncio.to_thread(send)
def config():
    return {"base_url":"http://127.0.0.1:8798/v1","model":"qa","api_key":"synthetic-key","web_enabled":True,"role":"read"}
def seed(module,groups,number,days=3):
    d=module.db;a=module.archive_store
    today=datetime.now(ZoneInfo(d.settings()["timezone"])).replace(hour=0,minute=0,second=0,microsecond=0)
    for chat,title in groups:
        gen=(today-timedelta(days=10)).astimezone(timezone.utc).isoformat()
        d.write("INSERT INTO sources(chat,title,enabled,retention_days,archive_started_at) VALUES(?,?,1,0,?)",(chat,title,gen))
        for delta in range(days):
            for i in range(number):
                mid=delta*number+i+1;stamp=today-timedelta(days=delta)+timedelta(minutes=i+1)
                assert a.put("live","",chat,title,mid,stamp,"QA","MSG_"+str(mid)+" 内容"*310,"texts",require_enabled=True,generation=gen,ingest_method="event",replayable=True)
    return today
async def ask(question,path=""):
    ai_service.RECENT.clear()
    return await req(path+"/api/ai/chat",{"question":question})
async def main():
    global csrf
    async def idle():await asyncio.Event().wait()
    server=uvicorn.Server(uvicorn.Config(multi.app,host="127.0.0.1",port=8799,access_log=False,log_level="warning"))
    with patch.object(web.engine,"manage",side_effect=idle):
        task=asyncio.create_task(server.serve())
        try:
            for _ in range(100):
                if server.started:break
                await asyncio.sleep(.05)
            assert server.started
            csrf=(await req("/api/login",{"username":"root","password":"admin"}))["csrf"]
            await req("/api/ai/settings",config())
            chat1="-1001234567890";chat2="-1001234567891"
            today=seed(web,[(chat1,"4K影视群"),(chat2,"XP Chat")],45)
            a=web.archive_store
            # Duplicate historical copy is deduped and live record wins.
            assert a.put("history","duplicate",chat1,"4K影视群",1,today+timedelta(minutes=1),"QA","DUPLICATE_HISTORY","texts")
            # Outside range, protected source, private peer, hidden record.
            assert a.put("live","",chat1,"4K影视群",9001,today-timedelta(days=3),"QA","OUTSIDE_RANGE","texts")
            for chat,title,text in (("-1001234567892","Protected QA","SECRET_PROTECTED"),("99331","Private QA","SECRET_PRIVATE")):
                db.write("INSERT INTO sources(chat,title,enabled,retention_days,last_error) VALUES(?,?,0,0,?)",(chat,title,"会话已开启内容保护，无法采集；解除限制后再重试" if chat.startswith("-") else ""))
                assert a.put("live","",chat,title,9002,today,"QA",text,"texts")
            assert a.put("live","",chat1,"4K影视群",9003,today,"QA","SECRET_HIDDEN","texts")
            db.write("INSERT INTO archive_hidden VALUES('live','',?,9003)",(chat1,))
            db.write("INSERT INTO sources(chat,title,retention_days) VALUES('-1001234567893','空群',0)")
            # A new buffered event is visible immediately with no flush request.
            gen=db.rows("SELECT archive_started_at FROM sources WHERE chat=?",(chat1,))[0]["archive_started_at"]
            assert a.put("live","",chat1,"4K影视群",9004,today+timedelta(minutes=58),"QA","MSG_pending","texts",require_enabled=True,generation=gen,ingest_method="event",replayable=True)
            assert not db.rows("SELECT mid FROM archive_records WHERE mid=9004",visible=False)
            q="看下 今天 4k影视群 有什么好玩的"
            first=await ask(q)
            assert first["coverage"]["total"]==46 and first["coverage"]["processed"]==46
            assert len(seen[q])==46==len(set(seen[q]))
            assert not db.rows("SELECT mid FROM archive_records WHERE mid=9004",visible=False) # read summary never drains the pending buffer
            assert "46/46" in first["answer"] and "https://t.me/c/9999999999/2" not in first["answer"]
            q="总结最近三天 4K影视群 和 XP Chat 有哪些更新"
            ai_service.RECENT.clear();pending=asyncio.create_task(req("/api/ai/chat",{"question":q}))
            progress_seen=False
            while not pending.done():
                pr=await req("/api/ai/progress")
                if pr.get("active") and pr.get("total")==271:progress_seen=True
                await asyncio.sleep(.04)
            multiresult=await pending
            assert progress_seen and not (await req("/api/ai/progress"))["active"]
            assert multiresult["coverage"]["processed"]==271==multiresult["coverage"]["total"]
            assert len(seen[q])==271==len(set(seen[q])) and "merge" in stages[q]
            q="总结最近3天全部归档群有什么值得关注"
            allresult=await ask(q);assert allresult["coverage"]["processed"]==271 and len(set(seen[q]))==271
            # Time-of-day range and empty known source.
            q="总结今天 4K影视群 00:00 到 00:10 有什么更新"
            r=await ask(q);assert r["coverage"]["processed"]==9
            q="看下今天空群有什么消息";r=await ask(q);assert r["coverage"]["processed"]==r["coverage"]["total"]==0 and "没有" in r["answer"] and q not in calls
            q="总结今天 4K影视群 部分结果";r=await ask(q)
            assert 0<r["coverage"]["processed"]<r["coverage"]["total"] and "部分结果" in r["answer"]
            q="总结今天 4K影视群 首批限流";r=await ask(q)
            assert r["coverage"]["processed"]==0 and "限流" in r["answer"]
            q="总结最近3天全部归档群预算限制"
            with patch.object(ai_service,"SUMMARY_MAX_CALLS",4):
                r=await ask(q)
            assert 0<r["coverage"]["processed"]<271 and "部分结果" in r["answer"] and r["coverage"]["model_calls"]<=4
            assert (await ask("普通搜索"))["answer"]=="普通搜索完成"
            r=await ask("循环查询");assert r["tool_calls"]==2 and "forced" in stages["循环查询"]
            r=await ask("预算耗尽");assert 16<r["tool_calls"]<=ai_service.MAX_CALLS and "forced" in stages["预算耗尽"]
            for q in ("总结今天4K影视群思考截断","总结今天4K影视群正文截断"):
                r=await ask(q);assert r["coverage"]["processed"]==46==r["coverage"]["total"] and len(seen[q])==46 and "synthetic-reasoning-never-display" not in r["answer"]
            q="总结今天4K影视群内容审核";r=await ask(q)
            assert r["coverage"]["processed"]==0 and "内容审核" in r["answer"] and stages[q].count("batch")==1
            r=await ask("截断工具参数");assert r["tool_calls"]==0 and "重试后已完成" in r["answer"]
            # A manual maximum is honored by *every* summary call; automatic has distinct final budget.
            await req("/api/ai/settings",dict(config(),max_output_tokens=3072,question_timeout_seconds=600))
            q="总结今天4K影视群手动预算";r=await ask(q)
            assert r["coverage"]["processed"]==46 and set(budgets[q])=={3072}
            await req("/api/ai/settings",dict(config(),max_output_tokens=0,question_timeout_seconds=30))
            # Simulate elapsed time only inside AI service: after one completed batch,
            # its existing 30-second request deadline reserves final synthesis, not
            # another fresh 30 seconds for each model call or summary phase.
            from types import SimpleNamespace
            q="总结最近3天全部归档群超时保护"
            started=time.monotonic()
            def simulated_clock():return time.monotonic()+(25 if calls.get(q,0) else 0)
            with patch.object(ai_service,"time",SimpleNamespace(monotonic=simulated_clock)):
                r=await ask(q)
            assert 0<r["coverage"]["processed"]<271 and "部分结果" in r["answer"] and len(budgets[q])<=2
            assert time.monotonic()-started<10 and budgets[q][0]==4096 and budgets[q][-1]==8192
            await req("/api/ai/settings",dict(config(),max_output_tokens=0,question_timeout_seconds=300))
            # Shared MCP query can navigate exact full pages without sampling.
            token,_=db.new_session();subject=ai_store.web_subject(token)
            ctx=mcp_tools.Context(web,lambda:ai_store.actor("main","web_ai",subject))
            offset=0;ids=[]
            while True:
                r=await mcp_tools.execute(ctx,"archive_summary_page",{"names":["4k影视群"],"days":3,"offset":offset})
                assert r["total"]==136
                ids.extend(x["message_id"] for x in r["items"])
                if r["next_offset"] is None:break
                offset=r["next_offset"]
            assert len(ids)==len(set(ids))==136
            try:await mcp_tools.execute(ctx,"archive_summary_page",{"names":["99331"]})
            except mcp_tools.ToolError:pass
            else:raise AssertionError("private chat exposed")
            db.write("INSERT INTO sources(chat,title,retention_days) VALUES('-1001234567894','空群',0)")
            ai_service.RECENT.clear()
            r=await req("/api/ai/chat",{"question":"总结今天空群的消息"},status=400)
            assert "不唯一" in r["detail"]
            from app import archive_summary
            r=archive_summary.natural_range(ctx,"最近3小时")
            assert (datetime.fromisoformat(r["end"])-datetime.fromisoformat(r["start"])).total_seconds()==10800
            r=archive_summary.natural_range(ctx,"昨天到今天")
            assert (datetime.fromisoformat(r["end"])-datetime.fromisoformat(r["start"])).total_seconds()==172800
            r=archive_summary.recognize(ctx,"看看4K影视群有什么更新")
            assert "默认今天" in r["range"] and r["refs"]==[chat1]
            # A separate workspace with a like-named source returns only its own record.
            wid=(await req("/api/workspaces",{"label":"other QA"}))["id"];other=multi.instances[wid]
            await req("/w/"+wid+"/api/ai/settings",config());seed(other,[(chat1,"4K影视群")],1,1)
            q="看下 今天 4K影视群 有什么新消息";r=await ask(q,"/w/"+wid)
            assert r["coverage"]["processed"]==1==r["coverage"]["total"] and len(seen[q])==1
            print("PASS exact user query, 271 complete multi-group 3-day records, hierarchical merge, all groups, date/time, live overlay dedup, hidden/private/protected, partial/429, duplicate/round budget fallback, progress, MCP pages, workspace isolation")
        finally:server.should_exit=True;await task
try:asyncio.run(main())
finally:model.shutdown()
