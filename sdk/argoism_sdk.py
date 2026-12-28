"""Copy this single file to build a v2 metric outside Argoism. No dependencies."""
import json
from pathlib import Path


def build(path, *, identifier, title, version="1.0.0", operation="median", view="bars"):
    if not isinstance(operation,(str,list)) or view not in ("table","bars"):
        raise ValueError("Unsupported metrics v1 request")
    manifest=dict(api=2,id=identifier,name=title,version=version,dependencies={"metrics":"1"},
                  permissions=["scores.read"],tool=operation,input="scores",output="metrics",
                  evidence="sha256",view=view)
    Path(path).write_text(json.dumps(manifest,ensure_ascii=False,indent=2),"utf8")
    return manifest


if __name__=="__main__":
    build("median.argo.json",identifier="lab.median",title="目标中位数")
    build("skew.argo.json",identifier="lab.skew",title="极值中点与中位数之差",
          operation=["min","max","midpoint","median","subtract"])
