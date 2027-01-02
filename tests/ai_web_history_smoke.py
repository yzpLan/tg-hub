"""Real process/HTTP regression of durable Web AI history, no actual provider/TG."""
import http.cookiejar,json,os,subprocess,threading,time,urllib.request,urllib.error
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from app import db,ai_history
base="http://127.0.0.1:8762";model_base="http://127.0.0.1:8763/v1";key="synthetic-history-api-key"
calls=[];lock=threading.Lock();blocked=threading.Event();release=threading.Event();restart_blocked=threading.Event();restart_release=threading.Event()
class Model(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_POST(self):
        assert self.headers["Authorization"]=="Bearer "+key
        body=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        q=next(i["content"] for i in body["messages"][::-1] if i["role"]=="user")
        prior=[i for i in body["messages"][1:-1] if i["role"] in ("user","assistant")]
        assert len(prior)<=6 and len(json.dumps(prior,ensure_ascii=False).encode())<=8192
        assert "very-old-private-context" not in json.dumps(prior,ensure_ascii=False)
        with lock:
            calls.append((q,prior));count=sum(v[0]==q for v in calls)
        if q=="slow history":
            blocked.set();assert release.wait(10)
        if q=="restart pending" and count==1:
            restart_blocked.set();assert restart_release.wait(10)
        content="final "+q
        if q=="secret answer":content="echo "+key+" sk-ABCDEFGHIJKLMNOPQRSTUVWX"
        raw=json.dumps({"choices":[{"finish_reason":"stop","message":{"content":content,"reasoning_content":"synthetic reasoning secret not persisted"}}]}).encode()
        try:
            self.send_response(200);self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw)
        except (BrokenPipeError,ConnectionResetError):pass

model=ThreadingHTTPServer(("127.0.0.1",8763),Model);threading.Thread(target=model.serve_forever,daemon=True).start()
class Client:
    def __init__(self):
        self.jar=http.cookiejar.CookieJar();self.op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar));self.csrf=""
    def call(self,path,body=None,code=200):
        h={}
        if body is not None:h={"Content-Type":"application/json","X-CSRF-Token":self.csrf}
        req=urllib.request.Request(base+path,data=json.dumps(body).encode() if body is not None else None,headers=h)
        try:
            with self.op.open(req,timeout=15) as r:
                out=json.load(r);assert r.status==code,(path,r.status,code,out);return out
        except urllib.error.HTTPError as e:
            out=json.load(e);assert e.code==code,(path,e.code,code,out);return out
    def login(self,username="root"):
        self.csrf=self.call("/api/login",{"username":username,"password":"qa-test-admin"})["csrf"]
    def config(self,root="",**extra):
        return self.call(root+"/api/ai/settings",{"base_url":model_base,"model":"qa","api_key":key,"web_enabled":True,"role":"read",**extra})
    def ask(self,q,rid,root="",code=200):
        return self.call(root+"/api/ai/chat",{"question":q,"request_id":rid},code)
def start():
    p=subprocess.Popen(["python","-m","uvicorn","app.multi:app","--host","127.0.0.1","--port","8762","--no-access-log","--log-level","warning"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            with urllib.request.urlopen(base+"/healthz",timeout=.5) as r:
                if json.load(r)["ok"]:return p
        except OSError:time.sleep(.05)
    p.kill();p.wait();raise AssertionError("server not started")
def stop(p,kill=False):
    if p and p.poll() is None:
        (p.kill if kill else p.terminate)();p.wait(timeout=15)
def background(fn):
    result=[]
    def run():
        try:result.append(fn())
        except Exception as e:result.append(e)
    t=threading.Thread(target=run);t.start();return t,result
def visible(c,root=""):return c.call(root+"/api/ai/chat")
p=None
try:
    p=start();a=Client();b=Client();unauth=Client()
    unauth.call("/api/ai/chat",code=401);a.login();b.login()
    a.config()
    r=a.ask("first Web question","first_request_1234")
    assert r["answer"]=="final first Web question" and r["turn_id"]>0 and r["status"]=="completed"
    assert visible(b)["messages"]==visible(a)["messages"] # different verified login cookies, same sole Web admin
    duplicate=b.ask("first Web question","first_request_1234")
    assert duplicate["turn_id"]==r["turn_id"] and len(calls)==1
    b.ask("different question","first_request_1234",code=400)
    a.ask("secret answer","secret_request_1234")
    assert key not in json.dumps(visible(a)) and "sk-ABCDEFGHIJKLMNOPQRSTUVWX" not in json.dumps(visible(a))
    # Seed older synthetic turns via the same durable store to exercise >30 without rate-spamming.
    actor=db.rows("SELECT id,revision FROM mcp_keys WHERE workspace='main' AND actor_kind='web_ai'")[0]
    for i in range(35):
        question="very-old-private-context" if i==0 else "synthetic historic "+str(i)
        ident,_=ai_history.start(db,"seed_request_"+str(i).zfill(4),actor,question)
        ai_history.finish(db,ident,"completed","synthetic response "+str(i),{"tool_calls":0})
    page=visible(a)
    assert page["has_more"] and page["next_before"] and len(page["messages"])==60
    ids={v["turn_id"] for v in page["messages"]}
    older=a.call("/api/ai/chat?before="+str(page["next_before"])+"&limit=30")
    assert not older["has_more"] and not ids.intersection(v["turn_id"] for v in older["messages"])
    assert len({v["turn_id"] for v in older["messages"]}|ids)==37
    db_rows=db.rows("SELECT question,answer,response_meta FROM ai_web_history")
    assert key not in json.dumps(db_rows) and "synthetic reasoning secret" not in json.dumps(db_rows)
    # Different workspace/entry isolated; new model revision doesn't receive
    # prior sensitive turns, but the same verified admin can still read them.
    wid=a.call("/api/workspaces",{"label":"Other QA"})["id"];other="/w/"+wid
    a.config(other)
    assert not visible(b,other)["messages"]
    a.ask("other workspace","other_request_1234",other)
    assert "other workspace" not in json.dumps(visible(a)) and len(visible(b,other)["messages"])==2
    a.config(model="qa-new")
    a.ask("new policy context","policy_request_1234")
    assert calls[-1][1]==[] and visible(b)["has_more"]
    from app import mcp_store
    a.config(model="qa-new",capabilities=sorted(set(mcp_store.default_caps("read"))|{"private_read"}))
    a.ask("private role context","private_role_1234")
    a.config(model="qa-new",capabilities=mcp_store.default_caps("read"))
    a.ask("after private revoked","private_revoked_1234")
    assert calls[-1][1]==[] and visible(b)["has_more"]

    # An in-flight question is visible from a second device, cannot be
    # cleared or duplicated, and has real progress. No separate model call.
    t,results=background(lambda:a.ask("slow history","slow_history_1234"))
    assert blocked.wait(5)
    remote=visible(b)
    assert remote["active"] and remote["active_request_id"]=="slow_history_1234"
    assert remote["messages"][-1]["status"]=="pending"
    pr=b.call("/api/ai/progress?request_id=slow_history_1234")
    assert pr["active"] and pr["request_id"]=="slow_history_1234"
    b.call("/api/ai/clear",{},400)
    b.ask("another while busy","busy_request_1234",code=400)
    release.set();t.join(12)
    assert len(results)==1 and not isinstance(results[0],Exception) and results[0]["answer"]=="final slow history"
    assert not visible(b)["active"] and visible(b)["messages"][-1]["status"]=="completed"

    # Fresh server process and a fresh login: visible history persisted.
    stop(p);p=start();c=Client();c.login()
    assert visible(c)["messages"][-1]["content"]=="final slow history"
    assert len(visible(c,other)["messages"])==2
    # Simulated interruption during model call: restart marks pending without
    # fabricating the answer or calling the model again; same-id explicit retry.
    t,results=background(lambda:c.ask("restart pending","restart_request_1234"))
    assert restart_blocked.wait(5)
    stop(p,kill=True);p=None;restart_release.set();t.join(12)
    assert results and isinstance(results[0],Exception)
    n=len(calls);p=start();d=Client();d.login()
    state=visible(d);assert not state["active"] and state["messages"][-1]["status"]=="interrupted"
    assert "未完成" in state["messages"][-1]["content"] and len(calls)==n
    again=d.ask("restart pending","restart_request_1234")
    assert again["answer"]=="final restart pending" and again["turn_id"]==state["messages"][-1]["turn_id"]
    # Disabled entry preserves same administrator's history and clear remains
    # explicit. Different workspace survives clear, even after restart.
    d.config(web_enabled=False,model="qa-new")
    state=visible(d);assert not state["enabled"] and state["messages"]
    d.call("/api/ai/clear",{})
    assert not visible(d)["messages"] and visible(d,other)["messages"]
    stop(p);p=start();e=Client();e.login()
    assert not visible(e)["messages"] and visible(e,other)["messages"]
    # Mutable Web admin name is not a new account; a fresh authenticated
    # login after rename sees the same independent workspace's history.
    e.call("/api/admin/profile",{"username":"renamed-admin"})
    renamed=Client();renamed.login("renamed-admin")
    assert visible(renamed,other)["messages"] and not visible(renamed)["messages"]
    # Explicit removal of the primary workspace must not leave its chat
    # records behind in the shared auth DB; other workspace remains.
    renamed.config()
    renamed.ask("before workspace removal","remove_workspace_1234")
    assert visible(renamed)["messages"]
    renamed.call("/api/workspaces/main/delete",{"password":"qa-test-admin","delete_downloads":False})
    assert not db.rows("SELECT id FROM ai_web_history")
    assert visible(renamed,other)["messages"]
    print("PASS real Web HTTP durable visible history, pagination, same-admin second login, workspace isolation, permission revision bounded context, pending/clear conflict, process restart interruption, explicit retry, redaction and no fake recovery")
finally:
    release.set();restart_release.set();stop(p);model.shutdown()
