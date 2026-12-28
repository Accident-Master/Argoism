"""SDK 3. Manifests are data. Even third party adapters and runtime providers run in a new lowbox."""
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from argoism import research_asset_twfe as asset_twfe, research_box, research_panel as panel, stata
from argoism.core import canonical, digest, sha, Problem
from argoism.study_job import proof_lock, lean_path
from argoism.study_service import require

HERE = Path(__file__).parent
PROOF = HERE/"Residual.lean"
KNOWN_THEOREMS = {
    "Residual.uniqueSlope": {
        "file": "argoism/Residual.lean",
        "axioms": ["propext", "Classical.choice", "Quot.sound"],
        "field": "common denominator rational vectors",
        "assumption": "residual xx > 0",
        "claim": "unique minimum of scalar RSS at xy/xx",
    }
}
OPERATIONS = ["prepare","validate","execute","query","cancel","collect","replay"]
PERMISSIONS = ["projection.read","result.write"]
DEFAULTS = {k: dict(api=3, name=k, version="1.0", engine=k, permissions=PERMISSIONS,
                    dependencies=deps, capabilities=OPERATIONS) for k,deps in
            [("Python",["CPython","numpy","scipy"]),("Stata",["Stata 18 BYOL"])]}
FORBIDDEN_HOOK_KEYS = {"hooks","scripts","postinstall","preinstall","install","exec","command","shell"}
BLOCKED_DEPENDENCIES = {"pip","pip3","npm","npx","yarn","pnpm","conda","mamba","uv","curl","wget","apt","brew"}
BLOCKED_EXECUTABLES = {"cmd","powershell","pwsh","wscript","cscript","mshta","rundll32","regsvr32","certutil",
                       "bitsadmin","schtasks","sc","net","net1","icacls","takeown","wmic","bash","sh","zsh",
                       "pythonw","pip","pip3","npm","npx","curl","wget"}
RUNTIME_KEYS = {"executable","executable_env","executable_name","probe_args","probe_pattern","program_filename",
                "args","output_mode","output_file","writable_work","preamble","postamble","watch_files"}


def reject_hooks(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            require(str(k).lower() not in FORBIDDEN_HOOK_KEYS, f"安全拒绝：禁止包含钩子或可执行字段 {k}")
            reject_hooks(v)
    elif isinstance(obj, list):
        for item in obj:
            reject_hooks(item)


def _safe_filename(name):
    return (isinstance(name, str) and bool(re.fullmatch(r"[A-Za-z0-9._-]{1,64}", name))
            and ".." not in name and name not in ("input.csv", "job.do", "job.log", "report.txt", "keys.csv"))


def _validate_executable_path(raw_path):
    p = Path(raw_path)
    require(p.is_absolute() and p.is_file(), "独立运行提供者可执行文件不存在")
    if os.name == "nt":
        require(p.suffix.casefold() == ".exe", "仅允许独立可执行程序 (.exe)")
    require(os.access(p, os.X_OK), "独立运行提供者不可执行")
    require(p.stem.casefold() not in BLOCKED_EXECUTABLES, "禁止登记系统壳程序或包管理器作为运行提供者")
    resolved = p.resolve()
    require(not any(part.startswith("argo-v3-") for part in resolved.parts), "禁止从临时任务沙箱目录加载运行程序")
    return resolved


def _validate_runtime_spec(manifest):
    engine = manifest.get("engine")
    require(isinstance(engine, str) and engine not in DEFAULTS and re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]{1,63}", engine),
            "独立运行提供者引擎标识无效")
    require("adapter" not in manifest, "独立运行提供者不得混用 Python adapter 字段")
    spec = manifest.get("runtime")
    require(isinstance(spec, dict) and not (set(spec) - RUNTIME_KEYS), "运行提供者配置字段无效")
    has_locator = any(spec.get(k) for k in ("executable", "executable_env", "executable_name"))
    require(has_locator, "运行提供者须声明本地可执行文件定位方式")
    if spec.get("executable") is not None:
        p = Path(spec["executable"])
        require(isinstance(spec["executable"], str) and p.is_absolute()
                and p.stem.casefold() not in BLOCKED_EXECUTABLES
                and (os.name != "nt" or p.suffix.casefold() == ".exe"), "运行提供者路径声明无效或被安全策略阻止")
    if spec.get("executable_env") is not None:
        require(isinstance(spec["executable_env"], str)
                and re.fullmatch(r"ARGOISM_[A-Z0-9_]{1,40}", spec["executable_env"]), "环境变量前缀须为 ARGOISM_")
    if spec.get("executable_name") is not None:
        ename = spec["executable_name"]
        require(isinstance(ename, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", ename)
                and Path(ename).stem.casefold() not in BLOCKED_EXECUTABLES, "可执行文件名无效或受限")
    pargs = spec.get("probe_args", ["--version"])
    require(isinstance(pargs, list) and 1 <= len(pargs) <= 4
            and all(isinstance(a, str) and re.fullmatch(r"[A-Za-z0-9._=-]{1,32}", a) for a in pargs), "探测参数无效")
    if spec.get("probe_pattern") is not None:
        require(isinstance(spec["probe_pattern"], str) and len(spec["probe_pattern"]) <= 128, "探测模式无效")
    require(_safe_filename(spec.get("program_filename")), "程序文件名无效")
    args = spec.get("args")
    require(isinstance(args, list) and 1 <= len(args) <= 8 and all(
        isinstance(a, str) and 0 < len(a) <= 128 and not any(c in a for c in ";|&<>`$\0")
        and (".." not in a or a == "{program}" or a == "../" + spec["program_filename"])
        for a in args), "启动参数模板无效")
    mode = spec.get("output_mode", "stdout_json")
    require(mode in ("stdout_json", "file_json"), "结果收集模式无效")
    if mode == "file_json":
        require(_safe_filename(spec.get("output_file")), "结果输出文件名无效")
    if spec.get("watch_files") is not None:
        wf = spec["watch_files"]
        require(isinstance(wf, list) and len(wf) <= 20
                and all(isinstance(f, str) and re.fullmatch(r"[A-Za-z0-9._/-]{1,80}", f) and ".." not in f for f in wf),
                "监视文件列表无效")
    for k in ("preamble", "postamble"):
        if spec.get(k) is not None:
            require(isinstance(spec[k], str) and len(spec[k]) <= 8000 and "\0" not in spec[k], "包装代码无效")


def validate(manifest):
    require(isinstance(manifest, dict), "插件清单须为 JSON 对象")
    reject_hooks(manifest)
    require(manifest.get("api")==3, "不支持此插件协议")
    require(manifest.get("permissions")==PERMISSIONS and manifest.get("capabilities")==OPERATIONS, "能力或权限不匹配")
    require(isinstance(manifest.get("name"), str) and re.fullmatch(r"[\w.-]{1,64}", manifest["name"])
            and isinstance(manifest.get("version"), str) and manifest["version"].strip(), "插件名称或版本无效")
    deps = manifest.get("dependencies")
    require(isinstance(deps, list) and len(deps) > 0 and all(
        isinstance(d, str) and d.strip() and d.strip().lower() not in BLOCKED_DEPENDENCIES for d in deps),
        "插件依赖未锁定")
    if manifest in DEFAULTS.values():
        return
    if manifest.get("kind") == "runtime":
        require(manifest["name"] not in DEFAULTS, "不得覆盖内置运行环境名称")
        _validate_runtime_spec(manifest)
        return
    require(manifest.get("engine")=="Python" and deps==DEFAULTS["Python"]["dependencies"]
            and isinstance(manifest.get("adapter"),str) and manifest["name"] not in DEFAULTS
            and 0<len(manifest["adapter"])<=32000, "适配程序无效")


def configured_providers(ledger):
    path_file = ledger.root / "runtime-providers.json"
    if not path_file.is_file():
        return {}
    try:
        data = json.loads(path_file.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def path(ledger, engine_or_manifest):
    if isinstance(engine_or_manifest, dict):
        engine = engine_or_manifest["engine"]
        if engine in DEFAULTS:
            return path(ledger, engine)
        spec = engine_or_manifest.get("runtime", {})
        override = configured_providers(ledger).get(engine)
        candidates = []
        if override:
            candidates.append(override)
        if spec.get("executable"):
            candidates.append(spec["executable"])
        if spec.get("executable_env") and os.getenv(spec["executable_env"]):
            candidates.append(os.getenv(spec["executable_env"]))
        if spec.get("executable_name"):
            found = shutil.which(spec["executable_name"])
            if found:
                candidates.append(found)
        for cand in candidates:
            try:
                return _validate_executable_path(cand)
            except Problem:
                continue
        raise Problem(409, "RUNTIME_NOT_FOUND", f"未探测到独立运行提供者 {engine}")
    engine = engine_or_manifest
    if engine=="Stata":
        return stata.find_stata(ledger)[0]
    root = os.getenv("ARGOISM_SCIENCE")
    require(root and (Path(root)/"python.exe").is_file(), "未配置独立科学环境")
    return (Path(root)/"python.exe").resolve()


@lru_cache(maxsize=16000)
def fingerprint(file,mtime,size):
    return stata.file_sha256(file)


def environment(ledger,manifest):
    validate(manifest)
    require(os.name=="nt","需要 Windows AppContainer")
    import win32job
    exe = path(ledger, manifest)
    if manifest["engine"] == "Python":
        files = [f for f in exe.parent.rglob("*") if f.is_file() and f.suffix.lower() in
                 (".exe",".py",".dll",".pyd",".zip",".pth",".pyc")]
    elif manifest["engine"] == "Stata":
        files = [exe]
    else:
        files = [exe]
        for rel in manifest.get("runtime", {}).get("watch_files", []):
            candidate = (exe.parent / rel).resolve()
            if candidate.is_file() and candidate.is_relative_to(exe.parent.resolve()):
                files.append(candidate)
    lock = {}
    for f in files:
        st = f.stat()
        rel = f.name if f == exe else f.relative_to(exe.parent).as_posix()
        lock[rel] = fingerprint(f,st.st_mtime_ns,st.st_size)
    return dict(plugin=digest(manifest),engine=manifest["engine"],binary=lock[exe.name],tree=digest(lock),
                files=len(files),isolation="AppContainer/0 capabilities",processes=1,memoryMiB=1536,outputBytes=1048576)


def probe(ledger, manifest):
    validate(manifest)
    exe = path(ledger, manifest)
    env = environment(ledger, manifest)
    if manifest["engine"] == "Stata":
        st = stata.detect(ledger)
        return dict(status="ready",engine="Stata",name=manifest["name"],version=manifest["version"],
                    executable_name=exe.name,binary_sha256=env["binary"],environment=env,
                    probe_output=f"Stata/{st['edition']} {st['version']}",isolation=env["isolation"])
    if manifest["engine"] == "Python":
        args = ["-I","-B","-c","import sys,numpy,scipy,json;print(json.dumps({'python':sys.version.split()[0],'numpy':numpy.__version__,'scipy':scipy.__version__}))"]
    else:
        args = list(manifest["runtime"].get("probe_args", ["--version"]))
    with tempfile.TemporaryDirectory(prefix="argo-probe-") as tmp:
        root = Path(tmp).resolve()
        work = root / "work"
        work.mkdir()
        rdir = exe.parent if manifest["engine"] == "Python" else None
        rc, out = research_box.execute(exe, args, work, 15, lambda: "running", projection=root, runtime_dir=rdir)
        require(rc == 0, f"运行提供者探测失败 (exit={rc}): {out[:160]}")
        pat = manifest.get("runtime", {}).get("probe_pattern")
        if pat:
            require(bool(re.search(pat, out)), "探测输出不符合预期版本模式")
    return dict(status="ready",engine=manifest["engine"],name=manifest["name"],version=manifest["version"],
                executable_name=exe.name,binary_sha256=env["binary"],environment=env,
                probe_output=out.strip()[:300],isolation=env["isolation"])


def probe_builtins(ledger):
    report = {}
    try:
        st = stata.detect(ledger)
        env = environment(ledger, DEFAULTS["Stata"])
        report["Stata"] = dict(status="ready", name="Stata", engine="Stata", version=f"{st['version']} {st['edition']}",
                               source=st["source"], executable=st["executable_name"], binary_sha256=st["binary_sha256"],
                               isolation=env["isolation"], scope="可执行版本化 do-file 与面板固定效应回归；不捆绑 Stata 本体")
    except Exception as e:
        report["Stata"] = dict(status="unavailable", name="Stata", engine="Stata", error=str(e)[:180],
                               scope="需本机已许可 Stata 18")
    try:
        py = probe(ledger, DEFAULTS["Python"])
        info = json.loads(py["probe_output"])
        report["Python"] = dict(status="ready", name="Python", engine="Python",
                                version=f"{info['python']} (numpy {info['numpy']}, scipy {info['scipy']})",
                                executable=py["executable_name"], binary_sha256=py["binary_sha256"],
                                files=py["environment"]["files"], isolation=py["isolation"],
                                scope="独立科学 Python 沙箱计算与第三方纯数据适配器，无宿主读写与网络")
    except Exception as e:
        report["Python"] = dict(status="unavailable", name="Python", engine="Python", error=str(e)[:180],
                                scope="需独立科学计算环境 ARGOISM_SCIENCE")
    try:
        v = verifier()
        ver = subprocess.check_output([lean_path(), "--version"], text=True, timeout=10).strip().splitlines()[0]
        report["Lean"] = dict(status="ready", name="Lean 4", engine="Lean", version=ver,
                              theorem=v["theorem"], field=v["field"], assumption=v["assumption"],
                              claim=v["claim"], source_sha256=v["source"],
                              axioms=["propext","Classical.choice","Quot.sound"],
                              scope="仅核验有理向量残差最小二乘唯一斜率与 SDK 2 有限选择命题；不证明 FWL 或因果识别")
    except Exception as e:
        report["Lean"] = dict(status="unavailable", name="Lean 4", engine="Lean", error=str(e)[:180],
                              scope="需 Lean 4.19.0 工具链")
    return report


def theorem_library_info(theorem="Residual.uniqueSlope"):
    meta = KNOWN_THEOREMS[theorem]
    return dict(
        theorem=theorem,
        source_file=meta["file"],
        source_sha256=sha(PROOF.read_bytes()),
        axioms=list(meta["axioms"]),
        library_scope="仅定理库命题定义与有限残差代数引理；不保证具体数据、模型规格或因果识别成立",
    )


def verifier():
    lock = proof_lock()
    meta = KNOWN_THEOREMS["Residual.uniqueSlope"]
    return dict(api=3,name="Lean.Residual",version="1.0",source=sha(PROOF.read_bytes()),
                theorem="Residual.uniqueSlope",field=meta["field"],
                assumption=meta["assumption"],claim=meta["claim"],
                dependencies={k:v for k,v in lock.items() if k not in ("scope","source")})


def prove(lock,binding):
    require(lock==verifier(),"证明依赖过期")
    with tempfile.TemporaryDirectory() as d:
        f = Path(d)/PROOF.name
        f.write_bytes(PROOF.read_bytes())
        r = subprocess.run([lean_path(),f.name],cwd=d,capture_output=True,timeout=45)
        output = r.stdout.decode("utf8").strip()
        require(not r.returncode and not r.stderr and output==
                "'Residual.uniqueSlope' depends on axioms: [propext, Classical.choice, Quot.sound]",
                "Lean 未给出预期公理集合")
        return dict(lock=lock,checked=output,binding=binding,exit=r.returncode,source=f.read_text("utf8"))


def _redact_nested_keys(raw_out):
    """Strip sensitive array fields such as valid_keys/valid_rows/rows/keys from raw runner text."""
    text = raw_out or ""
    for key in ("valid_keys", "valid_rows", "rows", "keys"):
        pat = f'"{key}"'
        idx = 0
        while True:
            pos = text.find(pat, idx)
            if pos < 0:
                break
            j = pos + len(pat)
            while j < len(text) and text[j] in " \t\r\n:":
                j += 1
            if j < len(text) and text[j] == "[":
                depth, in_str, esc = 0, False, False
                k = j
                while k < len(text):
                    ch = text[k]
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = not in_str
                    elif not in_str:
                        if ch == "[":
                            depth += 1
                        elif ch == "]":
                            depth -= 1
                            if depth == 0:
                                k += 1
                                break
                    k += 1
                text = text[:pos] + f'"{key}":"[redacted]"' + text[k:]
                idx = pos + len(key) + 15
            else:
                idx = j
    return text


def _safe_python_log(payload=None, raw_out="", rc=0):
    """Build concise sanitized log line without leaking valid_keys, valid_rows, keys, or per-row CSV data."""
    if rc == 0 and isinstance(payload, dict):
        safe = {k: payload[k] for k in (
            "template", "estimator_id", "estimator_version", "outcome", "exposure",
            "key_fields", "raw_rows", "filtered_rows", "valid_obs", "dropped_missing_rows",
            "per_column_missing", "distinct_exposure", "total_combinations",
            "equal_x_pairs", "pairs", "diagnostic", "sample_sha256", "spec_digest",
            "N", "G", "df", "within_r2",
        ) if k in payload}
        return "AR3_PY_SUMMARY " + canonical(safe)
    try:
        parsed = json.loads(raw_out) if (raw_out or "").strip().startswith("{") else None
    except Exception:
        parsed = None
    if isinstance(parsed, dict):
        for k in ("valid_keys", "valid_rows", "rows", "keys"):
            if k in parsed:
                parsed[k] = "[redacted]"
        return ("AR3_PY_ERR " + canonical(parsed))[:4000]
    cleaned = _redact_nested_keys(raw_out)
    # Also redact raw CSV header/data dumps if printed verbatim to stdout/stderr
    lines = [ln for ln in cleaned.splitlines() if not re.match(r"^[A-Za-z0-9_]+(?:,[A-Za-z0-9_.\-]+){2,}$", ln.strip())]
    return ("\n".join(lines) if lines else "[redacted-empty-error-log]")[:4000]


def read_product(file):
    require(file.is_file() and not file.is_symlink() and file.resolve().parent==file.parent
            and file.stat().st_size<=1048576,"产物缺失、重定向或超限")
    return file.read_text("utf-8-sig",errors="replace")


def prepare(manifest,source):
    validate(manifest)
    require(isinstance(source,str) and 0<len(source)<=64000 and "\0" not in source,"程序无效")
    if "adapter" in manifest:
        require(manifest["engine"]=="Python","SDK 3 外部适配器需使用独立 Python 环境")
        return "PROGRAM = "+repr(source)+"\n"+manifest["adapter"]
    if manifest.get("kind") == "runtime":
        spec = manifest["runtime"]
        return (spec.get("preamble") or "") + source + (spec.get("postamble") or "")
    return source


def execute(ledger,job,raw,control):
    start = time.monotonic()
    m = job["manifest"]
    engine = m["engine"]
    script = prepare(m,job["source"])
    require(environment(ledger,m)==job["environment"] and sha(raw)==job["input"],"环境或快照漂移")
    result = dict(program=sha(script.encode()),input=job["input"],environment=job["environment"],
                  verified=False,success=False)
    with tempfile.TemporaryDirectory(prefix="argo-v3-") as tmp:
        root = Path(tmp).resolve()
        work = root/"work"
        work.mkdir()
        (root/"input.csv").write_bytes(raw)
        if job.get("upstream"):
            # Read-only sibling of input.csv, never a host path supplied by an agent.
            (root/"dependencies.json").write_bytes(canonical(job["upstream"]).encode("utf-8"))
        py = engine=="Python"
        st = engine=="Stata"
        custom_rt = m.get("kind") == "runtime"
        if py:
            (root/"analysis.py").write_bytes(script.encode())
            args = ["-I","-B","-X","utf8","../analysis.py"]
            writable = None
        elif st:
            args = ["/e","do","job.do"]
            (root/"analysis.do").write_bytes(script.encode())
            (work/"job.do").write_text("""clear all
set more off
capture noisily do "../analysis.do"
local rc = _rc
display "AR3_FINISH " c(stata_version) " " `rc'
exit, clear
""","utf8")
            writable = work
        elif custom_rt:
            spec = m["runtime"]
            (root/spec["program_filename"]).write_bytes(script.encode("utf-8"))
            args = [a.replace("{program}", "../"+spec["program_filename"]).replace("{input}", "../input.csv")
                    for a in spec["args"]]
            writable = work if spec.get("writable_work") else None
        else:
            raise Problem(422, "UNSUPPORTED_ENGINE", "未知运行提供者")
        try:
            exe_path = path(ledger,m)
            rdir = exe_path.parent if py else None
            rc, out = research_box.execute(exe_path,args,work,job["seconds"],control,
                                            writable=writable,projection=root,runtime_dir=rdir)
            result.update(exit=rc)
            if py:
                if rc:
                    result["log"] = _safe_python_log(None, out, rc)
                    result["diagnosis"] = "Python · "+(re.search(r"(\w+Error):",out) or ["异常"])[0]
                    return result
                payload = json.loads(out)
                canonical(payload)
                result["log"] = _safe_python_log(payload, out, rc)
                if job.get("asset_twfe"):
                    payload = asset_twfe.parse_python_payload(payload, job["entity_map"])
                elif job["pilot"] and payload.get("keys"):
                    payload.update(panel.keys(payload["keys"]))
            elif st:
                log = read_product(work/"job.log").split(". do job.do")
                require(len(log)>1,"缺少批处理记录")
                result["log"] = log = log[-1]
                end = re.search(r"(?m)^AR3_FINISH ([0-9.]+) +(\d+)\s*$",log)
                require(end,"未取得 Stata 完成标志")
                result.update(version=end[1],command=int(end[2]))
                if rc or result["command"]:
                    result["diagnosis"] = f"Stata r({end[2]})"
                    return result
                if job.get("asset_twfe"):
                    require(end[1].split(".")[0]=="18" and ("\nARGOISM_TWFE_COMPLETE" in log or "\nARGOISM_TWFE_EMPTY" in log),
                            "Stata 版本或日志不符")
                    result["table"]=read_product(work/"report.txt")
                    result["sample"]=read_product(work/"keys.csv")
                    payload=asset_twfe.parse_stata_report(result["table"],result["sample"],job["entity_map"])
                elif job["pilot"]:
                    require(end[1].split(".")[0]=="18" and "\nARGOISM_TWFE_COMPLETE" in log,
                            "Stata 版本或日志不符")
                    result["table"]=read_product(work/"report.txt")
                    result["sample"]=read_product(work/"keys.csv")
                    payload=panel.stata_report(result["table"],result["sample"])
                else:
                    payload=json.loads(read_product(work/"result.json"))
                    canonical(payload)
            else:
                spec = m["runtime"]
                if rc:
                    result["log"] = _safe_python_log(None, out, rc)
                    result["diagnosis"] = f"{engine} · exit {rc}"
                    return result
                if spec.get("output_mode", "stdout_json") == "file_json":
                    payload = json.loads(read_product(work/spec["output_file"]))
                else:
                    payload = json.loads(out)
                canonical(payload)
                result["log"] = _safe_python_log(payload, out, rc)
            require(isinstance(payload,dict),"产物应为 JSON 对象")
            result.update(success=True,payload=payload,receipt=digest(payload))
        except TimeoutError:
            result["diagnosis"]="TimeoutError: 时间预算已用尽"
        except (ValueError,OSError,Problem,KeyError,TypeError,RecursionError,OverflowError) as e:
            if isinstance(e,Problem):
                result["diagnosis"]=str(e)[:140]
            elif job.get("asset_twfe") and isinstance(e,ValueError):
                result["diagnosis"]=f"回执校验失败：{str(e)[:120]}"
            else:
                result["diagnosis"]=type(e).__name__
        finally:
            result["elapsed"]=round(time.monotonic()-start,3)
    return result
