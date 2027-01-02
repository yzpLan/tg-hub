"""Offline Web HTTP + Bot model switching, credentials, migration and signatures."""
import asyncio,json
from unittest.mock import patch
from types import SimpleNamespace as NS
import uvicorn
import ai_bot_history_smoke as fixture
from app import ai_service,ai_store,multi,web,workspaces,db
DS="https://api.deepseek.com";GE="https://generativelanguage.googleapis.com/v1beta/openai"
CALLS=[]
def transport(cfg,messages,tools,budget):
    CALLS.append((cfg["base_url"],cfg["api_key"],messages))
    q=next(x["content"] for x in messages[::-1] if x["role"]=="user")
    if cfg["base_url"]==DS:
        assert cfg["api_key"]=="qa-deepseek-key"
        return {"choices":[{"finish_reason":"stop","message":{"content":"old-provider-marker"}}]}
    assert cfg["base_url"]==GE and cfg["api_key"]=="qa-gemini-key"
    assert "old-provider-marker" not in json.dumps(messages)
    assert q=="查看当前工作空间运行状态"
    if messages[-1]["role"]=="user":
        names={x["function"]["name"] for x in tools};assert "system_status" in names
        call={"id":"function-call-qa1","type":"function","function":{"name":"system_status","arguments":"{}"},"extra_content":{"google":{"thought_signature":"qa-opaque-signature"},"unknown":"discard"}}
        return {"choices":[{"finish_reason":"tool_calls","message":{"content":None,"tool_calls":[call]}}]}
    assert messages[-1]["role"]=="tool" and "scheduled_tasks" in json.loads(messages[-1]["content"])
    extra=messages[-2]["tool_calls"][0]["extra_content"];assert extra=={"google":{"thought_signature":"qa-opaque-signature"}}
    return {"choices":[{"finish_reason":"stop","message":{"content":"已查询运行状态"}}]}
class Callback(fixture.Event):
    def __init__(self,b,mid,data,sender=111):
        super().__init__(b,"",sender=sender);self.message_id=mid;self.data=data
    async def answer(self,*a,**kw):pass
    async def edit(self,text,**kw):return await self.client.edit_message(self.sender_id,self.message_id,text,**kw)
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
            base={"base_url":DS,"model":"deepseek-qa","api_key":"qa-deepseek-key","role":"read","web_enabled":True,"bot_enabled":True}
            a=await fixture.api("/api/ai/settings",base);ds=a["active_profile"];assert ds and len(a["profiles"])==1
            e,b=fixture.setup(web,111,[111,222],70001)
            prompt=await fixture.api("/api/ai/chat",{"question":"你好","profile_id":ds,"request_id":"profile_qa_deepseek_1"});assert "old-provider-marker" in prompt["answer"]
            a=await fixture.api("/api/ai/settings",{**base,"profile_id":"new","base_url":GE,"model":"gemini-qa","api_key":"qa-gemini-key"})
            ge=next(x["id"] for x in a["profiles"] if x["model"]=="gemini-qa")
            assert a["active_profile"]==ds and a["model"]=="deepseek-qa" and len(a["profiles"])==2
            assert "qa-deepseek-key" not in json.dumps(a) and "qa-gemini-key" not in json.dumps(a)
            # Blank keys keep only the selected endpoint's own key.
            assert ai_store.draft_provider("main",{"profile_id":ge,"base_url":GE,"model":"gemini-qa"})["api_key"]=="qa-gemini-key"
            assert not ai_store.draft_provider("main",{"profile_id":"new","base_url":DS,"model":"other"})["api_key"]
            assert not ai_store.draft_provider("main",{"profile_id":ge,"base_url":DS,"model":"other"})["api_key"]
            before=len(CALLS);await fixture.api("/api/ai/chat",{"question":"不会发送","profile_id":ge,"request_id":"profile_qa_mismatch_1"},400);assert len(CALLS)==before
            a=await fixture.api("/api/ai/profile/activate",{"profile_id":ge});assert a["active_profile"]==ge and a["role"]=="read"
            state=await fixture.api("/api/ai/chat");assert state["active_profile"]==ge and "/status" in ["/"+x["name"] for x in state["commands"]]
            result=await fixture.api("/api/ai/chat",{"question":"/status","profile_id":ge,"request_id":"profile_qa_gemini_2"})
            assert "运行概况" in result["answer"] and result["usage"]["model_calls"]==2,result
            assert CALLS[-1][2][-2]["tool_calls"][0]["extra_content"]["google"]["thought_signature"]=="qa-opaque-signature"
            history=await fixture.api("/api/ai/chat");assert any(x["content"]=="/status" for x in history["messages"])
            assert "qa-opaque-signature" not in json.dumps(history)
            # The verified owner can switch via actual Bot; another authorized sender cannot.
            await e.on_bot(fixture.Event(b,"/model",sender=222))
            assert ai_store.settings("main")["active_profile"]==ge and "仅当前工作空间" in fixture.replies[-1][2]
            await e.on_bot(fixture.Event(b,"/model",sender=111))
            last=fixture.sent[-1];buttons=last[-1];assert buttons
            chosen=next(btn for line in buttons for btn in line if "deepseek-qa" in btn.text)
            await e.on_callback(Callback(b,last[1],(getattr(chosen,"data",None) or chosen.type.data),sender=222));assert ai_store.settings("main")["active_profile"]==ge
            await e.on_callback(Callback(b,last[1],(getattr(chosen,"data",None) or chosen.type.data),sender=111));assert ai_store.settings("main")["active_profile"]==ds
            state=await fixture.api("/api/ai/history-state");assert state["active_profile"]==ds
            assert ai_store.provider("main")["api_key"]=="qa-deepseek-key"
            # Inactive deletion only, never delete active configuration or foreign profile.
            await fixture.api("/api/ai/profile/delete",{"profile_id":ds},400)
            await fixture.api("/api/ai/profile/delete",{"profile_id":"0"*16},400)
            a=await fixture.api("/api/ai/profile/delete",{"profile_id":ge});assert len(a["profiles"])==1
            # Simulate previous single-model schema on reload without deleting current data.
            with db.conn() as c:
                c.execute("UPDATE ai_services SET active_profile='' WHERE workspace='main'")
                c.execute("DELETE FROM ai_profiles WHERE workspace='main'")
                ai_store.init(c)
            a=ai_store.settings("main");assert a["active_profile"] and a["model"]=="deepseek-qa" and ai_store.provider("main")["api_key"]=="qa-deepseek-key"
            ds=a["active_profile"]
            old=await fixture.api("/api/ai/settings",{**base,"profile_id":ds,"base_url":GE,"model":"new-gemini","api_key":"new-key"})
            assert old["active_profile"]==ds and len(old["profiles"])==2 and old["model"]=="deepseek-qa"
            # New UI adds an independent profile without modifying entry flags or current provider.
            added=await fixture.api("/api/ai/profile/save",{"profile_id":"new","base_url":"https://example.org/v1","model":"qa-other","api_key":"other-key"})
            assert added["active_profile"]==ds and added["role"]=="read" and added["bot_enabled"] and len(added["profiles"])==3
            oid=next(x["id"] for x in added["profiles"] if x["model"]=="qa-other")
            updated=await fixture.api("/api/ai/profile/save",{"profile_id":oid,"base_url":"https://example.org/v1","model":"qa-edited","api_key":None})
            assert updated["active_profile"]==ds and len(updated["profiles"])==3
            assert ai_store.draft_provider("main",{"profile_id":oid,"base_url":"https://example.org/v1","model":"qa-edited"})["api_key"]=="other-key"
            await fixture.api("/api/ai/policy",{"role":"send","web_enabled":True,"bot_enabled":True},403)
            policy=await fixture.api("/api/ai/policy",{"role":"send","web_enabled":True,"bot_enabled":True,"password":"qa-test-admin"})
            assert policy["role"]=="send" and policy["active_profile"]==ds and len(policy["profiles"])==3
            policy=await fixture.api("/api/ai/policy",{"role":"send","web_enabled":True,"bot_enabled":True})
            assert policy["role"]=="send" and ai_store.provider("main")["api_key"]=="qa-deepseek-key"
            print("PASS separate add/edit/policy endpoints, legacy changed identity cannot overwrite active, explicit setting switch, preserved keys/permissions")
            print("PASS saved model profiles, exact key binding, switch via actual Web and owner Bot, stale UI guarded, history isolation, slash commands, Gemini signature, old config migration")
        finally:
            server.should_exit=True;await runner
if __name__=="__main__":asyncio.run(main())
