"""Offline import of user-approved tg-message TXT archive; stop TG Hub before --apply."""
import argparse,re,hashlib,json
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from app import db, archive_store
p=argparse.ArgumentParser(description=__doc__)
p.add_argument("root",type=Path)
p.add_argument("--apply",action="store_true")
a=p.parse_args()
base=a.root.resolve(strict=True)
if not base.is_dir():raise SystemExit("Archive path is not a directory")
if a.apply:db.init()
count=0;files=0;invalid=0;groups={}
for f in sorted(base.glob("*/????-??-??.txt")):
    if f.is_symlink() or f.resolve().parent.parent!=base:continue
    m=re.fullmatch(r"(.*?)\s+\[(-?\d+)\]",f.parent.name)
    if not m:continue
    title,chat=m.groups();files+=1
    try:
        text=f.read_text(encoding="utf-8")
        day=datetime.fromisoformat(f.stem).date()
    except (OSError,ValueError):invalid+=1;continue
    for entry in re.split(r"(?m)(?=^https://t\.me/)",text):
        match=re.match(r"^https://t\.me/(?:c/\d+|[A-Za-z0-9_]+)/(\d+)\s*\n(\d{2}:\d{2}:\d{2})[|｜]([^：:\n]+)[：:](.*)$",entry,re.S)
        if not match:
            if entry.strip():invalid+=1
            continue
        mid,t,sender,body=match.groups()
        try:dt=datetime.fromisoformat(f"{day}T{t}").replace(tzinfo=ZoneInfo("Asia/Shanghai")).astimezone(ZoneInfo("UTC")).isoformat()
        except ValueError:invalid+=1;continue
        count+=1
        if a.apply:
            jid="legacy-import-"+hashlib.sha256(chat.encode()).hexdigest()[:16]
            if chat not in groups:
                now=db.utcnow();groups[chat]=jid
                db.write("INSERT OR IGNORE INTO sources(chat,title,enabled,retention_days) VALUES(?,?,0,?)",(chat,title,archive_store.default_days()))
                db.write("INSERT OR IGNORE INTO archive_tasks VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",(jid,chat,title,"",str(day),str(day),0,"complete",json.dumps(archive_store.STAT_DEFAULT),"旧日志导入",now,now))
            archive_store.put("history",jid,chat,title,int(mid),datetime.fromisoformat(dt),sender.strip(),body.strip(),"texts")
            db.write("UPDATE archive_tasks SET start=MIN(start,?),end=MAX(end,?),updated=? WHERE id=?",(str(day),str(day),db.utcnow(),jid))
if a.apply:
    for jid in groups.values():
        n=db.rows("SELECT count(*) n FROM archive_records WHERE scope='history' AND batch=?",(jid,))[0]["n"]
        archive_store.update_task(jid,{**archive_store.STAT_DEFAULT,"count":n,"new":n},"complete","旧日志导入")
    while archive_store.pending() and archive_store.flush(500):pass
print(f"{'IMPORT' if a.apply else 'PREVIEW'} files={files} messages={count} skipped={invalid}")
