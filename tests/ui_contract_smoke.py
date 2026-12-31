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
    assert settings["automation_log_retention_days"]==30
    print("PASS frozen clear scope, scoped log module and retention API contract")
asyncio.run(main())
