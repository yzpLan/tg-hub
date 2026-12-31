"""Offline list filtering/pagination, never use a real workspace."""
import os
from tempfile import TemporaryDirectory

with TemporaryDirectory(prefix="tghub-archive-list-qa-") as tmp:
    os.environ["TG_HUB_DATA"] = tmp + "/data"
    os.environ["TG_HUB_DOWNLOADS"] = tmp + "/downloads"
    os.environ["TG_HUB_ARCHIVES"] = tmp + "/archives"
    from app import db, archive_lists
    db.init()
    rows = [
        {"chat": "3", "title": "新闻", "enabled": 1, "status": "实时采集中", "live_count": 3},
        {"chat": "1", "title": "新闻", "enabled": 1, "status": "等待新消息"},
        {"chat": "2", "title": "Alpha", "enabled": 0, "status": "已暂停"},
        {"chat": "4", "title": "Beta", "enabled": 1, "status": "账号未连接"},
        {"chat": "5", "title": "gamma", "enabled": 1, "status": "采集异常"},
    ]
    assert archive_lists.source_page(rows, "ALPHA")["sources"] == [rows[2]]
    assert archive_lists.source_page(rows, "3")["sources"] == [rows[0]]
    assert archive_lists.source_page(rows, status="enabled")["total"] == 4
    assert archive_lists.source_page(rows, status="paused")["sources"] == [rows[2]]
    assert archive_lists.source_page(rows, "新闻", limit=1)["sources"] == [rows[1]]
    assert archive_lists.source_page(rows, "新闻", limit=1, offset=9)["sources"] == [rows[0]]
    for key, index in [("collecting", 0), ("waiting", 1), ("disconnected", 3), ("error", 4)]:
        assert archive_lists.source_page(rows, status=key)["sources"] == [rows[index]]
    assert archive_lists.source_page(rows, "missing", offset=99)["offset"] == 0
    for kwargs in ({"status": "nope"}, {"limit": 0}, {"offset": -1}, {"q": "x" * 201}):
        try:
            archive_lists.source_page(rows, **kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError(kwargs)
    with db.conn() as c:
        c.execute("INSERT INTO sources(chat,title) VALUES('active','当前名称')")
        rows = [(
            "t%04d" % i, "active" if i % 2 else "removed", "旧名称" if i % 2 else "已移除来源", "",
            "2026-01-01" if i % 3 else "2026-02-01", "2026-01-31" if i % 3 else "2026-02-28",
            100, "running" if i == 0 else "complete" if i % 2 == 0 else "failed",
            '{"count":2}', "", "2026-12-01T00:00:%04d" % i, "2026-12-01T00:00:%04d" % i
        ) for i in range(523)]
        c.executemany("INSERT INTO archive_tasks VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        c.execute("INSERT INTO archive_dirty(scope,batch,chat,day) VALUES('history','t0522','removed','2026-02-01')")
        c.executemany("INSERT INTO archive_records(scope,batch,chat,mid,title,date,day,sender,body,kind) VALUES('history','t0522','removed',?,'已移除来源','2026-02-01','2026-02-01','A','hi','text')", [(1,), (2,)])
        c.execute("INSERT INTO archive_hidden VALUES('history','t0522','removed',2)")
    result = archive_lists.history_page(limit=10, offset=0)
    assert result["total"] == 523 and result["busy"]
    assert result["items"][0]["id"] == "t0522"
    assert result["items"][0]["files_pending"] == 1 and result["items"][0]["stored_count"] == 1
    assert result["source_options"] == [{"chat":"removed","title":"已移除来源"},{"chat":"active","title":"当前名称"}]
    older = archive_lists.history_page(limit=20, offset=520)
    assert len(older["items"]) == 3 and older["items"][-1]["id"] == "t0000"
    assert archive_lists.history_page(limit=20, offset=9999)["offset"] == 520
    narrowed = archive_lists.history_page(chat="active",status="failed",start="2026-01-31",end="2026-01-31")
    assert narrowed["busy"] and narrowed["total"] > 100 and all(x["chat"]=="active" and x["status"]=="failed" and x["start"]=="2026-01-01" for x in narrowed["items"])
    assert archive_lists.history_page(status="interrupted",offset=50)["total"] == 0
    for kwargs in ({"status":"bad"},{"start":"2026-02-01","end":"2026-01-01"},{"start":"20260101"},{"limit":201}):
        try:
            archive_lists.history_page(**kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError(kwargs)
    print("PASS archive list pagination/filtering, stable order, page counts, global busy, hidden records, removed source")
