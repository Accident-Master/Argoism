"""Run only after the locked frontend and native builds from a clean checkout."""
from pathlib import Path
import hashlib,json,os,shutil,subprocess,sys
from argoism.desktop64 import environment

def git(*args):
    return subprocess.check_output(["git",*args],encoding="utf8").strip()
if git("status","--porcelain"):
    sys.exit("Commit sources before packaging")
dest=Path(sys.argv[1]).resolve()
dest.mkdir(exist_ok=False)
files=git("ls-files","argoism","frontend/package-lock.json","desktop_host/webview2.lock.json",
          "frontend/brand/derived/argoism.ico","pyproject.toml","LICENSE*","uv.lock").splitlines()
for root in ("desktop_host/bin","frontend/dist"):
    files.extend(str(p) for p in Path(root).rglob("*") if p.is_file())
for name in files+["scripts/Desktop.ps1"]:
    target=dest/("Desktop.ps1" if name=="scripts/Desktop.ps1" else name)
    target.parent.mkdir(exist_ok=True,parents=True)
    shutil.copyfile(name,target)
(dest/"Argoism.cmd").write_text('@echo off\ncd /d "%~dp0"\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Desktop.ps1" %*\nif errorlevel 1 pause\n',encoding="ascii")
manifest=dict(version="R6.4-R1",commit=git("rev-parse","HEAD"),runtime=str(Path(sys.executable).parents[2]),
              identity=str(Path(__import__("argon2").__file__).parents[1]),renderer=os.environ["ARGO_RENDER_PY"],
              stata=os.environ["ARGOISM_STATA"],dependencies=environment(),
              files={p.relative_to(dest).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
                     for p in sorted(dest.rglob("*")) if p.is_file()})
raw=json.dumps(manifest,ensure_ascii=False,indent=2).encode()
(dest/"build.json").write_bytes(raw)
print(manifest["commit"],len(manifest["files"]),hashlib.sha256(raw).hexdigest())
