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
assert rows[complete]["display_path"]=="/qa/nas/Telegram/files/keep.apk" and rows[complete]["file_state"]=="present"
assert rows[running]["file_state"]=="not_applicable"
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
# Missing state is computed from the filesystem, does not rewrite history,
# and disappears if a file returns. Partial/suspicious paths are never followed.
missing=job(1600,"complete");db.set_job(missing,path="files/deleted.apk",bytes=5,total=5)
def current(jid):
    return next(x for x in q.page_jobs("complete",page=1,page_size=200)["items"] if x["id"]==jid)
assert current(missing)["file_state"]=="missing" and current(missing)["status"]=="complete"
(folder/"deleted.apk").write_bytes(b"saved")
assert current(missing)["file_state"]=="present"
(folder/"deleted.apk").unlink()
assert current(missing)["file_state"]=="missing"
sy=job(1601,"complete");(folder/"fake.apk").symlink_to(saved);db.set_job(sy,path="files/fake.apk")
assert current(sy)["file_state"]=="unavailable"
invalid=job(1602,"complete");db.set_job(invalid,path="../outside.apk")
assert current(invalid)["file_state"]=="unavailable"
oldroot=db.DOWNLOADS
db.DOWNLOADS=oldroot/"unmounted"
assert current(missing)["file_state"]=="unavailable"
db.DOWNLOADS=oldroot
assert db.enqueue("user","-100123",1600,"files","deleted.apk",5)["status"]=="queued"
assert db.enqueue("user","-100123",1601,"files","fake.apk",5)["status"]=="complete"
linked=db.enqueue_link({"url":"https://example.org/again.png","name":"again.png","kind":"photos","size":5})
db.set_job(linked["id"],status="complete",path="photos/again.png",bytes=5,total=5)
assert current(linked["id"])["file_state"]=="missing"
assert db.enqueue_link({"url":"https://example.org/again.png","name":"again.png","kind":"photos","size":5})["status"]=="queued"
assert saved.read_bytes()==b"saved"
print("PASS download details, pagination, missing-file tracking and restoration, explicit re-download, source privacy, terminal-only cleanup and saved file preservation")

# Explicit file cleanup, synthetic files and historical records only.
import hashlib
def exact(mid,name,data=b"verified",*,kind="files",create=True,sha=True,status="complete"):
    p=db.DOWNLOADS/kind/name
    if create:p.write_bytes(data)
    jid=job(mid,status,kind)
    db.set_job(jid,path=f"{kind}/{name}",bytes=len(data),total=len(data),sha256=hashlib.sha256(data).hexdigest() if sha else "")
    return jid,p

# Any active worker forbids deleting originals, including a cancelled worker.
blocked,blocked_path=exact(1700,"busy.apk")
for active in (busy,None):
    try:q.clear_jobs("selected",[blocked],busy=active,delete_files=True)
    except ValueError:pass
    else:raise AssertionError("active worker allowed physical deletion")
    assert blocked_path.is_file() and db.rows("SELECT * FROM jobs WHERE id=?",(blocked,))
db.set_job(running,status="paused")
r=q.clear_jobs("selected",[blocked],delete_files=True)
assert r["cleared"]==1 and r["deleted_files"]==1 and not blocked_path.exists()
assert r["missing_files"]==r["retained_shared"]==r["skipped_files"]==0

# A still referenced deduplicated path is retained even for explicit removal.
one,shared=exact(1701,"shared.apk")
two,_=exact(1702,"shared.apk",create=False)
r=q.clear_jobs("selected",[one],delete_files=True)
assert r["cleared"]==1 and r["retained_shared"]==1 and shared.is_file()
r=q.clear_jobs("selected",[two],delete_files=True)
assert r["cleared"]==1 and r["deleted_files"]==1 and not shared.exists()
one,shared=exact(1703,"shared-both.apk")
two,_=exact(1704,"shared-both.apk",create=False)
r=q.clear_jobs("selected",[one,two],delete_files=True)
assert r["cleared"]==2 and r["deleted_files"]==1 and not shared.exists()
one,shared=exact(1705,"legacy-ref.apk")
two,_=exact(1706,"legacy-ref.apk",create=False)
db.set_job(two,path="files/./legacy-ref.apk")
r=q.clear_jobs("selected",[one],delete_files=True)
assert r["cleared"]==1 and r["retained_shared"]==1 and shared.is_file()
r=q.clear_jobs("selected",[two],delete_files=True)
assert r["cleared"]==1 and r["skipped_files"]==1 and shared.is_file()

missing,p=exact(1707,"missing.apk",create=False)
replacement,replaced=exact(1708,"replaced.apk")
replaced.write_bytes(b"replace!") # same size, different hash
legacy,old=exact(1709,"no-hash.apk",sha=False)
outside=db.DOWNLOADS/"outside.apk";outside.write_bytes(b"verified")
link,p=exact(1710,"symlink.apk",create=False)
p.symlink_to(outside)
hard,p2=exact(1711,"hardlink.apk",create=False)
os.link(outside,p2)
traversal=job(1712,"complete")
db.set_job(traversal,path="files/../outside.apk",bytes=8,total=8,sha256=hashlib.sha256(b"verified").hexdigest())
r=q.clear_jobs("selected",[missing,replacement,legacy,link,hard,traversal],delete_files=True)
assert r["cleared"]==6 and r["deleted_files"]==0 and r["missing_files"]==1 and r["skipped_files"]==5,r
assert replaced.read_bytes()==b"replace!" and old.read_bytes()==b"verified" and outside.read_bytes()==b"verified" and p.is_symlink() and p2.is_file()

# A skipped record with an unsafe partial still protects its shared output.
one,shared=exact(1713,"partial-shared.apk")
two,_=exact(1714,"partial-shared.apk",create=False)
badpart=folder/(".tg-"+two+".part");badpart.symlink_to(outside)
r=q.clear_jobs("selected",[one,two],delete_files=True)
assert r["cleared"]==1 and r["skipped"]==1 and r["retained_shared"]==1 and shared.is_file()
assert badpart.is_symlink() and outside.is_file()
badpart.unlink()
r=q.clear_jobs("selected",[two],delete_files=True)
assert r["deleted_files"]==1 and not shared.exists()

# Explicit deletion requires the registry's exact active workspace root.
other,actual=exact(1715,"registered.apk")
db.DOWNLOADS=db.DOWNLOADS/"not-this-account"
try:
    try:q.clear_jobs("selected",[other],delete_files=True)
    except ValueError:pass
    else:raise AssertionError("foreign download root accepted")
finally:db.DOWNLOADS=oldroot
assert actual.is_file()
# A symlinked category is not followed even if it appears to contain the
# recorded name/hash. Record itself is also preserved because partial state
# cannot safely be determined.
photo_dir=db.DOWNLOADS/"photos"
photo_hold=db.DOWNLOADS/"photos-hold"
photo_dir.rename(photo_hold)
photo_dir.symlink_to(folder,target_is_directory=True)
photo=job(1716,"complete","photos")
db.set_job(photo,path="photos/registered.apk",bytes=8,total=8,sha256=hashlib.sha256(b"verified").hexdigest())
r=q.clear_jobs("selected",[photo],delete_files=True)
assert r["cleared"]==0 and r["skipped"]==1 and actual.is_file()
photo_dir.unlink();photo_hold.rename(photo_dir)

# Default cleanup continues to preserve original NAS files.
default,ordinary=exact(1717,"ordinary.apk")
r=q.clear_jobs("selected",[default])
assert r["cleared"]==1 and r["deleted_files"]==0 and ordinary.is_file()
# Clean remaining synthetic completed records (old pagination data included),
# then demonstrate category clearing deletes proven originals only.
while q.info()["counts"].get("complete",0):
    r=q.clear_jobs("completed",[])
    assert r["cleared"]>0
completed,completed_file=exact(1718,"completed.apk")
failed2=job(1719,"failed");(folder/(".tg-"+failed2+".part")).write_bytes(b"part")
r=q.clear_jobs("completed",[],delete_files=True)
assert r["cleared"]==1 and r["deleted_files"]==1 and not completed_file.exists()
assert db.rows("SELECT id FROM jobs WHERE id=?",(failed2,))
terminal,terminal_file=exact(1720,"terminal.apk")
r=q.clear_jobs("terminal",[],delete_files=True)
# Existing deliberately suspicious partial from prior regression stays.
assert r["deleted_files"]==1 and not terminal_file.exists()
assert not db.rows("SELECT id FROM jobs WHERE id IN (?,?)",(terminal,failed2))
assert ordinary.is_file() and actual.is_file() and outside.read_bytes()==b"verified"
print("PASS optional physical cleanup: defaults safe, verified originals, missing/replaced/legacy/symlink/hardlink/foreign paths, dedup references, active workers, selected/completed/terminal")
