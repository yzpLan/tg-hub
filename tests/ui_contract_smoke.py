"""Selected-snapshot clearing and API contracts; isolated synthetic data."""
import asyncio
from app import db,web
db.init()
async def main():
    def complete(mid):
        item=db.enqueue("user","-100123",mid,"files","qa.apk",5)
        db.set_job(item["id"],status="complete")
        return item["id"]
    a,b=complete(1),complete(2)
    snapshot=await web.preview_clear_jobs()
    assert set(snapshot["ids"])=={a,b} and snapshot["count"]==2
    later=complete(3)
    result=await web.clear_download_jobs(web.ClearJobs(scope="selected",ids=snapshot["ids"],delete_files=False))
    assert result["cleared"]==2 and [x["id"] for x in db.rows("SELECT id FROM jobs")]==[later]
    db.log("qa","synthetic module","warning")
    data=await web.logs_page(module="qa",status="warning")
    assert data["total"]==1 and "qa" in data["modules"]
    settings=await web.get_settings()
    assert settings["archive_default_retention"]==30 and not ({"log_retention_days","automation_log_retention_days","max_file_mib"}&settings.keys())
    assert not ({"archive_low_write","archive_projection_seconds"}&settings.keys())
    from pathlib import Path
    static=Path(__file__).resolve().parents[1]/"static"
    archive_js=(static/"archive.js").read_text()
    assert "网页记录即时可查，数据库约每 " in archive_js and "archive-projection-minutes" in archive_js
    assert "待处理消息" in archive_js and "archive/check-files" not in archive_js and "reconcile-file" not in archive_js
    assert "archive-flush-now" in archive_js and "立即归档" in archive_js and "/archive/flush-now" in archive_js
    assert "突然断电或系统崩溃可能丢失近期未落盘" in archive_js
    assert 'class="info-strip"><strong>实时归档：' in archive_js
    system_js=(static/"app.js").read_text()
    assert "archive_low_write" not in system_js and "archive_projection_seconds" not in system_js
    cards=[system_js.index('card("'+title+'"') for title in ("聊天归档设置","AI 设置","MCP 设置","配置备份与迁移","数据清理","关于")]
    assert cards==sorted(cards)
    assert "查询 + 任务管理 + 消息发送" in system_js and "允许操作：" in system_js
    assert "清除已保存的 API 密钥" not in system_js and "查询模型" in system_js
    assert "本次明确请求发送" not in system_js and "权限设置</button>" not in system_js
    assert "s.display_name" in system_js and "function aiMarkdown" in system_js and "request_id:requestId" in system_js
    assert 'class="ai-entry-options"' in system_js and 'compositionstart' in system_js and 'compositionend' in system_js and 'e.repeat' in system_js and 'f.requestSubmit(submit)' in system_js
    assert 'api("/ai/progress")' in system_js and 'stopProgress()' in system_js
    assert 'listBatchToggle("job-batch-toggle")' in system_js and 'listBatchToggle(prefix+"-batch-toggle")' in system_js
    assert 'listBatchToggle("source-batch-toggle")' in archive_js and 'id="archive-flush-now" class="primary"' in archive_js
    assert 'source-actions list-action-grid' in archive_js and '无可用链接' in archive_js
    import os
    original=os.environ.get("TZ")
    os.environ["TZ"]="UTC"
    assert db.settings()["timezone"]=="UTC"
    db.save_settings({"timezone":"Europe/London"})
    os.environ.pop("TZ",None)
    assert db.settings()["timezone"]=="Asia/Shanghai"
    os.environ["TZ"]="Invalid/Zone"
    assert db.settings()["timezone"]=="Asia/Shanghai"
    if original is None:os.environ.pop("TZ",None)
    else:os.environ["TZ"]=original

    combined=await web.logs_page(kind="all")
    assert combined["total"]>=1 and "retention_days" not in combined
    with db.conn() as c:
        c.executemany("INSERT INTO events(date,level,kind,detail) VALUES(?,?,?,?)",[(db.utcnow(),"info","qa","retained") for _ in range(5010)])
    db.log("qa","test token=very-private-secret; url https://example.org/path?token=hidden")
    assert db.rows("SELECT COUNT(*) n FROM events")[0]["n"]>5000
    last=db.rows("SELECT detail FROM events ORDER BY id DESC LIMIT 1")[0]["detail"]
    assert "very-private-secret" not in last and "token=hidden" not in last
    print("PASS frozen clear scope, unified logging API, 30-day setting, no short row cap and credential redaction")
asyncio.run(main())
