"""Offline import of user-approved tg-message TXT archive; no network."""
import argparse,re
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from app import db
p=argparse.ArgumentParser(description=__doc__)
p.add_argument("root",type=Path)
p.add_argument("--apply",action="store_true")
a=p.parse_args()
base=a.root.resolve(strict=True)
if not base.is_dir():raise SystemExit("Archive path is not a directory")
if a.apply:db.init()
count=0;files=0;invalid=0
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
            db.write("INSERT OR IGNORE INTO sources(chat,title,enabled) VALUES(?,?,0)",(chat,title))
            db.write("INSERT OR IGNORE INTO messages(chat,mid,title,date,sender,body,kind) VALUES(?,?,?,?,?,?,'texts')",(chat,int(mid),title,dt,sender.strip(),body.strip()))
print(f"{'IMPORT' if a.apply else 'PREVIEW'} files={files} messages={count} skipped={invalid}")
