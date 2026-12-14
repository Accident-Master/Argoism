"""Frozen material versions, blind double coding and pre-consensus reliability."""
import base64
import binascii
from io import BytesIO
import wave

from argoism.access import session_for
from argoism.core import denied, digest, now
from argoism.datasets import authority_file, for_actor, register_object
from argoism.mixed_records import check
from argoism.storage import ObjectRef

STAGES = {"wav":None,"draft":"wav","edited":"draft","redacted":"edited"}


def content(ledger, store, document):
    body = document["body"]
    return for_actor(ledger,store.sql,store.actor).materialize_readonly(ObjectRef(body["sha256"],body["size"]))


def material(ledger, store, cmd, body):
    store.get(cmd.case,"case")
    if cmd.stage == "wav":
        check(not cmd.source,"录音不接受文本来源")
        try:
            raw = base64.b64decode(cmd.content,validate=True)
            with wave.open(BytesIO(raw),"rb") as stream:
                frames,rate = stream.getnframes(),stream.getframerate()
                width = stream.getnchannels()*stream.getsampwidth()
                check(rate>0 and 1<=frames<=rate*7200 and frames*width<=len(raw)<=16777216
                      and len(stream.readframes(frames))==frames*width,"录音不完整或过大")
                body["duration_ms"] = frames*1000//rate
                check(body["duration_ms"]>0,"录音过短")
        except (ValueError,binascii.Error,wave.Error,EOFError,OverflowError):
            check(False,"需要完整的 PCM WAV 录音")
    else:
        parent = store.get(cmd.source,"material")
        check(parent["body"]["stage"]==STAGES[cmd.stage] and parent["body"]["case"]==cmd.case,
              "须绑定同一案例的上一阶段版本")
        body["audio"] = cmd.source if cmd.stage=="draft" else parent["body"]["audio"]
        raw = cmd.content.encode("utf-8")
        check(len(raw)<=1048576 and cmd.content.strip() and "\x00" not in cmd.content,"需要有效 UTF-8 文本")
    obj = authority_file(store.actor,cmd.stage,for_actor(ledger,store.sql,store.actor).seal(raw))
    register_object(store.sql,store.actor,obj)
    del body["content"]
    body.update(sha256=obj.sha256,size=len(raw),object_id=obj.object_id)
    return store.append(cmd.kind,body,cmd.case+":"+cmd.stage,cmd.previous)


def anchor(ledger, store, cmd, body):
    doc = store.get(cmd.document,"material")
    check(doc["body"]["stage"]!="wav","请选定稿件")
    text = content(ledger,store,doc).decode()
    audio = store.get(doc["body"]["audio"],"material")
    check(cmd.start < cmd.end <= len(text) and text[cmd.start:cmd.end]==cmd.quote and cmd.quote.strip(),
          "文字范围越界或引文不匹配")
    check(cmd.start_ms < cmd.end_ms <= audio["body"]["duration_ms"],"时间范围超出录音")
    body.update(case=doc["body"]["case"],audio=audio["id"],document_hash=doc["body"]["sha256"])
    prior = store.get(cmd.previous,"anchor") if cmd.previous else None
    if prior:
        check(prior["body"]["case"]==body["case"] and cmd.reason,"跨版本重新定位须同案且写明理由")
    return store.append(cmd.kind,body,prior and prior["stream"],cmd.previous)


def assignments(store, cmd, body, *, team=False):
    book = store.get(cmd.book,"book")
    session_for(store.sql,store.actor,cmd.session)
    check(cmd.code in book["body"]["codes"] and len(set(cmd.coders))==2,"请选择手册代码和两名不同编码者")
    from argoism.team import task_for
    members = set()
    for principal in cmd.coders:
        assigned = task_for(store.sql,principal)
        if team:
            if not assigned or not store.sql.execute("""SELECT 1 FROM members WHERE id=?
                    AND role IN ('assistant','researcher')""",(assigned["member_id"],)).fetchone():
                raise denied()
        if assigned:
            check(assigned["kind"]=="human" and assigned["member_id"] not in members,"须分配给两位独立成员")
            members.add(assigned["member_id"])
        if not store.sql.execute("""SELECT 1 FROM delegations WHERE principal_id=? AND session_id=?
          AND delegator_id=? AND revoked_at IS NULL AND expires_at>?""",
          (principal,cmd.session,store.owner,now())).fetchone():
            raise denied(404)
    seen, docs = set(), {}
    for identifier in cmd.anchors:
        item = store.get(identifier,"anchor")
        a = item["body"]
        check(store.current(item) and docs.setdefault(a["case"],a["document"])==a["document"],
              "同一案例请使用同一稿件的当前锚点")
        position = (a["document"],a["start"],a["end"])
        check(position not in seen,"编码单元重复")
        seen.add(position)
    previous = store.get(cmd.previous,"round") if cmd.previous else None
    return store.append(cmd.kind,body,previous and previous["stream"],cmd.previous)


def task(store, identifier):
    r = store.get(identifier,"round")
    body = r["body"]
    if store.actor.kind != "delegate" or store.actor.id not in body["coders"] or body["session"]!=store.actor.session_id:
        raise denied(404)
    return {"round":identifier,"code":body["code"],"definition":store.get(body["book"],"book")["body"]["codes"][body["code"]],
            "units":[{"anchor":i,"quote":store.get(i,"anchor")["body"]["quote"]} for i in body["anchors"]],
            "submitted":bool(store.latest("ballot",identifier+":"+store.actor.id))}


def ballot(store, cmd, body):
    items = task(store,cmd.round)
    check(store.current(store.get(cmd.round,"round")),"编码轮次已更新")
    units = {i["anchor"] for i in items["units"]}
    check(set(cmd.votes)<=units,"编码不属于本轮")
    for key in units:
        body["votes"].setdefault(key,dict(value="missing",boundary=True,note=""))
    return store.append(cmd.kind,body,cmd.round+":"+store.actor.id)


def reliability(pairs):
    counts = {"yes/yes":0,"yes/no":0,"no/yes":0,"no/no":0}
    excluded = {}
    for identifier,(a,b) in pairs.items():
        if not a["boundary"] or not b["boundary"]:
            excluded[identifier] = "boundary"
        elif "missing" in (a["value"],b["value"]):
            excluded[identifier] = "missing"
        else:
            counts[a["value"]+"/"+b["value"]] += 1
    yy,yn,ny,nn = counts.values()
    n = sum(counts.values())
    result = dict(total=len(pairs),comparable=n,ratings=2*n,excluded=excluded,counts=counts,
                  agreement=None,chance=None,kappa=None,alpha=None,reason=None)
    if not n:
        return {**result,"reason":"无可比单元"}
    agree = (yy+nn)/n
    chance = ((yy+yn)*(yy+ny)+(nn+ny)*(nn+yn))/(n*n)
    positive = 2*yy+yn+ny
    # Nominal expected disagreement without replacement from the pooled ratings.
    expected = 2*positive*(2*n-positive)/(2*n*(2*n-1))
    result.update(agreement=agree,chance=chance,expected_disagreement=expected)
    if not expected:
        return {**result,"reason":"无变异"}
    return {**result,"kappa":(agree-chance)/(1-chance),"alpha":1-(yn+ny)/n/expected}


def compare(store, identifier):
    r = store.get(identifier,"round")["body"]
    ballots = [store.latest("ballot",identifier+":"+who) for who in r["coders"]]
    if not all(ballots):
        return {"complete":False,"submitted":sum(bool(x) for x in ballots)}
    pairs = {key:[x["body"]["votes"][key] for x in ballots] for key in r["anchors"]}
    return {"complete":True,"ballots":[x["id"] for x in ballots],"pairs":pairs,"metrics":reliability(pairs)}


def consensus(store, cmd, body):
    result = compare(store,cmd.round)
    check(result["complete"] and set(cmd.choices)==set(result["pairs"]),"需两人独立提交并逐项裁决")
    for key in result["metrics"]["excluded"]:
        check(cmd.choices[key]=="missing","未编码或边界不一致的单元须保留未知，请另开一轮重编")
    body.update(ballots=result["ballots"],reliability=result["metrics"],comparison_hash=digest(result))
    return store.append(cmd.kind,body,cmd.round,cmd.previous)
