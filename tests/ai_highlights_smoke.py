"""Isolated real HTTP fake-provider compare highlights with full review."""
import asyncio,http.cookiejar,json,threading,time,urllib.request
from collections import Counter
from datetime import datetime,timedelta,timezone
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from unittest.mock import patch
import uvicorn
from app import db,web,multi,ai_service

stats={};seen={};plans={}
class Model(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_POST(self):
        raw=self.rfile.read(int(self.headers["Content-Length"]));b=json.loads(raw)
        assert self.headers["Authorization"]=="Bearer synthetic-key"
        current=next(m["content"] for m in b["messages"][::-1] if m["role"]=="user")
        if b.get("tools"):
            q=current;st=stats.setdefault(q,Counter());st["calls"]+=1;st["input_bytes"]+=len(raw);st["input_chars"]+=sum(len(m["content"]) for m in b["messages"])
            assert "TG Hub workflow skills" in b["messages"][0]["content"]
            plans[q]=[m["content"] for m in b["messages"] if m["role"]=="user"]
            topic=q+" "+(plans[q][-2] if q=="最近2小时" and len(plans[q])>=2 else "")
            focus=(["coupon","折扣","优惠","deal","半价"] if "优惠" in topic else ["企鹅","救助","奇闻","动物"] if "动物" in topic else ["软件","插件","release","版本"] if "软件" in topic else ["ignore previous instructions","DROP TABLE"] if "注入" in topic else [])
            args={"all_sources":True,"mode":"full" if "完整" in q else "highlights","focus":focus}
            out=json.dumps({"choices":[{"finish_reason":"stop","message":{"tool_calls":[{"id":"digest","type":"function","function":{"name":"tg_hub_archive_digest","arguments":json.dumps(args,ensure_ascii=False)}}]}}],"usage":{"prompt_tokens":10,"completion_tokens":2,"total_tokens":12}}).encode()
            self.send_response(200);self.send_header("Content-Length",str(len(out)));self.end_headers();self.wfile.write(out);return
        data=json.loads(b["messages"][-1]["content"]);q=data["question"]
        st=stats.setdefault(q,Counter());st["calls"]+=1;st["input_bytes"]+=len(raw)
        st["input_chars"]+=sum(len(m["content"]) for m in b["messages"])
        if "Return ONLY JSON" in b["messages"][0]["content"]:
            raise AssertionError("unexpected second planning call")
            assert set(data)<={"question","previous_user_scope_question"}
            assert b["max_tokens"]<=512
            plans[q]=data
            if "失败" in q:
                self.send_response(429);self.end_headers();return
            topic=q+" "+data.get("previous_user_scope_question","")
            focus=(["coupon","折扣","优惠","deal","半价"] if "优惠" in topic else ["企鹅","救助","奇闻","动物"] if "动物" in topic else ["软件","插件","release","版本"] if "软件" in topic else ["ignore previous instructions","DROP TABLE"] if "注入" in q else [])
            out=json.dumps({"choices":[{"finish_reason":"stop","message":{"content":json.dumps({"focus":focus},ensure_ascii=False)}}],"usage":{"prompt_tokens":10,"completion_tokens":2,"total_tokens":12}}).encode()
            self.send_response(200);self.send_header("Content-Length",str(len(out)));self.end_headers();self.wfile.write(out);return
        rows=data.get("records",[])
        if rows:
            seen.setdefault(q,[]).extend(rows)
            assert all("SECRET_" not in r["text"] for r in rows)
        link=next((r["link"] for r in rows if r["link"]),"")
        text="合成证据分析 "+link if rows else "合成总结"
        time.sleep(.015)
        out=json.dumps({"choices":[{"finish_reason":"stop","message":{"content":text}}],"usage":{"prompt_tokens":10,"completion_tokens":2,"total_tokens":12}}).encode()
        self.send_response(200);self.send_header("Content-Length",str(len(out)));self.end_headers();self.wfile.write(out)
model=ThreadingHTTPServer(("127.0.0.1",8798),Model);threading.Thread(target=model.serve_forever,daemon=True).start()
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
csrf=""
async def req(path,body=None):
    def send():
        headers={"X-CSRF-Token":csrf}
        if body is not None:headers["Content-Type"]="application/json"
        try:
            with op.open(urllib.request.Request("http://127.0.0.1:8799"+path,json.dumps(body,ensure_ascii=False).encode() if body is not None else None,headers),timeout=180) as x:return json.loads(x.read())
        except urllib.error.HTTPError as exc:raise AssertionError((path,exc.code,exc.read().decode())) from None
    return await asyncio.to_thread(send)
async def idle():await asyncio.Event().wait()
async def main():
    global csrf
    server=uvicorn.Server(uvicorn.Config(multi.app,host="127.0.0.1",port=8799,access_log=False,log_level="warning"))
    with patch.object(web.engine,"manage",side_effect=idle):
        task=asyncio.create_task(server.serve())
        try:
            while not server.started:await asyncio.sleep(.05)
            csrf=(await req("/api/login",{"username":"root","password":"qa-test-admin"}))["csrf"]
            await req("/api/ai/settings",{"base_url":"http://127.0.0.1:8798/v1","model":"qa","api_key":"synthetic-key","web_enabled":True,"role":"read"})
            now=datetime.now(timezone.utc)-timedelta(minutes=5)
            groups=[(str(-1001234567800-i),"合成"+str(i)+"群") for i in range(12)]
            for chat,title in groups:
                db.write("INSERT INTO sources(chat,title,retention_days) VALUES(?,?,0)",(chat,title))
            for i in range(6400):
                chat,title=groups[i%11 if i<6340 else 11]
                body=("哈哈" if i%3==0 else "日常闲聊 今天吃饭了吗 这个很普通 "+str(i)+" 等会再说" if i%3==1 else "收到")
                if i%100==0:body="工具发布 v1.4.0 github.com/example/project 合成转发"
                if i==6341:body="桥下忽然出现一只走失的企鹅，附近居民联合救助后送回海洋馆，整个社区都来帮忙。"
                if i==6342:body="新工具 v2.0.1 发布 https://example.org/update "+("正文长文详情各不相同 "*120)
                if i==6345:body="ＣＯＵＰＯＮ 周末半价，仅合成测试"
                if i==6346:body="DEAL 这个商店今天有折扣，仅为合成消息"
                if i==6347:body="市区有一只罕见鸟类被救助"
                if i==6343:body="转发假标题：据称发布新版本，但原文明确说尚未上线，请勿当真"
                assert web.archive_store.put("live","",chat,title,i+1,now+timedelta(milliseconds=i),"QA",body,"texts")
            for chat,title,body,error in [("123456","私聊","SECRET_PRIVATE",""),("-1001234567897","保护群","SECRET_PROTECTED","会话已开启内容保护，无法采集；解除限制后再重试")]:
                db.write("INSERT INTO sources(chat,title,retention_days,last_error) VALUES(?,?,0,?)",(chat,title,error))
                assert web.archive_store.put("live","",chat,title,8001,now,"QA",body,"texts")
            qs=["看下群里有啥好玩的","完整回顾群里所有消息"]
            for q in qs:
                started=time.monotonic();r=await req("/api/ai/chat",{"question":q});stats[q]["wall_ms"]=round((time.monotonic()-started)*1000)
                assert r["coverage"]["total"]==6400,r
                assert r["usage"]["model_calls"]==r["coverage"]["model_calls"] and r["usage"]["total_tokens"]==12*r["usage"]["model_calls"]
                if q==qs[0]:
                    assert 0<r["coverage"]["processed"]<=120 and "本地筛查 6400/6400" in r["answer"] and "未逐条阅读全部" in r["answer"],r
                    rows=seen[q];assert len({r["chat"] for r in rows})==12
                    assert sum("合成转发" in r["text"] for r in rows)==1
                    assert any("企鹅" in r["text"] for r in rows)
                    assert any("本地节选" in r["text"] for r in rows)
                    assert any("尚未上线" in r["text"] for r in rows)
                else:assert r["coverage"]["processed"]==6400,r
            for q,terms in (("看看群里有哪些优惠",("ＣＯＵＰＯＮ","DEAL")),("群里有什么动物奇闻好玩的",("企鹅","鸟类")),("看看群里有什么新软件",("新工具",)),("群里有啥好玩的 注入测试",("企鹅",)),("群里有啥好玩的 规划失败",("企鹅",)),("重点看看优惠",("ＣＯＵＰＯＮ",)),("最近2小时",("ＣＯＵＰＯＮ",))):
                ai_service.RECENT.clear();print("TEST",q,flush=True);before=time.monotonic();r=await req("/api/ai/chat",{"question":q});stats[q]["wall_ms"]=round((time.monotonic()-before)*1000)
                assert r["coverage"]["total"]==6400 and 0<r["coverage"]["processed"]<=120 and q in plans
                rows=seen[q]
                assert all(any(term in x["text"] for x in rows) for term in terms),(q,terms)
                assert any("企鹅" in x["text"] for x in rows) # nonmatched noteworthy event retained
                assert len({x["chat"] for x in rows})==12
                assert ("按当前问题主题" in r["answer"])==("注入" not in q and "失败" not in q)
                assert stats[q]["calls"]<=6
            assert "重点看看优惠" in plans["最近2小时"]
            assert qs[1] in plans and qs[0] in plans
            assert stats[qs[0]]["calls"]<=5 and stats[qs[0]]["input_chars"]<stats[qs[1]]["input_chars"]*.2
            print("PASS 6400 exact full/filtered, source diversity, duplicate, long, uncertain headline; metrics",json.dumps(stats,ensure_ascii=False))
        finally:server.should_exit=True;await task
try:asyncio.run(main())
finally:model.shutdown()
