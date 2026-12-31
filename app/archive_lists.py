"""Read-only, workspace-scoped archive list pagination.

The unpaged archive APIs remain the source of choices used on other screens.
These functions only affect source management and historical task listings.
"""
from datetime import date
import json
from . import db

SOURCE_STATUSES = {
    "": None,
    "enabled": None,
    "paused": None,
    "collecting": "实时采集中",
    "waiting": "等待新消息",
    "disconnected": "账号未连接",
    "error": "采集异常",
}
HISTORY_STATUSES = {"", "running", "complete", "failed", "interrupted"}

def _pagination(limit, offset):
    if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or offset < 0:
        raise ValueError("分页参数无效")
    return limit, (offset // limit) * limit

def _clamp(total, limit, offset):
    return min(offset, max(0, (max(0, total - 1) // limit) * limit))

def source_page(rows, q="", status="", limit=30, offset=0):
    """Filter a source_snapshot() including its live status, then page it.

    Sort ties deterministically so real-time statistic updates cannot shuffle
    a page. Search source names and IDs, never message bodies.
    """
    limit, offset = _pagination(limit, offset)
    if not isinstance(q, str) or len(q) > 200 or status not in SOURCE_STATUSES:
        raise ValueError("来源筛选条件无效")
    term = q.strip().casefold()
    def matches(r):
        if term and not any(term in str(r.get(k) or "").casefold() for k in ("title", "chat")):
            return False
        if status == "enabled":
            return bool(r.get("enabled"))
        if status == "paused":
            return not r.get("enabled")
        return not status or r.get("status") == SOURCE_STATUSES[status]
    filtered = sorted((r for r in rows if matches(r)), key=lambda r: (str(r.get("title") or ""), str(r.get("chat") or "")))
    total = len(filtered)
    offset = _clamp(total, limit, offset)
    return {"sources": filtered[offset:offset+limit], "total": total, "limit": limit, "offset": offset}

def _date(value):
    if value in (None, ""):
        return ""
    if not isinstance(value, str):
        raise ValueError("日期筛选条件无效")
    try:
        day = date.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError
        return value
    except ValueError:
        raise ValueError("日期筛选条件无效") from None

def history_page(chat="", start="", end="", status="", limit=30, offset=0):
    """Filter task source, status, and overlapping inclusive date range.

    SQL pagination covers all tasks (not the old 500-task cap). Expensive
    pending/stored counts are computed for the requested page only. The busy
    flag and source options do not depend on the selected page or filters.
    """
    limit, offset = _pagination(limit, offset)
    start, end = _date(start), _date(end)
    if not isinstance(chat, str) or len(chat) > 150 or status not in HISTORY_STATUSES or (start and end and start > end):
        raise ValueError("历史任务筛选条件无效")
    clauses, args = [], []
    if chat:
        clauses.append("chat=?")
        args.append(chat)
    if status:
        clauses.append("status=?")
        args.append(status)
    if start:
        clauses.append("end>=?")
        args.append(start)
    if end:
        clauses.append("start<=?")
        args.append(end)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with db.conn() as c:
        c.execute("BEGIN")
        total = c.execute("SELECT count(*) FROM archive_tasks" + where, args).fetchone()[0]
        offset = _clamp(total, limit, offset)
        rows = c.execute(
            """SELECT t.*,
               (SELECT count(*) FROM archive_dirty d WHERE d.scope='history' AND d.batch=t.id) files_pending,
               (SELECT count(*) FROM archive_records a WHERE a.scope='history' AND a.batch=t.id
                 AND NOT EXISTS(SELECT 1 FROM archive_hidden h WHERE h.scope=a.scope AND h.batch=a.batch AND h.chat=a.chat AND h.mid=a.mid)) stored_count
               FROM (SELECT * FROM archive_tasks""" + where + " ORDER BY created DESC,id DESC LIMIT ? OFFSET ?) t ORDER BY t.created DESC,t.id DESC",
            (*args, limit, offset),
        ).fetchall()
        busy = c.execute("SELECT 1 FROM archive_tasks WHERE status='running' LIMIT 1").fetchone() is not None
        source_options = [dict(x) for x in c.execute(
            """SELECT h.chat,COALESCE(s.title,
               (SELECT t.title FROM archive_tasks t WHERE t.chat=h.chat ORDER BY t.created DESC,t.id DESC LIMIT 1)) title
               FROM (SELECT DISTINCT chat FROM archive_tasks) h LEFT JOIN sources s ON s.chat=h.chat ORDER BY title,h.chat"""
        )]
    items = []
    for raw in rows:
        row = dict(raw)
        stats = json.loads(row.pop("result"))
        pending, stored = row["files_pending"], row["stored_count"]
        row.update(stats)
        row["files_pending"], row["stored_count"] = pending, stored
        items.append(row)
    return {"items": items, "total": total, "offset": offset, "limit": limit, "busy": busy, "source_options": source_options}
