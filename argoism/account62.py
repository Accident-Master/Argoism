"""Opt-in personal Owner binding. No credential or renewal in web storage."""
import json
import secrets
import sqlite3
import time
import unicodedata
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .core import Problem, canonical, digest, uid
from .auth import token_digest
from .storage import atomic_write

router=APIRouter(prefix="/api/v1/account")
TTL=900
WEEK=604800


def bound(sql):
    return isinstance(sql,sqlite3.Connection) and sql.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='local_owner_v1'").fetchone() is not None


def binding(sql):
    return digest(str(Path(sql.execute("PRAGMA database_list").fetchone()[2]).resolve()))


def session_owner(sql, token_hash):
    row=sql.execute("""SELECT p.* FROM local_sessions_v1 l CROSS JOIN local_owner_v1 a
        JOIN principals p ON p.id=a.owner WHERE p.kind='owner' AND p.state='active'
        AND l.h=? AND l.until>? AND a.location=?""",(token_hash,time.time(),binding(sql))).fetchone()
    return row


def clear_restored(sql):
    if bound(sql):
        sql.execute("DELETE FROM local_sessions_v1")
        sql.execute("UPDATE local_owner_v1 SET devices='{}',location='' ")


def create_tables(sql):
    sql.execute("""CREATE TABLE local_owner_v1(owner TEXT PRIMARY KEY REFERENCES principals(id),
        name TEXT NOT NULL,phc TEXT NOT NULL,recovery TEXT NOT NULL,location TEXT NOT NULL,
        devices TEXT NOT NULL DEFAULT '{}',failures INTEGER DEFAULT 0, retry REAL DEFAULT 0)""")
    sql.execute("CREATE TABLE local_sessions_v1(h TEXT PRIMARY KEY, device TEXT NOT NULL, until REAL NOT NULL)")


def hasher():
    from argon2 import PasswordHasher,Type
    return PasswordHasher(time_cost=3,memory_cost=65536,parallelism=2,hash_len=32,salt_len=16,type=Type.ID)


def password(value,new=False):
    if not isinstance(value,str) or len(value)>1024:raise Problem(422,"PASSWORD","密码长度不符合要求")
    v=unicodedata.normalize("NFC",value)
    # Only new local credentials use the current policy. Legacy secrets remain valid.
    if new and (len(v) < 8 or not any(c.isupper() for c in v) or not any(c.islower() for c in v)):
        raise Problem(422,"PASSWORD","至少 8 个字符，包含大写和小写字母")
    return v


def check_password(a,value):
    from argon2.exceptions import VerificationError
    try:return hasher().verify(a["phc"],value)
    except VerificationError:return False


def deny():
    raise Problem(401,"AUTH","无法验证身份，请检查凭据或重新登录")


def configure(app,cfg,window):
    # Only the pinned local launcher can arrange this private host exchange.
    app.state.native=dict(root=cfg["state_dir"],window=window,port=cfg["port"],
                          nonce=secrets.token_urlsafe(40),expires=time.time()+300)
    return app.state.native["nonce"]


def native(request):
    cfg=getattr(request.app.state,"native",None)
    if not cfg or not secrets.compare_digest(request.headers.get("x-argo-native",""),cfg["nonce"]):
        return None
    return cfg


def renew_file(cfg):
    return cfg["root"]/"device-v1.dpapi"


def issue(sql,cfg,devices,remember=False,previous=None):
    from .r6_client import protect
    token=secrets.token_urlsafe(40)
    now=time.time()
    key=previous or uid()
    if remember:
        if not cfg:deny()
        end=devices[key]["until"] if previous else now+WEEK
        raw=secrets.token_urlsafe(48)
        try:
            blob=protect(canonical([key,raw,binding(sql)]).encode(),True)
            atomic_write(renew_file(cfg),blob,replace=True)
        except (RuntimeError,OSError):
            raise Problem(409,"DEVICE","无法保护设备凭据，请取消记住设备")
        devices[key]=dict(until=end,h=token_digest(raw),last=now)
    sql.execute("DELETE FROM local_sessions_v1 WHERE until<=?",(now,))
    sql.execute("INSERT INTO local_sessions_v1 VALUES(?,?,?)",(token_digest(token),key,now+TTL))
    sql.execute("UPDATE local_owner_v1 SET devices=?,failures=0,retry=0",(canonical(devices),))
    return dict(session=token,device=key,ttl=TTL)


def rotate(sql,cfg,devices):
    from .r6_client import protect
    try:
        key,raw,location=json.loads(protect(renew_file(cfg).read_bytes(),False))
        if location!=binding(sql) or key not in devices or not secrets.compare_digest(devices[key]["h"],token_digest(raw)):deny()
    except (ValueError,OSError,RuntimeError,TypeError,KeyError):
        deny()
    sql.execute("DELETE FROM local_sessions_v1 WHERE device=?",(key,))
    return issue(sql,cfg,devices,True,key)


@router.get("/state")
def state(request:Request):
    with request.app.state.ledger.connection() as sql:
        cfg=native(request)
        return dict(bound=bound(sql),native=bool(cfg),workspace64=getattr(request.app.state,"workspace64",None) if cfg else None,remembered=bool(cfg and renew_file(cfg).is_file()))


@router.post("/{action}")
def account(action:str,q:dict,request:Request):
    if request.headers.get("x-argo-account")!="v1" or request.headers.get("x-r6"):deny()
    if request.headers.get("content-type","").split(";")[0]!="application/json":deny()
    cfg=native(request)
    t=time.time()
    auth=request.headers.get("authorization","")
    with request.app.state.ledger.connection(write=True) as sql:
        if action=="create":
            if not cfg or t>cfg["expires"] or bound(sql):deny()
            row=sql.execute("SELECT * FROM principals WHERE kind='owner' AND state='active'").fetchone()
            if not row or not secrets.compare_digest(row["owner_token_digest"],request.app.state.bootstrap_digest):deny()
            name=q.get("name","").strip()
            if not 1<=len(name)<=60:raise Problem(422,"NAME","请输入账号名")
            secret=password(q.get("password"),True)
            recovery=secrets.token_urlsafe(32)
            create_tables(sql)
            sql.execute("INSERT INTO local_owner_v1(owner,name,phc,recovery,location) VALUES(?,?,?,?,?)",
                        (row["id"],name,hasher().hash(secret),token_digest(recovery),binding(sql)))
            result=issue(sql,cfg,{},q.get("remember") is True)
            return dict(result,recovery=recovery)
        if not bound(sql):deny()
        a=sql.execute("SELECT * FROM local_owner_v1").fetchone()
        devices={k:v for k,v in json.loads(a["devices"]).items() if v["until"]>t}
        if action=="resume":
            if not cfg or binding(sql)!=a["location"]:deny()
            return rotate(sql,cfg,devices)
        h=token_digest(auth[7:]) if auth.startswith("Bearer ") else ""
        if action not in ("login","recover"):
            if not session_owner(sql,h):deny()
            current=sql.execute("SELECT device FROM local_sessions_v1 WHERE h=?",(h,)).fetchone()[0]
            if action in ("logout","lock","revoke"):
                key=q.get("device") if action=="revoke" else current
                if key:
                    devices.pop(key,None)
                    sql.execute("UPDATE local_owner_v1 SET devices=?",(canonical(devices),))
                    if cfg and key==current:renew_file(cfg).unlink(missing_ok=True)
                sql.execute("DELETE FROM local_sessions_v1 WHERE device=?",(key,))
                return {"closed":key==current}
            if action=="active":
                sql.execute("UPDATE local_sessions_v1 SET until=? WHERE h=?",(t+TTL,h))
                return {"ttl":TTL}
            if action=="devices":
                ids={r[0] for r in sql.execute("SELECT device FROM local_sessions_v1 WHERE until>?",(t,))}
                return dict(name=a["name"],current=current,devices=[dict(id=k,remembered=k in devices,
                       until=devices.get(k,{}).get("until")) for k in sorted(ids|devices.keys())])
            if action!="change":deny()
        if a["retry"]>t:
            return JSONResponse({"message":"请稍后重试"},status_code=429)
        secret=password(q.get("password",""))
        valid=(secrets.compare_digest(a["recovery"],token_digest(str(q.get("recovery","")))) if action=="recover"
               else check_password(a,secret))
        if not valid or (action!="change" and q.get("name")!=a["name"]):
            sql.execute("UPDATE local_owner_v1 SET failures=failures+1,retry=?",(t+min(60,2**min(a["failures"],6)),))
            return JSONResponse({"message":"无法验证身份，请检查凭据或稍后重试"},status_code=401)
        recovery=None
        if action!="login" or a["location"]!=binding(sql):
            devices={}
            clear_restored(sql)
            if action!="login":
                secret=password(q.get("newPassword"),True)
                recovery=secrets.token_urlsafe(32)
                sql.execute("UPDATE local_owner_v1 SET recovery=?",(token_digest(recovery),))
        if action!="login" or hasher().check_needs_rehash(a["phc"]):
            sql.execute("UPDATE local_owner_v1 SET phc=?",(hasher().hash(secret),))
        sql.execute("UPDATE local_owner_v1 SET location=?",(binding(sql),))
        result=issue(sql,cfg,devices,q.get("remember") is True)
        return dict(result,recovery=recovery)
