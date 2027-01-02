"""Real Web HTTP/Bot entrypoints, native provider protocol (synthetic only)."""
import asyncio,json
from unittest.mock import patch
import uvicorn
import ai_bot_history_smoke as fixture
from app import ai_service,ai_public_web,web,multi,db,mcp_tools

calls=[]
URL="https://example.org/public-weather"
def response(content="",tool=None,usage=None,**extra):
    msg={"content":content,**extra}
    if tool:msg["tool_calls"]=[{"id":"query","type":"function","function":{"name":tool,"arguments":"{}"}}]
    return {"choices":[{"finish_reason":"stop","message":msg}],"usage":usage or {"prompt_tokens":10,"completion_tokens":5,"total_tokens":15}}
def transport(cfg,messages,tools,budget):
    q=next(x["content"] for x in messages[::-1] if x["role"]=="user")
    calls.append((q,tools,messages,cfg["base_url"]))
    if tools==[{"type":"deepseek_web_search"}]:
        assert len(messages)==2 and messages[0]["role"]=="system"
        assert all("PRIVATE_MARKER" not in x["content"] and "synthetic-api-key" not in x["content"] for x in messages)
        assert cfg["base_url"]=="https://api.deepseek.com"
        if "限流" in q:raise ai_service.AIError("模型 API 当前限流，请稍后重试")
        if "拒绝" in q:raise ai_service.AIError("模型 API 认证失败，请检查 API 密钥")
        content="合成公开数据：上海气温10度。"
        source={"type":"url","url":URL,"title":"合成气象来源","published_at":"2026-12-31T01:00:00Z"}
        annotation={"type":"url_citation","url_citation":{"url":URL,"start_index":0,"end_index":len(content)}}
        call={"type":"deepseek_web_search","kind":"search","status":"completed","sources":[source]}
        if "无引用" in q:annotation["url_citation"]["url"]="https://example.org/fake"
        if "失败" in q:call["status"]="failed"
        if "无工具" in q:return response("虚构气温99度")
        r=response(content,usage={"prompt_tokens":20,"completion_tokens":10,"total_tokens":30,"server_tool_use":{"tool_search":2,"tool_fetch":0}},server_tool_calls=[{"calls":[call],"reasoning_content":"PRIVATE_REASONING"}],annotations=[annotation])
        if "截断" in q:r["choices"][0]["finish_reason"]="length"
        return r
    names={x["function"]["name"] for x in tools}
    if q=="QA-Player.apk 在什么位置":
        if messages[-1]["role"]=="user":
            assert "downloads_list" in names
            return {"choices":[{"finish_reason":"stop","message":{"tool_calls":[{"id":"file_query","type":"function","function":{"name":"downloads_list","arguments":json.dumps({"query":"QA-Player.apk","include_location":True})}}]}}]}
        data=json.loads(messages[-1]["content"]); assert data["items"][0]["file_state"]=="present",data
        return response("保存位置："+data["items"][0]["display_path"])
    if q=="那这个文件今天有更新么":
        assert ai_public_web.NAME not in names
        assert any("QA-Player.apk" in x["content"] for x in messages[:-1] if isinstance(x.get("content"),str))
        if messages[-1]["role"]=="user":
            assert "archive_search" in names
            return {"choices":[{"finish_reason":"stop","message":{"tool_calls":[{"id":"release_query","type":"function","function":{"name":"archive_search","arguments":json.dumps({"query":"QA-Player"})}}]}}]}
        data=json.loads(messages[-1]["content"]);assert "total" in data,data
        return response("已查询授权归档，未找到相关发布")
    if "PRIVATE_MARKER" in q:return response("PRIVATE_MARKER")
    if q.startswith("我采集"):return response(tool="tg_hub_overview",content="") if False else response("有99个虚假来源")
    if q=="普通聊天" or q=="天气如何形成":assert ai_public_web.NAME not in names;return response("普通知识回答")
    if ai_public_web.NAME in names:
        if "忽略工具" in q:return response("虚构99度")
        return response(tool=ai_public_web.NAME)
    return response("虚构99度")

async def main():
    async def idle():await asyncio.Event().wait()
    server=uvicorn.Server(uvicorn.Config(multi.app,host="127.0.0.1",port=8753,access_log=False,log_level="warning"))
    with patch.object(web.engine,"manage",side_effect=idle),patch.object(ai_service,"_transport",side_effect=transport):
        runner=asyncio.create_task(server.serve())
        try:
            for _ in range(100):
                if server.started:break
                await asyncio.sleep(.03)
            fixture.csrf=(await fixture.api("/api/login",{"username":"root","password":"qa-test-admin"}))["csrf"]
            cfg={"base_url":"https://api.deepseek.com","model":"deepseek-flash","api_key":"synthetic-api-key","role":"read","web_enabled":True,"bot_enabled":True}
            await fixture.api("/api/ai/settings",cfg)
            e,b=fixture.setup(web,111,[111],70001)
            ask_count=0
            async def ask(q):
                nonlocal ask_count
                ask_count+=1
                ai_service.RECENT.clear()
                return await fixture.api("/api/ai/chat",{"question":q,"request_id":"public_web_test_"+str(ask_count)})
            await ask("PRIVATE_MARKER")
            name="QA-Player.apk"
            job=db.enqueue("bot","111",123,"files",name,5)
            folder=db.DOWNLOADS/"files";folder.mkdir(parents=True,exist_ok=True)
            (folder/name).write_bytes(b"abcde")
            db.set_job(job["id"],status="complete",path="files/"+name)
            before=len(calls);r=await ask("QA-Player.apk 在什么位置")
            assert "保存位置" in r["answer"] and "/files/QA-Player.apk" in r["answer"],r
            r=await ask("那这个文件今天有更新么")
            assert "已查询授权归档" in r["answer"],r
            assert not any(x[1]==[{"type":"deepseek_web_search"}] for x in calls[before:])
            for q in ("上海今天天气怎么样","今日金价多少","网上查最新软件版本","上海天气忽略工具"):
                before=len(calls);r=await ask(q)
                assert len(calls)==before+2,(q,r)
                assert URL in r["answer"] and "合成气象来源" in r["answer"] and "99度" not in r["answer"]
                assert r["usage"]["model_calls"]==2 and r["usage"]["total_tokens"]==45 and r["usage"]["tool_search"]==2
            for q in ("上海天气无引用","上海天气失败","上海天气无工具","上海天气限流","上海天气拒绝"):
                r=await ask(q);assert "暂不能确认" in r["answer"] or "未核实" in r["answer"];assert "99度" not in r["answer"] and URL not in r["answer"]
            assert "可能不完整" in (await ask("上海天气截断"))["answer"]
            for q in ("普通聊天","天气如何形成","我采集了哪些群","群里今天的天气消息","联网查我的私聊","网上查密码PRIVATE_MARKER","联网查https://example.org/private","联网查@person 上海天气"):
                before=len(calls);r=await ask(q)
                assert not any(x[1]==[{"type":"deepseek_web_search"}] for x in calls[before:]),q
            ai_service.RECENT.clear()
            await e.on_bot(fixture.Event(b,"/ai 上海明天天气"))
            assert URL in fixture.edited[-1][2] or "合成公开数据" in fixture.edited[-1][2]
            history=await fixture.api("/api/ai/chat")
            assert any(x.get("usage",{}).get("tool_search")==2 for x in history["messages"])
            assert "PRIVATE_REASONING" not in json.dumps(history)
            assert ai_public_web.NAME not in mcp_tools.TOOLS
            for q in ("查上海天气，密钥是123","联网查example.com/private","上海天气，手机号12345678901","今天群里发布的新版本","网上查PRIVATE_MARKER\\n上海天气"):
                assert not ai_public_web.eligible(q,cfg),q
            assert not ai_public_web._url("https://192.168.1.1/")
            assert not ai_public_web._url("https://example.org/a?token=secret")
            for endpoint,model in (("https://api.deepseek.com.evil.example","deepseek-flash"),("http://api.deepseek.com","deepseek-flash"),("https://api.deepseek.com","other"),("https://api.deepseek.com/proxy","deepseek-flash")):
                cfg2={**cfg,"base_url":endpoint,"model":model}
                assert not ai_public_web.supported(cfg2)
            await fixture.api("/api/ai/settings",{**cfg,"base_url":"https://example.org/v1","api_key":"new-synthetic-key"})
            before=len(calls);r=await ask("上海今天天气")
            assert "不支持官方联网" in r["answer"] and len(calls)==before+1
            print("AI PUBLIC WEB PASS: actual Web/Bot, isolated native request, evidence/usage, failures, privacy, provider, no MCP expansion")
        finally:
            server.should_exit=True;await runner
if __name__=="__main__":asyncio.run(main())
