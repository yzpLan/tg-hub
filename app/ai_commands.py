"""Read-only shortcuts for the built-in Web AI composer."""
import re
COMMANDS=(
    ("status","运行状态","查看当前工作空间运行状态"),
    ("sources","采集来源","查看当前采集来源有哪些"),
    ("schedules","定时任务","查看我的定时任务情况"),
    ("forwarding","转发规则","查看当前自动转发规则有哪些"),
    ("downloads","下载任务","查看我的下载任务有哪些"),
    ("history","历史同步","查看历史同步任务情况"),
    ("logs","运行日志","查看最近的运行日志"),
)
def catalog():
    return [{"name":n,"label":label} for n,label,_ in COMMANDS]+[{"name":"search","label":"搜索归档消息","argument":True}]
def expand(question):
    q=question.strip()
    for name,_,prompt in COMMANDS:
        if q.casefold()=="/"+name:return prompt
    match=re.fullmatch(r"/search[ \t]+([^\r\n]+)",q,re.I)
    if match and len(match[1])<=200:return "搜索本地归档消息，关键词："+match[1].strip()
    return question
