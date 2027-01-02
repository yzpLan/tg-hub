import os
from pathlib import Path
import os
from pathlib import Path
"""Offline end-to-end workspace isolation, directory migration and restart."""
import asyncio,http.cookiejar,importlib,json,os,subprocess,sys,time,types,urllib.request,urllib.error
from pathlib import Path
from datetime import datetime,timezone
from app import db,archive_store
from app import workspaces as reg

assert not db.DB.exists(),"fresh isolated data required"
base="http://127.0.0.1:8786"
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def request(path,body=None,csrf=None,status=200,raw=False,client=op):
    headers={}
    if body is not None:headers["Content-Type"]="application/json"
    if csrf:headers["X-CSRF-Token"]=csrf
    req=urllib.request.Request(base+path,json.dumps(body).encode() if body is not None else None,headers)
    try:
        with client.open(req,timeout=5) as r:
            assert r.status==status,(path,r.status,status)
            data=r.read()
    except urllib.error.HTTPError as e:
        data=e.read()
        assert e.code==status,(path,e.code,status,data)
    return data if raw else json.loads(data)
def start():
    p=subprocess.Popen([sys.executable,"-m","uvicorn","app.multi:app","--host","127.0.0.1","--port","8786","--no-access-log"],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    for _ in range(80):
        try:request("/healthz");return p
        except OSError:
            if p.poll() is not None:raise RuntimeError(p.stderr.read().decode())
            time.sleep(.2)
    raise RuntimeError("startup timeout")
def stop(p):
    p.terminate();p.wait(timeout=10)
def modules(wid):
    name="_test_"+wid
    pkg=types.ModuleType(name);pkg.__path__=[str(Path(db.__file__).parent)];pkg.__package__=name;pkg.WORKSPACE_ID=wid
    sys.modules[name]=pkg
    return importlib.import_module(name+".db"),importlib.import_module(name+".archive_store")
p=start()
try:
    request("/api/workspaces",status=401)
    assert not any((reg.download_root()/kind).exists() for kind in reg.DOWNLOAD_KINDS)
    assert not (reg.download_root()/".pending").exists()
    assert not Path(os.environ["TG_HUB_ARCHIVES"]).exists()
    from PIL import Image
    import io
    for name,size in (("favicon-192.png",192),("apple-touch-icon.png",180)):
        data=request("/static/"+name,raw=True)
        image=Image.open(io.BytesIO(data))
        assert image.size==(size,size) and image.mode=="RGB"
    page=request("/",raw=True)
    assert b'apple-touch-icon' in page and b'AGPL-3.0' in page and b'https://github.com/yzpLan/tg-hub' in page
    assert b'__TG_HUB_SOURCE_URL__' not in page
    csrf=request("/api/login",{"username":"root","password":"qa-test-admin"})["csrf"]
    assert len(request("/api/workspaces"))==1
    request("/api/workspaces",{"label":"QA二"},status=403)
    wid=request("/api/workspaces",{"label":"QA二"},csrf)["id"]
    path="/w/"+wid+"/api"
    assert len(request("/api/workspaces"))==2
    assert not (reg.download_root()/".pending").exists()
    assert not (Path(os.environ["TG_HUB_ARCHIVES"])/".pending").exists()
    request(path+"/dashboard",status=401,client=urllib.request.build_opener())
    request("/w/invalid/api/dashboard",status=404)
    request(path+"/settings",{"archive_default_retention":19},csrf)
    assert request("/api/settings")["archive_default_retention"]==19
    request(path+"/settings",{"api_id":222,"api_hash":"b"*32},csrf)
    assert request("/api/settings")["api_id"]==0
    assert request(path+"/settings")["api_id"]==222
    token="456:"+"a"*32
    request("/api/settings",{"bot_token":token},csrf)
    request(path+"/settings",{"bot_token":token},csrf,status=400)
    for prefix,name in (("/api","main"),(path,"second")):
        config={"sources":[{"chat":"-100123","title":name}],"rules":[{"source":"-100123","target":"-100456","name":name}],"schedules":[{"chat_id":"-100123","message":name,"time":"09:30","name":name}]}
        request(prefix+"/config/import/apply",{"content":json.dumps(config)},csrf)
        assert request(prefix+"/sources")[0]["title"]==name
        assert request(prefix+"/rules")[0]["name"]==name
        assert request(prefix+"/schedules")[0]["name"]==name
    dm,am=modules(wid)
    assert not (Path(os.environ["TG_HUB_ARCHIVES"])/".pending"/am.db.WORKSPACE_ID).exists()
    for d,a,msg in ((db,archive_store,"PRIMARY_ONLY"),(dm,am,"SECONDARY_ONLY")):
        a.put("live","","-100123","test",1,datetime.now(timezone.utc),"QA",msg,"texts")
        a.flush()
        d.enqueue("user","-100123",1,"files",msg)
        d.log("qa",msg)
        (d.ensure_download_kind("files")/"existing.txt").write_text(msg)
    for prefix,msg,other in (("/api","PRIMARY_ONLY","SECONDARY_ONLY"),(path,"SECONDARY_ONLY","PRIMARY_ONLY")):
        r=request(prefix+"/messages/search")
        assert r["total"]==1 and r["items"][0]["body"]==msg,r
        exported=request(prefix+"/messages/export?format=txt",raw=True)
        assert msg.encode() in exported and other.encode() not in exported
        assert request(prefix+"/jobs")[0]["name"]==msg
        assert any(x["detail"]==msg for x in request(prefix+"/events")["events"])
        with op.open(base+prefix+"/archive/source-events",timeout=4) as stream:
            assert stream.readline().strip()==b"event: sources"
            assert b"data:" in stream.readline()
    request("/api/workspaces/"+wid+"/rename",{"label":"第二账号"},csrf)
    assert request("/api/workspaces")[1]["label"]=="第二账号"
finally:stop(p)
# Offline migration of preexisting logs and downloads, then launch as on upgrade.
db.ensure_download_kind("texts") # old empty directory: removable
(dm.ensure_download_kind("texts")/"legacy.txt").write_text("legacy text")
reg.claim_user("main",{"id":"1001","username":"firstuser","name":"First"})
reg.claim_user(wid,{"id":"1002","username":"","name":"兰"})
assert reg.get(wid)["folder"]=="兰 [1002]"
assert reg.valid_folder(reg.identity_folder({"id":"5000","username":"","name":"../恶意\\昵称\n😺"}),"5000")
assert not reg.valid_folder("../兰 [1002]","1002")
# Simulate the old release that used a generic fallback, with existing files.
db.write("UPDATE workspaces SET folder=? WHERE id=?",("user [1002]",wid))
for bad,identity in ((wid,{"id":"1001","username":"firstuser"}),("main",{"id":"1003","username":"other"})):
    try:reg.claim_user(bad,identity)
    except reg.WorkspaceError:pass
    else:raise AssertionError("incorrect account accepted")
for d,a in ((db,archive_store),(dm,am)):
    reg.move_storage(d.WORKSPACE_ID,d,a)
    reg.move_storage(d.WORKSPACE_ID,d,a)
    assert (d.DOWNLOADS/"files"/"existing.txt").is_file()
    assert not Path(os.environ["TG_HUB_ARCHIVES"]).exists()
# Preexisting archive paths remain unchanged on account migration/rename/delete.
ar,dr=Path(os.environ["TG_HUB_ARCHIVES"]),reg.download_root()
legacy_main=ar/"firstuser [1001]"/"live"/"old.txt";legacy_main.parent.mkdir(parents=True);legacy_main.write_text("legacy primary")
legacy_second=ar/"user [1002]"/"live"/"old.txt";legacy_second.parent.mkdir(parents=True);legacy_second.write_text("legacy secondary")
assert not (db.DOWNLOADS/"texts").exists()
assert (dm.DOWNLOADS/"texts"/"legacy.txt").read_text()=="legacy text"
assert all((db.DOWNLOADS/k).is_dir() for k in reg.ACTIVE_DOWNLOAD_KINDS)
assert not (reg.download_root()/".pending").exists()
assert not (Path(os.environ["TG_HUB_ARCHIVES"])/".pending").exists()
# A collision must never merge or overwrite files on either mount.
ar,dr=Path(os.environ["TG_HUB_ARCHIVES"]),reg.download_root()
conflict=dr/"兰 [1002]";conflict.mkdir()
try:reg.upgrade_legacy_folder(wid)
except reg.WorkspaceError:pass
else:raise AssertionError("unexpected folder merge")
assert (ar/"user [1002]"/"live").is_dir() and not (ar/"兰 [1002]").exists()
assert reg.get(wid)["folder"]=="user [1002]"
conflict.rmdir()
p=start()
try:
    assert request("/api/session")["csrf"]==csrf
    assert request("/api/workspaces")[1]["user_id"]=="1002"
    assert request("/api/workspaces")[1]["folder"]=="兰 [1002]"
    assert (dr/"兰 [1002]"/"files"/"existing.txt").is_file()
    assert (dr/"兰 [1002]"/"texts"/"legacy.txt").read_text()=="legacy text"
    assert not (dr/"firstuser [1001]"/"texts").exists()
    assert legacy_second.read_text()=="legacy secondary" and not (ar/"兰 [1002]").exists()
    assert not (dr/"user [1002]").exists()
    assert request("/api/archive/info")["storage"]=="database"
    assert request(path+"/archive/info")["storage"]=="database"
    assert request("/api/messages/search")["total"]==1
    assert request(path+"/messages/search")["total"]==1
    request(path+"/archive/clear-live",{"chat":"-100123"},csrf)
    assert request(path+"/messages/search")["total"]==0
    assert request("/api/messages/search")["total"]==1
    # Batch operations are scoped to the selected source IDs, not other workspaces.
    request(path+"/config/import/apply",{"content":json.dumps({"sources":[{"chat":"-100777","title":"batch A"},{"chat":"-100778","title":"keep B"}]})},csrf)
    r=request(path+"/sources/batch",{"chats":["-100777","-100999"],"action":"retention","retention_days":33},csrf)
    assert r["success"]==1 and r["failed"]==1,r
    sources={x["chat"]:x for x in request(path+"/sources")}
    assert sources["-100777"]["retention_days"]==33 and sources["-100778"]["retention_days"]!=33
    assert request("/api/sources")[0]["retention_days"]!=33
    assert request(path+"/sources/batch",{"chats":["-100777"],"action":"pause"},csrf)["success"]==1
    assert request(path+"/sources/batch",{"chats":["-100777"],"action":"remove"},csrf)["success"]==1
    assert {x["chat"] for x in request(path+"/sources")}=={"-100123","-100778"}
    request(path+"/sources/batch",{"chats":["-100778"],"action":"remove"},status=403)
    # Delete a third workspace completely, verify wrong password and CSRF.
    third=request("/api/workspaces",{"label":"delete QA"},csrf)["id"]
    td,ta=modules(third)
    assert not (dr/".pending").exists()
    (td.ensure_download_kind("files")/"remove.txt").write_text("temporary QA")
    ta.put("live","","-100123","QA",1,datetime.now(timezone.utc),"QA","temporary QA","texts")
    ta.flush()
    legacy_third=(Path(os.environ["TG_HUB_ARCHIVES"])/".pending"/ta.db.WORKSPACE_ID)/"old.txt";legacy_third.parent.mkdir(parents=True);legacy_third.write_text("legacy third")
    delete="/api/workspaces/"+third+"/delete"
    request(delete,{"password":"wrong"},csrf,status=403)
    request(delete,{"password":"qa-test-admin"},status=403)
    assert td.DB.exists()
    assert request(delete,{"password":"qa-test-admin","delete_downloads":True},csrf)["ok"]
    assert not td.DATA.exists() and legacy_third.read_text()=="legacy third" and not td.DOWNLOADS.exists()
    assert not (dr/".pending").exists() and legacy_third.exists()
    request("/w/"+third+"/api/dashboard",status=404)
    # Primary account is deletable while another remains; global auth survives.
    assert request("/api/workspaces/main/delete",{"password":"qa-test-admin"},csrf)["ok"]
    assert legacy_main.read_text()=="legacy primary"
    retained=reg.download_root()/"已保留下载"/"firstuser [1001] [main]"/"files"/"existing.txt"
    assert retained.is_file()
    assert request("/api/session")["csrf"]==csrf
    request("/api/dashboard",status=404)
    assert request(path+"/sources")[0]["chat"]
    assert request("/api/workspaces/"+wid+"/delete",{"password":"qa-test-admin"},csrf,status=400)
    assert len(request("/api/workspaces"))==1
    request(path+"/logout",{},csrf)
    request(path+"/dashboard",status=401)
    csrf=request("/api/login",{"username":"root","password":"qa-test-admin"})["csrf"]
finally:stop(p)
p=start()
try:
    assert request("/api/session")["csrf"]==csrf
    assert [r["id"] for r in request("/api/workspaces")]==[wid]
    assert request(path+"/sources")
    request("/api/dashboard",status=404)
finally:stop(p)
print("PASS: isolated accounts, secure workspace deletion (including primary), retained downloads, CSRF/password, restart, batch source operations")
