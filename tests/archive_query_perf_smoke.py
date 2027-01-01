"""Exact old/new query comparison on synthetic 10,409 durable archive rows.
No network, protected content, existing data or persistent schema change."""
import statistics,time,threading
from contextlib import contextmanager
from unittest.mock import patch
from datetime import datetime,timedelta,timezone
from app import db,archive_store as a,web
assert not db.DB.exists()
db.init()

def old(chat="",q="",start="",end="",limit=100,offset=0,scope="all",sender="",task="",sort="desc"):
    where,args=web.message_filters(chat,q,start,end,scope,sender,task)
    direction="ASC" if sort=="asc" else "DESC"
    cte="""WITH filtered AS (SELECT * FROM archive_records"""+where+"""), ranked AS (
      SELECT *,ROW_NUMBER() OVER(PARTITION BY chat,mid ORDER BY CASE scope WHEN 'live' THEN 0 ELSE 1 END,batch DESC) AS rn,
      MAX(CASE WHEN scope='live' THEN 1 ELSE 0 END) OVER(PARTITION BY chat,mid) AS has_live,
      MAX(CASE WHEN scope='history' THEN 1 ELSE 0 END) OVER(PARTITION BY chat,mid) AS has_history
      FROM filtered) """
    with db.conn(visible=True) as c:
        c.execute("BEGIN")
        total=c.execute(cte+"SELECT count(*) FROM ranked WHERE rn=1",args).fetchone()[0]
        rows=[dict(x) for x in c.execute(cte+"SELECT * FROM ranked WHERE rn=1 ORDER BY date "+direction+",chat "+direction+",mid "+direction+" LIMIT ? OFFSET ?",(*args,limit,offset))]
    for row in rows:row.pop("rn",None);row["link"]=a.record_link(row)
    return {"items":rows,"total":total}

base=datetime(2027,1,1,tzinfo=timezone.utc);tz=a.zone()
def row(scope,batch,i,*,mid=None,chat=None,body=None):
    chat=chat or str(-1001000000000-i%14);mid=i//14+1 if mid is None else mid
    stamp=base+timedelta(minutes=i//3)
    return (scope,batch,chat,mid,"Synthetic title "+str(i%14),stamp.isoformat(),a.day_for(stamp,tz),"sender"+str(i%7),
            body or ("keyword "+str(i%9)+" "+("generated synthetic body text "*8)),"texts",
            "file"+str(i%5),i%500,None,"","quote sender "+str(i%7),"reply "+str(i%11),"resolved",0,"")
rows=[row("live","",i) for i in range(9500)]
# Some repeated live/history and history/history keys, distinct filters/date;
# deliberately include two nonempty live batches to test general winner logic.
rows.extend(row("history","batch-a",i) for i in range(450))
rows.extend(row("history","batch-z",i,body="history winner only needle") for i in range(250))
rows.extend(row("history","batch-a",i) for i in range(9500,9707))
rows.extend(row("live","legacy-nonempty",i,body="legacy live precedence") for i in range(2))
assert len(rows)==10409
with db.conn() as c:
    c.executemany("INSERT INTO archive_records("+a.RECORD_COLUMNS+") VALUES("+",".join(["?"]*19)+")",rows)
    c.executemany("INSERT INTO archive_hidden VALUES(?,?,?,?)",[rows[i][:4] for i in (17,33,128,9501,9951)])
live=rows[:9500]

def set_pending(n):
    db.pending_records.clear()
    for i in range(n):
        if i%3==0:
            original=live[i];r=list(original);r[8]="pending edited needle";r[15]="pending reply needle";r[5]=(base-timedelta(minutes=i)).isoformat();r[6]=a.day_for(r[5],tz);r=tuple(r)
        elif i%3==1:
            original=live[i];r=None
        else:
            original=None;r=row("live","",20000+i,body="new pending needle")
        key=(original or r)[:4]
        db.pending_records[key]={"original":original,"row":r,"receipt":None}
    assert len(db.pending_records)==n

def eq(**kw):
    before=old(**kw);after=web.query_message_page(**kw)
    assert before==after,(kw,before["total"],after["total"],[(x["scope"],x["batch"],x["chat"],x["mid"]) for x in before["items"][:2]],[(x["scope"],x["batch"],x["chat"],x["mid"]) for x in after["items"][:2]])
    return before

with db.runtime_wal():
    for n in (0,100,499):
        set_pending(n)
        total=eq()["total"];last=(total-1)//100*100
        for kw in ({"offset":last},{"offset":total+100},{"sort":"asc"},{"scope":"live"},
                   {"scope":"history"},{"scope":"history","task":"batch-a"},{"scope":"history","task":"batch-z","q":"needle"},
                   {"scope":"all","task":"ignored"},{"chat":rows[0][2]},{"chat":rows[0][2],"sort":"asc"},
                   {"sender":"sender1","q":"keyword 1"},{"q":"history winner only needle"},{"q":"pending reply needle"},
                   {"start":"2027-01-01","end":"2027-01-01"},{"start":"2026-12-31","end":"2026-12-31","sort":"asc"},
                   {"scope":"live","q":"legacy live precedence"},{"q":"new pending needle"},{"q":"file2","limit":200}):
            eq(**kw)
        for label,kw in (("first",{}),("last",{"offset":last}),("live",{"scope":"live"}),("history-task",{"scope":"history","task":"batch-a"})):
            timings=[[],[]]
            for _ in range(5):
                for index,fn in enumerate((old,web.query_message_page)):
                    t=time.perf_counter();fn(**kw);timings[index].append((time.perf_counter()-t)*1000)
            old_ms,new_ms=map(statistics.median,timings)
            print(f"pending={n} {label}: {old_ms:.2f} -> {new_ms:.2f} ms ({(1-new_ms/old_ms)*100:.1f}% lower)",flush=True)
    # Canonical live-only workspace: verify the single-key fast path
    # against the old ranked query, using exactly 10,409 durable rows.
    db.pending_records.clear()
    with db.conn() as c:
        c.execute("DELETE FROM archive_records WHERE scope='history' OR batch<>''")
        c.executemany("INSERT INTO archive_records("+a.RECORD_COLUMNS+") VALUES("+",".join(["?"]*19)+")",[row("live","",i) for i in range(9500,10409)])
    for n in (0,100,499):
        set_pending(n)
        total=eq()["total"];last=(total-1)//100*100
        for kw in ({"offset":last},{"scope":"live","q":"pending reply needle"},{"scope":"history"},{"sort":"asc"},{"chat":rows[0][2]},{"start":"2027-01-01","end":"2027-01-01"}):eq(**kw)
        for label,kw in (("canonical first",{}),("canonical last",{"offset":last})):
            timings=[[],[]]
            for _ in range(5):
                for index,fn in enumerate((old,web.query_message_page)):
                    t=time.perf_counter();fn(**kw);timings[index].append((time.perf_counter()-t)*1000)
            old_ms,new_ms=map(statistics.median,timings)
            print(f"pending={n} {label}: {old_ms:.2f} -> {new_ms:.2f} ms ({(1-new_ms/old_ms)*100:.1f}% lower)",flush=True)
    db.pending_records.clear()
    # The new read releases BUFFER_LOCK only after freezing a coherent
    # SQLite/WAL + TEMP snapshot. A concurrent flush and second edit must
    # complete before the reader proceeds and cannot alter its count/body.
    set_pending(100);expected=old(q="pending edited needle")
    original_snapshot=db.read_snapshot
    pinned=threading.Event();mutated=threading.Event();errors=[]
    def writer():
        try:
            assert pinned.wait(5)
            db.flush_pending()
            db.write("UPDATE archive_records SET body='newer durable edit' WHERE scope='live' AND batch='' AND chat=? AND mid=?",live[0][2:4])
        except BaseException as ex:errors.append(ex)
        finally:mutated.set()
    @contextmanager
    def paused_snapshot(**kw):
        with original_snapshot(**kw) as c:
            pinned.set();assert mutated.wait(5),"writer blocked on reader lock"
            yield c
    t=threading.Thread(target=writer);t.start()
    with patch.object(db,"read_snapshot",side_effect=paused_snapshot):
        assert web.query_message_page(q="pending edited needle")==expected
    t.join(5);assert not t.is_alive() and not errors,errors
    assert web.query_message_page(q="pending edited needle")["total"]==expected["total"]-1
    assert web.query_message_page(q="newer durable edit")["total"]==1
print("PASS exact old/new winner, flags, rows, ordering, counts, filters, hidden, duplicates, pending edits/deletes/replies, date and history task queries")
