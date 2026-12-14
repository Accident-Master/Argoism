"""Seed a new local F1/F3 exercise. Never write to an existing instance."""
import argparse
import base64
import json
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from argoism.api import create_app

SAMPLES = Path(__file__).resolve().parent


def prepare(destination):
    destination.mkdir(parents=True, exist_ok=False)
    with TestClient(create_app(destination)) as client:
        def post(path, **kwargs):
            response = client.post("/api/v1"+path,headers={"Idempotency-Key":str(uuid4())},**kwargs)
            response.raise_for_status()
            return response.json()

        def record(kind, **fields):
            return post("/mixed/records",json={"kind":kind,**fields})["id"]

        post("/spaces/init",json={"space_name":"F3 虚构访谈练习"})
        client.headers["Authorization"] = "Bearer "+(destination/"owner.token").read_text(encoding="ascii").strip()
        cda = SAMPLES.parent/"cda"
        upload = post("/uploads/stage",params={"access_tier":"A0","synthetic":"true"},
                      files={"file":("authority.csv",(cda/"authority.csv").read_bytes())})
        options = json.loads((cda/"authority.json").read_text(encoding="utf8"))
        panel = post("/datasets/import",json={**options,"file_token":upload["file_token"]})
        post("/sessions",json={"purpose":"城市政策落实情况研究",
             "bindings":[{k:panel[k] for k in ("dataset_id","snapshot_id")}]})
        for city in ["C01","C02"]:
            case = record("case",title=city+" 访谈",respondent=city+"-01",year=2022,policy="J1",
                          rights="虚构练习，无真实受访者",access_tier="A0",synthetic=True)
            text = (SAMPLES/(city+".txt")).read_text(encoding="utf8")
            signal = base64.b64encode((SAMPLES/(city+".wav")).read_bytes()).decode()
            source = None
            for stage in ["wav","draft","edited","redacted"]:
                source = record("material",case=case,stage=stage,source=source,note="虚构演示，音频为定位音",
                                content=signal if stage=="wav" else text)
            position = 0
            for i,line in enumerate(text.splitlines()):
                start = text.index(line,position)
                position = start+len(line)
                record("anchor",document=source,start=start,end=position,start_ms=i*2000,end_ms=i*2000+1900,quote=line)
            entity = record("city",city_id=city,name=city+" 市",aliases=[],since=2000,until=2030,event="stable")
            record("mapping",case=case,city=entity,alias=city)
        reply = client.get("/api/v1/mixed/records")
        reply.raise_for_status()
        state = reply.json()
        counts = {kind:sum(r["kind"]==kind for r in state["records"])
                  for kind in ["case","material","anchor","city","mapping","ballot","consensus","authorize","disclose"]}
        if counts!=dict(case=2,material=8,anchor=10,city=2,mapping=2,ballot=0,consensus=0,authorize=0,disclose=0):
            raise RuntimeError("Unexpected demo contents")
        return {"panels":len(state["panels"]),"masters":len(state["masters"]),**counts}


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--destination",type=Path,default=Path("instance-b5-demo"))
    args = parser.parse_args()
    if args.destination.exists():
        parser.error("Choose a new destination. Existing instances are never overwritten.")
    print(json.dumps(prepare(args.destination.resolve())))
