"""Install only the locked Windows dependency set. No lifecycle scripts."""
import base64,hashlib,json,sys,tarfile,urllib.request
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
cache=Path(sys.argv[1])
cache.mkdir(exist_ok=True)
def install(item):
    key,p=item
    if not key or "win32" not in p.get("os",["win32"]) or "x64" not in p.get("cpu",["x64"]):return
    name=key.split("node_modules/")[1]
    blob=cache/(name.replace("/","-")+"-"+p["version"]+".tgz")
    if not blob.exists():
        url="https://registry.npmjs.org/"+name+"/-/"+p["resolved"].split("/")[-1]
        blob.write_bytes(urllib.request.urlopen(url,timeout=24).read())
    assert "sha512-"+base64.b64encode(hashlib.sha512(blob.read_bytes()).digest()).decode()==p["integrity"]
    folder=Path("frontend",key)
    folder.mkdir(parents=True,exist_ok=True)
    with tarfile.open(blob) as archive:
        for m in archive:
            if not m.isfile():continue
            assert m.name.startswith("package/")
            m.name=m.name[8:]
            archive.extract(m,folder,filter="data")
    print(name,p["version"],"verified")
with ThreadPoolExecutor(5) as pool:
    list(pool.map(install,json.loads(Path("frontend/package-lock.json").read_bytes())["packages"].items()))
