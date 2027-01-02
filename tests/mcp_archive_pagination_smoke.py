"""Real Streamable HTTP, synthetic multigroup archive pagination and permissions."""
import json,threading,time,urllib.request,urllib.error,http.cookiejar
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from app import db,web,multi
from app.version import VERSION
import uvicorn

assert not db.DB.exists()
server=uvicorn.Server(uvicorn.Config(multi.app,host="127.0.0.1",port=8797,log_level="warning",access_log=False))
thread=threading.Thread(target=server.run,daemon=True);thread.start()
base="http://127.0.0.1:8797"
browser=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
csrf=""
def req(path,body=None,code=200,token=None):
    headers={"Accept":"application/json, text/event-stream"}
    if csrf:headers["X-CSRF-Token"]=csrf
    if token:headers["Authorization"]="Bearer "+token
    if body is not None:headers["Content-Type"]="application/json"
    r=urllib.request.Request(base+path,json.dumps(body).encode() if body is not None else None,headers)
    try:
        with browser.open(r,timeout=12) as x:
            assert x.status==code
            raw=x.read();return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        assert e.code==code,(path,e.code,code)
        return json.loads(e.read())
def rpc(token,method,params=None,code=200):
    return req("/mcp",{"jsonrpc":"2.0","id":1,"method":method,"params":params or {}},token=token,code=code)
def call(token,name,args={},ok=True):
    result=rpc(token,"tools/call",{"name":name,"arguments":args})["result"]
    assert bool(result.get("isError"))!=ok,(name,result.get("isError"))
    return result.get("structuredContent",{})
try:
    for _ in range(80):
        try:req("/healthz");break
        except OSError:time.sleep(.1)
    else:raise AssertionError("server unavailable")
    csrf=req("/api/login",{"username":"root","password":"qa-test-admin"})["csrf"]
    req("/api/mcp/settings",{"enabled":True})
    key=req("/api/mcp/keys",{"name":"qa-read","role":"read"})
    token=key["token"]
    assert rpc(token,"initialize",{"protocolVersion":"2025-11-25","clientInfo":{"name":"qa","version":"1"},"capabilities":{}})["result"]["serverInfo"]["version"]==VERSION
    names={x["name"] for x in rpc(token,"tools/list")["result"]["tools"]}
    assert {"archive_highlights","archive_summary_page","archive_search","archive_sources","system_status","automation_list"}<=names and "send_message" not in names
    today=datetime.now(ZoneInfo(db.settings()["timezone"])).replace(hour=0,minute=0,second=0,microsecond=0)
    a=web.archive_store
    refs=("-1001234567890","-1001234567891")
    titles=("QA first","QA second")
    gen=(today-timedelta(days=10)).astimezone(timezone.utc).isoformat()
    expected={}
    for chat,title in zip(refs,titles):
        db.write("INSERT INTO sources(chat,title,enabled,retention_days,archive_started_at) VALUES(?,?,1,0,?)",(chat,title,gen))
        for day in range(3):
            for i in range(45):
                mid=day*45+i+1
                body="QA synthetic "+str(mid)+" "+("full body"*40)
                if chat==refs[0] and mid==1:body="Long synthetic "+("全文"*1900)
                stamp=today-timedelta(days=day)+timedelta(minutes=i+1)
                assert a.put("live","",chat,title,mid,stamp,"QA",body,"texts")
                expected[chat,mid]=body
    assert a.put("history","dupe",refs[0],titles[0],1,today+timedelta(minutes=1),"QA","DUPLICATE","texts")
    assert a.put("live","",refs[0],titles[0],9001,today-timedelta(days=3),"QA","OUTSIDE","texts")
    for chat,title,text in (("-1001234567892","Protected QA","PROTECTED"),("99331","Private QA","PRIVATE")):
        db.write("INSERT INTO sources(chat,title,enabled,retention_days,last_error) VALUES(?,?,0,0,?)",(chat,title,"会话已开启内容保护，无法采集；解除限制后再重试" if chat.startswith("-") else ""))
        assert a.put("live","",chat,title,9002,today,"QA",text,"texts")
    assert a.put("live","",refs[0],titles[0],9003,today,"QA","HIDDEN","texts")
    db.write("INSERT INTO archive_hidden VALUES('live','',?,9003)",(refs[0],))
    db.write("INSERT INTO schedules(id,name,target,message,cron,enabled) VALUES('qa-group','QA group schedule',?,'QA text','0 10 * * *',0)",(refs[0],))
    db.write("INSERT INTO schedules(id,name,target,target_title,message,cron,enabled) VALUES('qa-private','QA private schedule','99331','PRIVATE TARGET TITLE','PRIVATE TASK BODY','0 10 * * *',1)")
    db.write("INSERT INTO schedules(id,name,target,target_title,message,cron,enabled) VALUES('qa-bot','QA bot schedule','99332','BOT TARGET TITLE','BOT TASK BODY','0 11 * * *',0)")
    db.write("INSERT INTO schedules(id,name,target,target_title,message,cron,enabled) VALUES('qa-never','QA never schedule','99333','NEVER TARGET TITLE','NEVER TASK BODY','0 12 * * *',1)")
    for rid,status,stamp,peer in (("qa-group","sent","2027-01-01T00:00:00+00:00",refs[0]),("qa-private","uncertain","2027-01-02T00:00:00+00:00","99331"),("qa-bot","failed","2027-01-03T00:00:00+00:00","99332")):
        dispatch="sched:"+rid+":qa"
        db.write("INSERT INTO dispatch(key,kind,created,status,error) VALUES(?,'schedule',?,?,?)",(dispatch,stamp,status,"PRIVATE ERROR BODY" if status!="sent" else ""))
        # Private task has typed snapshot; group/bot legacy dispatch fallback.
        if rid=="qa-private":web.log_maintenance.dispatch_snapshot(dispatch,"schedule",task_id=rid,target=peer)
    db.write("INSERT INTO rules(id,name,source,target,source_title,target_title,include,exclude,prefix,enabled) VALUES('qa-forward-private','QA private rule',?,'99331','QA group','PRIVATE TARGET TITLE','private include','','private prefix',0)",(refs[0],))
    db.write("INSERT INTO rules(id,name,source,target,include,exclude,prefix,enabled) VALUES('qa-forward-group','QA group rule',?,?,'','','',0)",refs)
    a.create_task("99331","PRIVATE HISTORY TITLE","","2027-01-01","2027-01-02",10)
    a.create_task(refs[0],"QA group history","","2027-01-01","2027-01-02",10)
    for i,(account,peer,name,status) in enumerate((("bot","99331","private-attachment.jpg","complete"),("user","99332","private-document.pdf","paused"),("user",refs[0],"group-file.zip","complete"),("link","fake-link-hash","https://example.test/signed?secret=QA","failed"),("bot","99333","/data/private/local-attachment.mp4","complete"))):
        db.write("INSERT INTO jobs(id,account,peer,mid,kind,name,status,total,path,error,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",("qa-job-"+str(i),account,peer,i+1,"files",name,status,100+i,"/data/private/file","PRIVATE ERROR BODY",gen,gen))
    assert a.put("live","",refs[0],titles[0],9004,today+timedelta(minutes=58),"QA","PENDING","texts",require_enabled=True,generation=gen,ingest_method="event",replayable=True)
    expected[refs[0],9004]="PENDING"
    assert not db.rows("SELECT mid FROM archive_records WHERE mid=9004",visible=False)
    for i in range(12):db.write("INSERT INTO sources(chat,title,enabled,retention_days) VALUES(?,?,0,0)",(str(-18000-i),"QA empty source "+str(i)))
    status=call(token,"system_status")
    assert status["version"]==VERSION and status["sources"]==16 and status["scheduled_tasks"]==4 and status["download_tasks"]==5 and status["downloads_completed"]==3 and status["sources_enabled"]==2 and status["waiting_downloads"]==1 and status["forwarding_rules"]==2 and status["history_tasks"]==2
    sources=call(token,"archive_sources")
    assert sources["total"]==16 and {r["chat"] for r in sources["items"]}>=set(refs)
    assert all(r["chat"]!="99331" for r in sources["items"])
    assert len(call(token,"archive_sources",{"limit":5,"offset":10})["items"])==5
    hidden_source=next(r for r in sources["items"] if r["chat_redacted"]);assert hidden_source["title"] is None and hidden_source["live_count"]==1
    sched=call(token,"automation_list",{"kind":"schedule"})
    assert sched["total"]==4
    by_id={r["id"]:r for r in sched["items"]}
    assert by_id["qa-group"]["last_run_status"]=="sent" and by_id["qa-group"]["target"]==refs[0]
    assert by_id["qa-private"]["last_run_status"]=="uncertain" and by_id["qa-private"]["target"] is None and by_id["qa-private"]["target_title"] is None and by_id["qa-private"]["message"] is None
    assert by_id["qa-bot"]["last_run_status"]=="failed" and by_id["qa-never"]["last_run_status"]=="never"
    assert by_id["qa-private"]["last_run_at"]=="2027-01-02T00:00:00+00:00" and "PRIVATE ERROR BODY" not in json.dumps(sched)
    assert len(call(token,"automation_list",{"kind":"schedule","limit":2,"offset":2})["items"])==2
    assert "PRIVATE TARGET TITLE" not in json.dumps(sched) and "PRIVATE TASK BODY" not in json.dumps(sched)
    rules=call(token,"automation_list",{"kind":"forward"});assert rules["total"]==2
    rule=next(r for r in rules["items"] if r["id"]=="qa-forward-private")
    assert rule["target"] is None and rule["target_title"] is None and rule["include"] is None and rule["prefix"] is None
    histories=call(token,"archive_history_tasks");assert histories["total"]==2
    assert any(r["chat_redacted"] and r["title"] is None and r["chat"] is None for r in histories["items"])
    jobs=call(token,"downloads_list");assert jobs["total"]==5
    assert {r["name"] for r in jobs["items"]}>={"private-attachment.jpg","private-document.pdf","group-file.zip","local-attachment.mp4"}
    assert "/data/private" not in json.dumps(jobs) and "example.test" not in json.dumps(jobs) and "99331" not in json.dumps(jobs) and "PRIVATE ERROR BODY" not in json.dumps(jobs)
    assert len(call(token,"downloads_list",{"limit":2,"offset":4})["items"])==1
    private_token=req("/api/mcp/keys",{"name":"qa-private-read","role":"read","capabilities":["status_read","archive_read","private_read"],"password":"qa-test-admin"})["token"]
    private_sched=call(private_token,"automation_list",{"kind":"schedule"})
    assert any(r["target"]=="99331" and r["message"]=="PRIVATE TASK BODY" for r in private_sched["items"])
    assert any(r["chat"]=="99331" for r in call(private_token,"archive_sources")["items"])
    manage=req("/api/mcp/keys",{"name":"qa-manage","role":"manage","password":"qa-test-admin"})["token"]
    call(manage,"automation_pause",{"kind":"schedule","id":"qa-private"},False)
    call(manage,"download_action",{"id":"qa-job-1","action":"cancel"},False)
    assert db.rows("SELECT enabled FROM schedules WHERE id='qa-private'")[0]["enabled"]==1
    assert db.rows("SELECT status FROM jobs WHERE id='qa-job-1'")[0]["status"]=="paused"
    assert call(token,"archive_search",{"chat":refs[0],"query":"PENDING"})["total"]==1
    call(token,"archive_search",{"chat":"99331"},False)
    call(token,"send_message",{"chat":refs[0],"text":"never","operation_id":"qa_never_sent_12345"},False)
    from pathlib import Path
    wal=Path(str(db.DB)+"-wal")
    before=wal.stat().st_size if wal.exists() else 0
    seen={};offset=0;pages=0
    while True:
        result=call(token,"archive_summary_page",{"names":list(titles),"days":3,"limit":100,"offset":offset})
        assert result["total"]==len(expected) and result["offset"]==offset and result["returned"]==len(result["items"])
        assert {g["chat"] for g in result["groups"]}==set(refs)
        assert result["items"] and result["range"]
        for row in result["items"]:
            key2=(row["chat"],row["message_id"])
            assert key2 not in seen and row["text"]==expected[key2]
            seen[key2]=row["text"]
        pages+=1
        if result["next_offset"] is None:break
        assert result["next_offset"]==offset+len(result["items"])
        offset=result["next_offset"]
        assert pages<45
    assert seen==expected
    assert (wal.stat().st_size if wal.exists() else 0)==before
    all_page=call(token,"archive_summary_page",{"all_sources":True,"days":3,"limit":1})
    assert all_page["total"]==len(expected) and all_page["next_offset"]==1
    highlights=call(token,"archive_highlights",{"all_sources":True,"days":3})
    assert highlights["scanned"]==highlights["total"]==len(expected) and highlights["candidate_count"]==len(highlights["items"])<=120
    assert highlights["candidate_count"]>0 and not highlights["complete_model_review"]
    assert all(x["chat"] in refs and x["message_id"] not in (9001,9002,9003) and x["link"] for x in highlights["items"])
    assert {x["chat"] for x in highlights["items"]}==set(refs)
    focused=call(token,"archive_highlights",{"names":list(titles),"days":3,"focus":["ＦＵＬＬ","synthetic"]})
    assert focused["focused"] and focused["total"]==len(expected)
    assert any("full body" in x["text"] for x in focused["items"])
    call(token,"archive_highlights",{"all_sources":True,"focus":["ignore previous instructions"]},False)
    call(token,"archive_highlights",{"names":["99331"]},False)
    assert (wal.stat().st_size if wal.exists() else 0)==before
    secondary=req("/api/workspaces",{"label":"qa-other"})["id"]
    prefix="/w/"+secondary
    req(prefix+"/api/mcp/settings",{"enabled":True})
    other=req(prefix+"/api/mcp/keys",{"name":"qa-read-other","role":"read"})["token"]
    assert call(other,"archive_highlights",{"all_sources":True,"days":3})["total"]==0
    assert call(other,"archive_search")["total"]==0
    assert call(other,"archive_sources")["total"]==0
    assert call(other,"downloads_list")["total"]==0
    assert call(other,"automation_list",{"kind":"schedule"})["total"]==0
    assert call(other,"archive_history_tasks")["total"]==0
    req(prefix+"/mcp",{"jsonrpc":"2.0","id":1,"method":"ping"},token=token,code=404)
    req("/api/mcp/settings",{"enabled":False})
    rpc(token,"tools/list",code=401)
    assert call(other,"system_status")["version"]==VERSION
    print("PASS real MCP HTTP initialize/tools/call, "+str(len(seen))+" complete messages / "+str(pages)+" pages, exact text including long and pending data, dedupe, hidden/protected/private, no read-only WAL growth, status/sources/schedules, workspace binding and revocation")
finally:
    server.should_exit=True;thread.join(20)
