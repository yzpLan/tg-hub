"""Detailed download logs use synthetic attachments/peers, never network."""
import asyncio
from types import SimpleNamespace
from app import db, download_queue as q, link_tasks
from app.engine import Engine,UserError,download_link_label
assert not db.DB.exists()
db.init()
secret="private-signed-token-DO-NOT-LOG"
url="https://example.org/private/"+secret+"?signature="+secret
assert download_link_label(url)=="网络文件 · 域名 example.org"
assert "消息 #42" in download_link_label("https://t.me/ExampleGroup/42?comment=99")
assert "评论 #99" in download_link_label("https://t.me/ExampleGroup/42?comment=99")
assert secret not in download_link_label("https://t.me/+"+secret)
class Protected:
    async def get_entity(self,peer):return SimpleNamespace(noforwards=True)
    async def get_messages(self,*a,**kw):raise AssertionError("protected content must not be read")
async def run():
    e=Engine()
    e.user=Protected();e.user_status="已连接"
    try:await e.inspect_download("https://t.me/ExampleGroup/42")
    except UserError as exc:assert "内容保护" in str(exc)
    else:raise AssertionError("protected link parsed")
    async def preview(value):
        assert value==url
        return {"title":"QA","mid":0,"items":[{"kind":"files","name":"qa-manual.pdf","size":2048}],
                "external":{"url":value,"kind":"files","name":"qa-manual.pdf","size":2048,"engine":"http"}}
    link_tasks.preview=preview
    v=await e.inspect_download(url)
    j=(await e.queue_preview(v,{"files"}))[0]
    assert "example.org" in q.job_log_label(j) and j["id"] in q.job_log_label(j)
    async def fake_http(engine,job):
        db.set_job(job["id"],status="complete",bytes=2048,total=2048,path="files/qa-manual.pdf",sha256="a"*64)
    link_tasks.run_http=fake_http
    task=asyncio.create_task(e.download_loop())
    for _ in range(100):
        if db.rows("SELECT status FROM jobs WHERE id=?",(j["id"],))[0]["status"]=="complete":break
        await asyncio.sleep(.05)
    await asyncio.sleep(.05);task.cancel()
    await asyncio.gather(task,return_exceptions=True)
    r=q.clear_jobs("selected",[j["id"]],delete_files=False)
    assert r["cleared"]==1
    logs=[x["detail"] for x in db.rows("SELECT detail FROM events WHERE kind='download' ORDER BY id")]
    assert any("解析失败" in x and "ExampleGroup" in x and "消息 #42" in x and "内容保护" in x for x in logs)
    assert any("解析成功" in x and "example.org" in x and "qa-manual.pdf" in x and "2.0 KB" in x for x in logs)
    assert any("网页提交" in x and j["id"] in x and "队列状态 待下载" in x for x in logs)
    assert any("第 1 次下载" in x and j["id"] in x for x in logs)
    assert any("下载完成" in x and "qa-manual.pdf" in x and "files/qa-manual.pdf" in x and "校验通过" in x for x in logs)
    assert any("清除任务记录" in x and "qa-manual.pdf" in x and j["id"] in x and "保留已下载文件" in x for x in logs)
    assert all(secret not in x and url not in x for x in logs)
asyncio.run(run())
print("PASS detailed protected-link diagnostics, safe HTTP domain, filename/size/source/id, submitted/completed/cleared lifecycle, no signed URL or credentials")
