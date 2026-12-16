"""Versioned A0 references and closed, data-only extension packages."""
import base64
import re

from argoism.core import digest, sha
from argoism.mixed_records import unpack
from argoism.study_service import require, append

PLAN, EVENT, RESULT, ASSET, ADDON = ["v1_h_"+k for k in ("plan","event","result","asset","addon")]
FORMATS = {"访谈":"text/plain","理论":"text/plain","文献":"text/plain","代码":"text/plain",
           "论文":"application/pdf","图像":"image/png image/jpeg image/webp","录音":"audio/mpeg audio/wav audio/ogg",
           "视频":"video/mp4 video/webm","文本":"text/plain","成果":"text/plain"}
LEAN = dict(id="economics.lean",version="1.0.0",api=2,name="Lean 4 · 经济学证明",dependencies={"lean":"4.19.0"},
            permissions=["constraints.read"],tool="prove",input="constraints",output="certificate",evidence="sha256",view="proof")


def heads(s,kind):
    return [unpack(r) for r in s.sql.execute("""SELECT * FROM mixed_records r WHERE owner_id=? AND kind=?
        AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=r.id)
        ORDER BY created_at DESC""",(s.owner,kind))]


def catalog(s):
    items=[dict(id=r["id"],stream=r["stream"],version=r["version"],date=r["created_at"],
                **{k:v for k,v in r["body"].items() if k!="content"}) for r in s.history(ASSET)]
    for r in s.history("material"):
        b=r["body"]
        items.append(dict(id=r["id"],stream=r["stream"],version=r["version"],date=r["created_at"],
            title=b["note"],type="质性资料",origin=b["stage"],hash=r["fingerprint"]))
    for r in s.history("v1_project"):
        spec=r["body"]["spec"]
        items.append(dict(id=r["id"],stream=r["stream"],version=r["version"],date=r["created_at"],
            title=spec["config"]["title"],type="项目",origin=spec["binding"]["snapshot"],hash=r["fingerprint"]))
    for d in s.sql.execute("""SELECT d.name,d.id AS stream,a.id,a.version,a.manifest_hash FROM datasets d
            JOIN dataset_snapshots a ON d.id=a.dataset_id WHERE d.owner_id=? ORDER BY a.version""",(s.owner,)):
        items.append(dict(id=d["id"],stream=d["stream"],version=d["version"],title=d["name"],type="数据表",
                          hash=d["manifest_hash"],origin="数据治理"))
    return items[::-1]


def register(s,d,run=None):
    kind=d["type"]
    mime=d["mime"]
    require(kind in FORMATS and (run or kind!="成果") and mime in FORMATS[kind].split(),"不支持该格式")
    require(d.get("a0") is True and 0<len(d["title"].strip())<=160 and 0<len(d["origin"].strip())<=500,"仅限 A0，需名称与来源")
    raw=base64.b64decode(d["content"],validate=True)
    require(0<len(raw)<=6_000_000,"原件须为 1 字节至 6 MB")
    if mime=="text/plain":
        raw.decode("utf8")
    old=s.get(d["previous"],ASSET) if d.get("previous") else None
    if old:
        require(old["body"]["type"]==kind,"修订不能改变类型")
    parent=d.get("derived")
    if parent:
        s.get(parent,ASSET)
    body=dict(type=kind,title=d["title"],origin=d["origin"],mime=mime,content=d["content"],size=len(raw),hash=sha(raw),
              collection=str(d.get("collection",""))[:100],derived=parent,run=run,compute=d.get("compute") is True)
    return s.append(ASSET,body,old and old["stream"],old and old["id"])


def package(m):
    require(set(m)==set(LEAN) and m["api"]==2 and m["dependencies"]=={"metrics":"1"},"接口或依赖不兼容")
    require(re.fullmatch("[a-z][a-z0-9.-]{2,63}",m["id"]) and m["id"]!=LEAN["id"]
            and re.fullmatch(r"\d{1,5}\.\d{1,5}\.\d{1,5}",m["version"]) and 0<len(m["name"].strip())<=60,"插件标识无效")
    from argoism.harness_metric import validate
    validate(m["tool"])
    require(m["permissions"]==["scores.read"]
            and m["input"]=="scores" and m["output"]=="metrics" and m["view"] in ("table","bars")
            and m["evidence"]=="sha256","拒绝未声明能力，仅支持只读分数统计")
    return m


def addons(s):
    table={LEAN["id"]:dict(manifest=LEAN,enabled=True,removed=False)}
    for r in heads(s,ADDON):
        table[r["stream"]]=r["body"]
    return table


def change(s,d):
    key=d["id"]
    current=addons(s).get(key)
    require(d.get("expected")==digest(current),"扩展版本已变化")
    action=d["action"]
    versions=[r["body"]["manifest"] for r in s.history(ADDON) if r["stream"]==key]
    if action=="install":
        m=package(d["manifest"])
        require(m["id"]==key and all(p==m or p["version"]!=m["version"] for p in versions),"同版内容冲突")
    else:
        require(current and action in ("enable","disable","remove","rollback"),"操作无效")
        m=current["manifest"]
        if action=="rollback":
            m=next((p for p in versions[::-1] if p!=m),None)
            require(m,"没有更早的版本")
    return append(s,ADDON,key,dict(manifest=m,enabled=action in ("enable","install","rollback"),removed=action=="remove"))
