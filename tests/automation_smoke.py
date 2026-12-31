"""Synthetic automation config tests. No Telegram session or send operation."""
import asyncio
from app import db,web,automation_store as a
from app.engine import UserError

db.init()
async def fake_resolve(ref):
    return {"chat":str(ref),"title":"QA "+str(ref)}
web.engine.resolve=fake_resolve
web.engine.user_status="已连接"
db.save_settings({"forward_enabled":True,"schedule_enabled":True})
async def main():
    good=a.validate_cron("*/5 * * * *")
    assert good=="*/5 * * * *"
    for expr in ("0,30,31 9 * * *","0,59 0,23 * * *","* * * * *","R * * * *","0 9 * * * *"):
        try:a.validate_cron(expr)
        except ValueError:pass
        else:raise AssertionError(expr)
    assert len((await web.schedule_preview(web.CronPreview(cron="0 9 * * *")))["times"])==3
    r=(await web.rule_save(web.Rule(name="QA Rule",source="-100123",target="-100234",include="test",enabled=True)))["id"]
    s=(await web.schedule_save(web.Schedule(name="QA Task",target="-100123",message="/qa",cron="0 9 * * *",enabled=True)))["id"]
    row=a.page("forward",1,20,q="QA RULE",connected=True)["items"][0]
    assert row["source_title"]=="QA -100123" and row["target_title"]=="QA -100234" and row["effective_status"]=="enabled"
    assert a.page("schedule",1,20,q="QA Task",connected=True)["items"][0]["next"]
    assert (await web.rule_test(web.RuleTest(include="test",exclude="block",text="test ok")))["matches"]
    fwd="fwd:"+r+":-100123:1";sched="sched:"+s+":qa"
    assert db.reserve(fwd,"forward");db.finish(fwd,"sent")
    assert db.reserve(sched,"schedule")
    try:await web.schedule_delete(s)
    except UserError:pass
    else:raise AssertionError("in-flight deletion")
    db.finish(sched,"sent")
    assert a.page("forward",1,20,q="QA RULE",connected=True)["items"][0]["last"]["status"]=="sent"
    await web.rule_delete(r);await web.schedule_delete(s)
    assert len(db.rows("SELECT * FROM dispatch"))==2
    assert not db.rows("SELECT * FROM rules WHERE id=?",(r,)) and not db.rows("SELECT * FROM schedules WHERE id=?",(s,))
    with db.conn() as c:
        for i in range(530):
            c.execute("INSERT INTO rules(id,name,source,target,enabled,include,exclude,prefix) VALUES(?,?,?,?,?,'','','')",(f"qa{i:04}",f"rule {i:04}","-100123","-100234",i%2))
    page=a.page("forward",999,100,connected=True)
    assert page["total"]==530 and page["page"]==6 and len(page["items"])==30
    assert a.page("forward",1,100,"paused",connected=True)["total"]==265
    db.save_settings({"forward_enabled":False})
    assert a.page("forward",1,10,"enabled",connected=True)["items"][0]["effective_status"]=="master_off"
    print("PASS workspace-scoped paginated automations, safe preview and validation, titles, last status, guarded deletion and no sends")
asyncio.run(main())
