"""Terminal download record cleanup and display paths (synthetic data)."""
import os
from pathlib import Path
from app import db, download_queue as q
from app import workspaces as registry

assert not db.DB.exists()
os.environ["TG_HUB_DOWNLOAD_DISPLAY_ROOT"]="/qa/nas/Telegram"
db.init()
assert q.info()["directory"]=="/qa/nas/Telegram"
folder=db.DOWNLOADS/"files"
saved=folder/"keep.apk";saved.write_bytes(b"saved")
def job(mid,status,kind="files"):
    j=db.enqueue("user","-100123",mid,kind,"demo.apk",5)
    db.set_job(j["id"],status=status)
    return j["id"]
complete=job(1,"complete")
db.set_job(complete,path="files/keep.apk",bytes=5,total=5)
failed=job(2,"failed")
cancelled=job(3,"cancelled")
paused=job(4,"paused")
running=job(5,"running")
busy=job(6,"cancelled")
for jid in (failed,cancelled,paused,running,busy):(folder/(".tg-"+jid+".part")).write_bytes(b"part")
info={"url":"https://example.org/file.apk?secret=do-not-expose","engine":"http","kind":"files","name":"test.apk","size":5}
link=db.enqueue_link(info)["id"];db.set_job(link,status="failed")
rows={r["id"]:r for r in q.list_jobs(busy=busy)}
assert rows[complete]["display_path"]=="/qa/nas/Telegram/files/keep.apk"
assert rows[link]["source_label"]=="网络文件 · example.org" and "secret" not in str(rows[link])
assert rows[complete]["clearable"] and not rows[running]["clearable"] and not rows[busy]["clearable"]
assert q.info()["total"]==7
r=q.clear_jobs("selected",[failed,running,busy,link],busy)
assert r["cleared"]==2 and r["skipped"]==2 and r["partial_bytes"]==4
assert not db.link_job(link) and (folder/(".tg-"+running+".part")).is_file() and (folder/(".tg-"+busy+".part")).is_file()
assert saved.read_bytes()==b"saved"
r=q.clear_jobs("completed",[],busy)
assert r["cleared"]==1 and saved.is_file()
r=q.clear_jobs("terminal",[],busy)
assert r["cleared"]==1 and r["skipped"]==1
assert {r["id"] for r in db.rows("SELECT id FROM jobs")}=={paused,running,busy}
assert (folder/(".tg-"+paused+".part")).is_file()
# A suspicious partial file is never followed or deleted.
bad=job(7,"failed")
p=folder/(".tg-"+bad+".part");p.symlink_to(saved)
r=q.clear_jobs("selected",[bad])
assert r["cleared"]==0 and r["skipped"]==1 and p.is_symlink() and saved.is_file()
# Re-enqueuing a cleared record is allowed without touching its saved file.
new=db.enqueue("user","-100123",1,"files","keep.apk",5)
assert new["id"]!=complete and saved.read_bytes()==b"saved"
for mid in range(1000,1530):job(mid,"complete")
first=q.page_jobs("complete",page=1,page_size=100)
last=q.page_jobs("complete",page=999,page_size=100)
assert first["total"]==530 and first["pages"]==6 and len(first["items"])==100
assert last["page"]==6 and len(last["items"])==30
all_ids=[row["id"] for page in range(1,7) for row in q.page_jobs("complete",page=page,page_size=100)["items"]]
assert len(all_ids)==len(set(all_ids))==530
assert q.page_jobs("paused")["total"]==1
print("PASS download details, exact paginated counts over 500 jobs, source privacy, terminal-only bulk cleanup, busy/active protections, temporary file safety and saved file preservation")
