"""Restricted local CLI for Argoism Live 01-R1.

It only opens/focuses the dedicated visible application window for one whitelisted
profile and records a bounded local intent. It never waits for Owner approval and
never prints credentials. The server coordinator continues the original request
after the visible workbench confirms readiness.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser

from argoism import live_contracts as lc

try:
    import psutil  # type: ignore
except Exception:  # pragma: no cover - launcher reports a clear dependency error
    psutil = None

LIVE_ROOT = Path(__file__).resolve().parents[2]
PRODUCT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_FILE = LIVE_ROOT / "live_config.json"
HOST_EXE = PRODUCT_ROOT / "desktop_host" / "bin" / "ArgoHost.exe"
ICON_FILE = PRODUCT_ROOT / "frontend" / "brand" / "derived" / "argoism.ico"
CHROME_EXE = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
ALLOWED_PROFILE_KINDS = ("synthetic_practice", "real_public_a0")
DETACH_FLAGS = 0x00000008 | 0x00000200 | 0x01000000  # DETACHED_PROCESS | NEW_PROCESS_GROUP | BREAKAWAY_FROM_JOB


class LauncherError(Exception):
    def __init__(self, code: str, message: str, **detail):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail


def _http_json(url: str, *, method: str = "GET", body: dict | None = None, client_key: str | None = None, timeout: int = 10):
    headers = {}
    if client_key:
        headers["X-Argo-Live-Client"] = client_key
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw.decode("utf-8")) if raw else None
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw.decode("utf-8"))
        except Exception:
            return e.code, {"error_code": "HTTP_ERROR", "message": raw.decode("utf-8", errors="replace")[:200]}


def _http_text(url: str, *, timeout: float = 2.0) -> tuple[int, str]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="replace")[:200]


def _load_whitelist(root: Path | None = None) -> dict:
    root = Path(root or os.environ.get("ARGO_R6_ROOT") or LIVE_ROOT).resolve()
    cfg_path = root / "live_config.json"
    if not cfg_path.is_file():
        raise LauncherError("CONFIG_MISSING", "未找到白名单实例配置 live_config.json")
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise LauncherError("CONFIG_INVALID", f"白名单实例配置无法解析：{type(exc).__name__}")
    if raw.get("schema") != "argo_live_config.v1" or not isinstance(raw.get("profiles"), dict):
        raise LauncherError("CONFIG_INVALID", "白名单实例配置格式不受支持")
    default = str(raw.get("default_profile") or "")
    if default not in raw["profiles"]:
        raise LauncherError("CONFIG_INVALID", "白名单实例配置缺少有效的默认配置")
    return raw


def select_profile(profile: str | None = None, *, root: Path | None = None) -> dict:
    root = Path(root or os.environ.get("ARGO_R6_ROOT") or LIVE_ROOT).resolve()
    raw = _load_whitelist(root)
    name = str(profile or raw["default_profile"])
    if name not in raw["profiles"]:
        raise LauncherError("PROFILE_NOT_ALLOWED", "未在白名单中声明该实例配置", profile=name)
    p = raw["profiles"][name]
    if not isinstance(p, dict) or p.get("enabled") is not True:
        raise LauncherError("PROFILE_DISABLED", "该实例配置未启用", profile=name)
    kind = p.get("kind")
    if kind not in ALLOWED_PROFILE_KINDS:
        raise LauncherError("PROFILE_KIND_INVALID", "实例配置类型不受支持", kind=kind)
    if kind == "real_public_a0":
        # Interface only: this round never ships or enables a real-data profile.
        if raw.get("real_data_profiles_enabled") is not True:
            raise LauncherError("REAL_PROFILE_DISABLED", "本轮仅开放虚构练习配置，真实数据接口未启用")
    try:
        rel_inst = lc.Path(p["instance_dir"])
        rel_state = lc.Path(p["state_dir"])
        if rel_inst.is_absolute() or rel_state.is_absolute():
            raise ValueError("absolute")
    except Exception:
        raise LauncherError("CONFIG_INVALID", "实例目录与状态目录必须是工作根内的相对路径")
    inst = (root / rel_inst).resolve()
    state = (root / rel_state).resolve()
    for target in (inst, state):
        try:
            target.relative_to(root)
        except ValueError:
            raise LauncherError("CONFIG_INVALID", "实例目录或状态目录越出本工作根")
        if target == root:
            raise LauncherError("CONFIG_INVALID", "实例目录或状态目录不能是工作根")
    port = p.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not (1024 <= port <= 65535):
        raise LauncherError("CONFIG_INVALID", "实例端口无效")
    return dict(
        name=name, kind=kind, root=root, instance_dir=inst, state_dir=state, port=port,
        pairing_alias=str(p.get("pairing_alias") or ""), raw=p,
    )


def _check_existing_server(
    port: int, expected_instance_id: str, *, expected_frontend_build: str | None = None,
    expected_version: str | None = None, expected_launch_id: str | None = None,
):
    """Classify a loopback port without ever sending it a credential."""
    url = f"http://127.0.0.1:{port}/api/v1/live/identity"
    try:
        st, info = _http_json(url, timeout=2)
        if st == 200 and isinstance(info, dict) and info.get("app") == lc.APP_NAME and info.get("instance_id") == expected_instance_id:
            errs = []
            if info.get("version") != (expected_version or lc.LIVE_VERSION):
                errs.append("version_mismatch")
            if info.get("mode") != "personal":
                errs.append("mode_mismatch")
            if info.get("ui_ready") is not True:
                errs.append("frontend_missing")
            if expected_frontend_build and info.get("frontend_build_sha256") != expected_frontend_build:
                errs.append("frontend_mismatch")
            if expected_launch_id and info.get("launch_id") != expected_launch_id:
                errs.append("launch_owner_mismatch")
            if errs:
                return "stranger", {"reason": errs[0], "checks": errs, "got_version": info.get("version"),
                                    "got_frontend_build_sha256": info.get("frontend_build_sha256")}
            return "match", info
        return "stranger", {"reason": "unexpected_identity", "status": st}
    except urllib.error.URLError:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return "stranger", {"reason": "port_occupied_by_other_process"}
        return "free", None
    except Exception:
        return "stranger", {"reason": "probe_failed"}


def _pid_create_time(pid: int) -> float | None:
    if psutil is None:
        return None
    try:
        return float(psutil.Process(pid).create_time())
    except Exception:
        return None


def _spawn_detached(argv: list[str], *, cwd: Path, stdout, env: dict | None = None):
    flags = DETACH_FLAGS if sys.platform == "win32" else 0
    return subprocess.Popen(
        argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stdout,
        creationflags=flags, close_fds=True,
    )


def _read_meta(state_dir: Path) -> dict | None:
    meta_path = state_dir / "server.json"
    if not meta_path.is_file():
        return None
    try:
        v = json.loads(meta_path.read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else None
    except Exception:
        return None


def _start_hidden_server(port: int, instance_dir: Path, expected_instance_id: str, state_dir: Path, expected_frontend_build: str) -> tuple[bool, dict | None, str]:
    state_dir.mkdir(parents=True, exist_ok=True)
    instance_dir.mkdir(parents=True, exist_ok=True)
    log_path = state_dir / "server.log"
    launch_id = uuid.uuid4().hex
    env = {
        **{k: v for k, v in os.environ.items() if k.upper() not in (
            "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
            "ANTHROPIC_API_KEY", "CODEX_API_KEY", "DATABASE_URL", "PGHOST",
            "ARGOISM_INSTANCE", "ARGOISM_TOKEN", "ARGOISM_DELEGATE_TOKEN",
        )},
        "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
        "PYTHONPATH": str(PRODUCT_ROOT), "ARGOISM_R3_MCP": "1", "ARGOISM_R4_MCP": "1",
        "ARGOISM_R5_MCP": "1", "ARGO_LIVE_LAUNCH_ID": launch_id,
    }
    try:
        with open(log_path, "ab") as lf:
            proc = _spawn_detached(
                [sys.executable, "-B", "-m", "argoism", "serve", "--instance", str(instance_dir), "--port", str(port)],
                cwd=PRODUCT_ROOT, stdout=lf, env=env,
            )
    except OSError as exc:
        return False, None, f"无法脱离前台终端启动托管服务（{type(exc).__name__}）"
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False, None, f"服务启动异常退出（退出码 {proc.returncode}）"
        state, info = _check_existing_server(
            port, expected_instance_id, expected_frontend_build=expected_frontend_build,
            expected_version=lc.LIVE_VERSION, expected_launch_id=launch_id,
        )
        if state == "match":
            created = _pid_create_time(proc.pid)
            if created is None:
                return False, None, "缺少进程归属检查所需的 psutil 或无法读取服务创建时间"
            meta = dict(
                schema="argo_live_server.v1", pid=proc.pid, pid_create_time=created,
                launch_id=launch_id, port=port, instance_id=expected_instance_id,
                instance_dir=str(instance_dir.resolve()), frontend_build_sha256=expected_frontend_build,
                version=lc.LIVE_VERSION, server_python=str(Path(sys.executable).resolve()),
                started_at=lc.now(), program_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            )
            (state_dir / "server.pid").write_text(str(proc.pid), encoding="utf-8")
            (state_dir / "server.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            return True, meta, "started"
        time.sleep(0.3)
    return False, None, "服务健康检查超时"


def _listening_pids(port: int) -> set[int]:
    pids: set[int] = set()
    if psutil is None:
        return pids
    try:
        for c in psutil.net_connections(kind="tcp"):
            if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.pid:
                pids.add(int(c.pid))
    except Exception:
        return set()
    return pids


def _verify_owned_process(meta: dict, cfg: dict, identity_info: dict, *, allow_frontend_drift: bool = False) -> str | None:
    """Return an error reason, or None only when PID, launch nonce, command line and listener all match."""
    if psutil is None:
        return "psutil_missing"
    required = ("pid", "pid_create_time", "launch_id", "instance_id", "port", "instance_dir", "frontend_build_sha256", "version")
    if not meta or any(k not in meta for k in required):
        return "meta_incomplete"
    if meta.get("instance_id") != lc.instance_id_for(cfg["instance_dir"]) or meta.get("port") != cfg["port"]:
        return "meta_profile_mismatch"
    if Path(meta.get("instance_dir") or "").resolve() != cfg["instance_dir"]:
        return "meta_instance_dir_mismatch"
    if not meta.get("launch_id") or identity_info.get("launch_id") != meta.get("launch_id"):
        return "launch_owner_mismatch"
    if identity_info.get("version") != meta.get("version"):
        return "identity_build_mismatch"
    if not allow_frontend_drift and identity_info.get("frontend_build_sha256") != meta.get("frontend_build_sha256"):
        # Reuse stays strict. For stopping our own launch, a rebuilt frontend on disk is
        # not a change of process ownership; the launcher PID/tree/listener still decide.
        return "identity_build_mismatch"
    try:
        pid = int(meta["pid"])
        proc = psutil.Process(pid)
        if abs(float(proc.create_time()) - float(meta["pid_create_time"])) > 1.0:
            return "pid_reused"
        exe = str(Path(proc.exe()).resolve())
        if exe.lower() != str(Path(meta.get("server_python") or sys.executable).resolve()).lower():
            return "executable_mismatch"
        cmd = proc.cmdline()
        expected = [sys.executable, "-B", "-m", "argoism", "serve", "--instance", str(cfg["instance_dir"]), "--port", str(cfg["port"])]
        if [str(x) for x in cmd] != expected:
            return "cmdline_mismatch"
    except Exception:
        return "process_missing_or_unreadable"
    # On Windows a venv python.exe is a small redirector: the real interpreter that owns
    # the listening socket is its direct child. The root PID and every descendant were
    # created by this launcher; only that exact process tree may own the listener.
    try:
        tree_ids = {pid} | {c.pid for c in proc.children(recursive=True)}
    except Exception:
        return "process_tree_unreadable"
    listeners = _listening_pids(cfg["port"])
    if not listeners or not listeners.issubset(tree_ids):
        return "listener_not_owned_by_pid"
    tail = ["-B", "-m", "argoism", "serve", "--instance", str(cfg["instance_dir"]), "--port", str(cfg["port"])]
    for lpid in listeners:
        try:
            lproc = psutil.Process(lpid)
            lcmd = [str(x) for x in lproc.cmdline()]
            lexe = str(Path(lproc.exe()).resolve())
            if len(lcmd) < 2 or lcmd[1:] != tail:
                return "listener_cmdline_mismatch"
            if not Path(lcmd[0]).name.lower().startswith("python") or not Path(lexe).name.lower().startswith("python"):
                return "listener_executable_mismatch"
            if Path(lcmd[0]).resolve().as_posix().lower() != Path(lexe).as_posix().lower():
                return "listener_executable_mismatch"
        except Exception:
            return "listener_unreadable"
    return None


def _stop_owned_server(cfg: dict) -> dict:
    state_dir = cfg["state_dir"]
    port = cfg["port"]
    expected_id = lc.instance_id_for(cfg["instance_dir"])
    meta = _read_meta(state_dir)
    has_files = (state_dir / "server.pid").exists() or (state_dir / "server.json").exists()
    if not meta:
        if not has_files:
            return {"ok": True, "status": "not_running", "message": "未检测到由本启动器管理的服务"}
        return {"ok": False, "status": "refused", "reason": "meta_corrupt", "message": "服务元数据损坏，拒绝停止任何进程"}
    state, info = _check_existing_server(
        port, expected_id, expected_frontend_build=None,
        expected_version=meta.get("version") or lc.LIVE_VERSION, expected_launch_id=meta.get("launch_id"),
    )
    if state == "free":
        if _pid_create_time(int(meta.get("pid", 0))) == meta.get("pid_create_time"):
            return {"ok": False, "status": "refused", "reason": "health_missing_but_pid_alive", "message": "PID 仍存活但服务健康身份无法确认，拒绝停止"}
        for name in ("server.pid", "server.json"):
            try:
                (state_dir / name).unlink()
            except OSError:
                pass
        return {"ok": True, "status": "already_stopped"}
    if state != "match":
        return {"ok": False, "status": "refused", "reason": "identity_mismatch", "detail": info,
                "message": "端口身份/版本/构建与启动器记录不符，拒绝终止进程"}
    reason = _verify_owned_process(meta, cfg, info, allow_frontend_drift=True)
    if reason:
        return {"ok": False, "status": "refused", "reason": reason, "message": "进程归属核验未通过，拒绝终止"}
    pid = int(meta["pid"])
    try:
        proc = psutil.Process(pid)
        descendants = proc.children(recursive=True)
        for child in descendants:
            try:
                child.terminate()
            except Exception:
                pass
        proc.terminate()
        try:
            proc.wait(timeout=6)
        except psutil.TimeoutExpired:
            proc.kill()
        for child in descendants:
            try:
                child.wait(timeout=2)
            except Exception:
                pass
    except Exception as exc:
        return {"ok": False, "status": "error", "message": f"停止服务失败：{type(exc).__name__}"}
    for name in ("server.pid", "server.json"):
        try:
            (state_dir / name).unlink()
        except OSError:
            pass
    return {"ok": True, "status": "stopped", "pid": pid, "instance_id": expected_id, "port": port}


# ---------------------------------------------------------------------------
# Per-instance, per-window identity and visible Chrome app window


def _window_state(state_dir: Path, expected_instance_id: str, profile: str) -> dict:
    path = state_dir / "window_session.json"
    if path.is_file():
        try:
            w = json.loads(path.read_text(encoding="utf-8"))
            if w.get("instance_id") == expected_instance_id and lc.WINDOW_SESSION_RE.fullmatch(str(w.get("window_session_id") or "")):
                return w
        except Exception:
            pass
    state_dir.mkdir(parents=True, exist_ok=True)
    w = dict(instance_id=expected_instance_id, window_session_id=uuid.uuid4().hex, profile=profile, created_at=lc.now())
    path.write_text(json.dumps(w, ensure_ascii=False), encoding="utf-8")
    return w


def _devtools_port(chrome_profile: Path) -> int | None:
    f = chrome_profile / "DevToolsActivePort"
    try:
        first = f.read_text(encoding="utf-8").splitlines()[0].strip()
        port = int(first)
        return port if 1024 <= port <= 65535 else None
    except Exception:
        return None


def _devtools_targets(devport: int) -> list[dict]:
    try:
        st, data = _http_json(f"http://127.0.0.1:{devport}/json/list", timeout=1.2)
        return data if st == 200 and isinstance(data, list) else []
    except Exception:
        # The DevToolsActivePort file can survive a host shut down or Chrome crash.
        # Treat an unreachable/stale endpoint as "no reusable target", never as a launcher crash.
        return []


def _is_our_target(target: dict, *, port: int, expected_instance_id: str, window_session_id: str) -> bool:
    if target.get("type") != "page":
        return False
    try:
        u = urllib.parse.urlsplit(str(target.get("url") or ""))
        q = urllib.parse.parse_qs(u.query)
        return (
            u.scheme == "http" and u.hostname == "127.0.0.1" and u.port == port
            and (u.path == "/ui" or u.path == "/ui/")
            and q.get("live") == ["1"]
            and q.get("instance") == [expected_instance_id]
            and q.get("window") == [window_session_id]
        )
    except Exception:
        return False


def _find_our_window(chrome_profile: Path, *, port: int, expected_instance_id: str, window_session_id: str):
    devport = _devtools_port(chrome_profile)
    if not devport:
        return None, None, []
    targets = _devtools_targets(devport)
    for t in targets:
        if _is_our_target(t, port=port, expected_instance_id=expected_instance_id, window_session_id=window_session_id):
            return devport, t, targets
    return devport, None, targets


def _run_host_ipc(args: list[str], timeout: float = 4.0) -> dict | None:
    try:
        res = subprocess.run(
            [str(HOST_EXE), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=0x08000000 if sys.platform == "win32" else 0,  # CREATE_NO_WINDOW
        )
        out = (res.stdout or "").strip()
        if out:
            data = json.loads(out.splitlines()[-1])
            if isinstance(data, dict):
                return data
    except Exception:
        return None
    return None


def _webview2_runtime_present() -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "not_windows"
    try:
        import winreg
        sub = r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, sub) as k:
                    pv, _ = winreg.QueryValueEx(k, "pv")
                    if pv and str(pv) != "0.0.0.0":
                        return True, str(pv)
            except OSError:
                continue
    except Exception:
        pass
    base = Path(r"C:\Program Files (x86)\Microsoft\EdgeWebView\Application")
    if base.is_dir():
        vers = sorted(p.name for p in base.iterdir() if p.is_dir() and p.name[:1].isdigit())
        if vers:
            return True, vers[-1]
    return False, "webview2_runtime_missing"


def _open_or_focus_native_host(cfg: dict, window_session_id: str, ui_url: str, *, build_sha: str = "") -> tuple[bool, str, dict]:
    instance_id = lc.instance_id_for(cfg["instance_dir"])
    common_args = [
        "--instance", instance_id,
        "--window", window_session_id,
        "--profile", cfg["name"],
    ]
    # 1. Check whether the exact bound native window is already running; if so, restore & focus it.
    act = _run_host_ipc([*common_args, "--activate-only", "--url", ui_url], timeout=4.0)
    if isinstance(act, dict) and act.get("ok") and act.get("hwnd"):
        return True, "activated_existing_native_window", {
            "host": "webview2", "hwnd": act.get("hwnd"), "pid": act.get("pid"),
            "dpi": act.get("dpi"), "maximized": act.get("maximized"), "minimized": act.get("minimized"),
            "focused": act.get("focused"), "icon_big_px": act.get("icon_big_px"),
            "icon_small_px": act.get("icon_small_px"), "icon_source": act.get("icon_source"),
            "aumid": act.get("aumid"), "bounds": act.get("bounds"), "reused": True,
        }

    # 2. Spawn fresh ArgoHost.exe with isolated WebView2 user data folder under state_dir.
    wv_dir = cfg["state_dir"] / "webview2_profile"
    wv_dir.mkdir(parents=True, exist_ok=True)
    spawn_args = [
        str(HOST_EXE),
        *common_args,
        "--url", ui_url,
        "--port", str(cfg["port"]),
        "--user-data-dir", str(wv_dir),
        "--title", "Argoism",
        "--width", "1440",
        "--height", "900",
    ]
    if ICON_FILE.is_file():
        spawn_args += ["--icon", str(ICON_FILE)]
    if build_sha:
        spawn_args += ["--build-sha", build_sha]
    if os.environ.get("ARGO_LIVE_DEVTOOLS") == "1":
        spawn_args.append("--devtools")
    try:
        env=dict(os.environ,ARGO_NATIVE_BOOT=cfg["native_boot"]) if cfg.get("native_boot") else None
        proc = _spawn_detached(spawn_args, cwd=cfg["root"], stdout=subprocess.DEVNULL,env=env)
    except OSError as exc:
        return False, "native_host_spawn_failed", {"reason": type(exc).__name__}

    deadline = time.monotonic() + 18.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False, "native_host_exited", {"exit_code": proc.returncode}
        probe = _run_host_ipc([*common_args, "--probe"], timeout=2.5)
        if isinstance(probe, dict) and probe.get("ok") and probe.get("hwnd") and probe.get("visible"):
            return True, "opened_native_webview2_window", {
                "host": "webview2", "hwnd": probe.get("hwnd"), "pid": probe.get("pid"),
                "dpi": probe.get("dpi"), "maximized": probe.get("maximized"), "minimized": probe.get("minimized"),
                "focused": probe.get("focused"), "ready": probe.get("ready"),
                "icon_big_px": probe.get("icon_big_px"), "icon_small_px": probe.get("icon_small_px"),
                "icon_source": probe.get("icon_source"), "aumid": probe.get("aumid"),
                "bounds": probe.get("bounds"), "reused": False,
            }
        time.sleep(0.25)
    return False, "native_host_timeout", {"reason": "native_window_not_verified_within_timeout"}


def _open_or_focus_window(
    cfg: dict, window_session_id: str, ui_url: str, *,
    host_pref: str = "auto", build_sha: str = "",
) -> tuple[bool, str, dict]:
    """Open or focus the dedicated visible window. Prefer native WebView2 host; keep Chrome fallback explicit."""
    fallback_reason = None
    if host_pref in ("auto", "webview2"):
        wv_ok, wv_info = _webview2_runtime_present()
        if not HOST_EXE.is_file():
            fallback_reason = "native_host_binary_missing"
        elif not wv_ok:
            fallback_reason = wv_info
        else:
            ok, mode, detail = _open_or_focus_native_host(cfg, window_session_id, ui_url, build_sha=build_sha)
            if ok:
                detail.update(ui_host="webview2", ui_integration_passed=True, fallback_reason=None, webview2_runtime=wv_info)
                return True, mode, detail
            fallback_reason = f"{mode}:{detail.get('reason') or detail.get('exit_code') or 'unknown'}"
            if host_pref == "webview2":
                detail.update(ui_host="none", ui_integration_passed=False, fallback_reason=fallback_reason)
                return False, mode, detail
    else:
        fallback_reason = "explicit_chrome_fallback_requested"

    if not CHROME_EXE.is_file():
        try:
            webbrowser.open(ui_url, new=1)
            return True, "opened_default_browser", {
                "ui_host": "default_browser", "ui_integration_passed": False, "fallback_reason": fallback_reason or "chrome_missing",
            }
        except Exception as exc:
            return False, "window_failed", {
                "ui_host": "none", "ui_integration_passed": False, "fallback_reason": fallback_reason, "reason": type(exc).__name__,
            }
    chrome_profile = cfg["state_dir"] / "chrome_profile"
    chrome_profile.mkdir(parents=True, exist_ok=True)
    devport, target, _ = _find_our_window(
        chrome_profile, port=cfg["port"], expected_instance_id=lc.instance_id_for(cfg["instance_dir"]),
        window_session_id=window_session_id,
    )
    if target:
        code, text = _http_text(f"http://127.0.0.1:{devport}/json/activate/{urllib.parse.quote(str(target['id']), safe='')}", timeout=3.0)
        if code == 200:
            return True, "activated_existing_window", {
                "ui_host": "chrome_app", "ui_integration_passed": False, "fallback_reason": fallback_reason,
                "target_id": target.get("id"), "devtools_port": devport, "activation": text.strip()[:80],
            }
    args = [
        str(CHROME_EXE), f"--app={ui_url}", f"--user-data-dir={chrome_profile}",
        "--remote-debugging-port=0", "--remote-allow-origins=http://127.0.0.1",
        "--no-first-run", "--no-default-browser-check", "--disable-background-mode",
        "--window-size=1440,940", "--new-window",
    ]
    try:
        _spawn_detached(args, cwd=cfg["root"], stdout=subprocess.DEVNULL)
    except OSError as exc:
        return False, "window_failed", {
            "ui_host": "none", "ui_integration_passed": False, "fallback_reason": fallback_reason, "reason": type(exc).__name__,
        }
    deadline = time.monotonic() + 14
    while time.monotonic() < deadline:
        devport, target, targets = _find_our_window(
            chrome_profile, port=cfg["port"], expected_instance_id=lc.instance_id_for(cfg["instance_dir"]),
            window_session_id=window_session_id,
        )
        if target:
            return True, "opened_chrome_app_window", {
                "ui_host": "chrome_app", "ui_integration_passed": False, "fallback_reason": fallback_reason,
                "target_id": target.get("id"), "devtools_port": devport,
            }
        time.sleep(0.25)
    return False, "window_failed", {
        "ui_host": "none", "ui_integration_passed": False, "fallback_reason": fallback_reason,
        "reason": "window_not_verified_within_timeout",
    }


def _read_client_key(instance_dir: Path) -> str | None:
    kp = instance_dir / "secrets" / "live_client.key"
    if kp.is_file():
        return kp.read_text(encoding="utf-8").strip()
    return None


def _emit(out: dict, code: int = 0) -> int:
    print(json.dumps(out, ensure_ascii=False))
    return code


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(add_help=True, description="Argoism Live 01-R1 restricted local entrypoint")
    p.add_argument("action", help="Whitelisted action: watch | run-approved | follow | status | stop | collab-worker | demo")
    p.add_argument("--alias", default="", help="Optional non-secret task alias")
    p.add_argument("--profile", default=None, help="Whitelisted instance profile (default: helium)")
    p.add_argument("--host", choices=("auto", "webview2", "chrome"), default="auto", help="Window host preference (default: auto -> native WebView2)")
    p.add_argument("--run-id", default="", help="Explicit pilot_run_id for collab-worker")
    p.add_argument("--client-id", default="helium-local-worker", help="Client identifier for collab-worker")
    p.add_argument("--ask-divergence-on-precheck", action="store_true", help="Demo/fixture flag: raise sample divergence question after precheck")
    p.add_argument("--ask-divergence-now", action="store_true", help="Demo/fixture flag: raise sample divergence question immediately")
    p.add_argument("--trace-file", default="", help="Optional NDJSON trace log path for collab-worker")
    p.add_argument("--stop-file", default="", help="Optional stop marker file for collab-worker")
    p.add_argument("--no-browser", action="store_true", help="Test-only: do not open the visible window")
    p.add_argument("--wait-seconds", type=int, default=None, help="Deprecated; ignored (no foreground CLI waiting is required)")
    args = p.parse_args(argv)

    raw_action = str(args.action or "").strip().lower()
    if raw_action == "collab-worker":
        try:
            cfg = select_profile(args.profile)
        except Exception as exc:
            return _emit({"ok": False, "error_code": getattr(exc, "code", "INVALID_REQUEST"), "message": str(exc)}, 2)
        from argoism import live_collab_worker as lcw
        run_id = args.run_id.strip()
        if not run_id:
            return _emit({"ok": False, "error_code": "RUN_ID_REQUIRED", "message": "collab-worker 需要显式 --run-id"}, 2)
        return lcw.run_worker(
            port=cfg["port"], instance_dir=cfg["instance_dir"], pilot_run_id=run_id,
            client_id=args.client_id,
            ask_divergence_on_precheck=args.ask_divergence_on_precheck,
            ask_divergence_now=args.ask_divergence_now,
            trace_file=Path(args.trace_file) if args.trace_file else None,
            stop_file=Path(args.stop_file) if args.stop_file else None,
        )

    if raw_action == "demo":
        return _run_demo(args)

    try:
        action = lc.validate_action(args.action)
        alias = lc.validate_alias(args.alias)
        cfg = select_profile(args.profile)
    except Exception as exc:
        code = getattr(exc, "code", "INVALID_REQUEST")
        msg = getattr(exc, "message", str(exc))
        return _emit({"ok": False, "error_code": code, "message": msg}, 2)

    if action == "stop":
        res = _stop_owned_server(cfg)
        return _emit(res, 0 if res.get("ok") else 1)

    fb = lc.frontend_build_info(PRODUCT_ROOT)
    if not fb["ui_ready"]:
        return _emit({"ok": False, "error_code": "UI_BUILD_MISSING", "message": "缺少 frontend/dist 构建产物，请先构建前端"}, 3)

    port = cfg["port"]
    instance_dir = cfg["instance_dir"]
    state_dir = cfg["state_dir"]
    instance_dir.mkdir(parents=True, exist_ok=True)
    expected_id = lc.instance_id_for(instance_dir)
    srv_state, srv_info = _check_existing_server(
        port, expected_id, expected_frontend_build=fb["frontend_build_sha256"], expected_version=lc.LIVE_VERSION,
    )
    if srv_state == "stranger":
        return _emit({"ok": False, "error_code": "PORT_IDENTITY_REFUSED", "port": port,
                      "message": "专用回环端口上的服务身份、版本、模式或构建与本轮配置不符；拒绝接管、终止或发送凭据",
                      "detail": srv_info}, 4)
    boot_mode = "reused_server"
    meta = _read_meta(state_dir)
    if srv_state == "free":
        ok_srv, meta, msg = _start_hidden_server(port, instance_dir, expected_id, state_dir, fb["frontend_build_sha256"])
        if not ok_srv:
            return _emit({"ok": False, "error_code": "SERVER_START_FAILED", "message": msg}, 5)
        boot_mode = "cold_started"
        srv_state, srv_info = _check_existing_server(
            port, expected_id, expected_frontend_build=fb["frontend_build_sha256"],
            expected_version=lc.LIVE_VERSION, expected_launch_id=meta["launch_id"],
        )
    else:
        if not meta or not srv_info or srv_info.get("launch_id") != meta.get("launch_id"):
            return _emit({"ok": False, "error_code": "UNOWNED_SERVER_ON_PORT", "port": port,
                          "message": "端口上虽有匹配实例，但缺少本启动器保存的归属记录，拒绝复用或发送凭据"}, 4)
        if _verify_owned_process(meta, cfg, srv_info):
            return _emit({"ok": False, "error_code": "SERVER_OWNERSHIP_MISMATCH", "reason": _verify_owned_process(meta, cfg, srv_info),
                          "message": "现有服务进程归属核验未通过，拒绝复用或发送凭据"}, 4)

    client_key = _read_client_key(instance_dir)
    if not client_key:
        return _emit({"ok": False, "error_code": "CLIENT_KEY_MISSING", "message": "缺少本机受控客户端密钥文件"}, 6)

    base = f"http://127.0.0.1:{port}"
    if action == "status":
        st, body = _http_json(f"{base}/api/v1/live/client/intent", method="POST",
                              body={"action": "status", "alias": alias}, client_key=client_key)
        return _emit({"ok": st == 200, "action": "status", "boot_mode": boot_mode, "port": port,
                      "instance_id": expected_id, "profile": cfg["name"], "result": body}, 0 if st == 200 else 1)

    win = _window_state(state_dir, expected_id, cfg["name"])
    window_session_id = win["window_session_id"]
    st_i, intent_res = _http_json(
        f"{base}/api/v1/live/client/intent", method="POST",
        body={"action": action, "alias": alias, "window_session_id": window_session_id}, client_key=client_key,
    )
    if st_i != 200 or not isinstance(intent_res, dict):
        return _emit({"ok": False, "error_code": "INTENT_FAILED", "status": st_i, "detail": intent_res}, 1)

    req_id = intent_res.get("request_id") or ""
    qs = {"live": "1", "intent": action, "window": window_session_id, "instance": expected_id}
    if intent_res.get("alias") or alias:
        qs["alias"] = intent_res.get("alias") or alias
    if req_id:
        qs["req"] = req_id
    ui_url = f"{base}/ui/?{urllib.parse.urlencode(qs)}"
    out = dict(
        ok=bool(intent_res.get("accepted", True) and intent_res.get("ok", True)),
        accepted=bool(intent_res.get("accepted", False)),
        action=action, boot_mode=boot_mode, instance_id=expected_id, profile=cfg["name"], port=port,
        alias=intent_res.get("alias") or alias, request_id=req_id,
        pilot_run_id=intent_res.get("pilot_run_id"), candidate_run_ids=intent_res.get("candidate_run_ids") or [],
        phase=intent_res.get("phase"), pairing_state=intent_res.get("pairing_state"),
        needs_owner_confirmation=bool(intent_res.get("needs_owner_confirmation")),
        needs_approval=bool(intent_res.get("needs_approval")),
        allow_execute=bool(intent_res.get("allow_execute")),
        state=intent_res.get("state") or intent_res.get("status"),
        status=intent_res.get("state") or intent_res.get("status"),
        triggered=bool(intent_res.get("started")),
        started=bool(intent_res.get("started")),
        trigger_receipt_id=intent_res.get("trigger_receipt_id"),
        deduplicated=bool(intent_res.get("deduplicated")),
        expires_at=intent_res.get("expires_at"), message=intent_res.get("message") or "",
    )

    if args.no_browser:
        ui_opened, ui_mode, ui_detail = False, "skipped_by_flag", {"ui_host": "none", "ui_integration_passed": False, "fallback_reason": "skipped_by_flag"}
    else:
        ui_opened, ui_mode, ui_detail = _open_or_focus_window(
            cfg, window_session_id, ui_url, host_pref=args.host, build_sha=fb["frontend_build_sha256"],
        )
    out.update(
        ui_opened=ui_opened, ui_mode=ui_mode, ui_detail=ui_detail,
        ui_host=ui_detail.get("ui_host", "none"),
        ui_integration_passed=bool(ui_detail.get("ui_integration_passed")),
        fallback_reason=ui_detail.get("fallback_reason"),
        window_hwnd=ui_detail.get("hwnd"),
        window_pid=ui_detail.get("pid"),
        window_dpi=ui_detail.get("dpi"),
        window_session_id=window_session_id,
    )
    if not ui_opened and not args.no_browser:
        out["ok"] = False
        out["error_code"] = "VISIBLE_WINDOW_FAILED"
        out["message"] = "未能验证可见监看窗口已打开；未宣称已启动。"
        return _emit(out, 7)
    if action == "run-approved":
        if out["state"] == "awaiting_owner_confirm":
            out["message"] = "已打开可信窗口，原执行请求等待你确认任务并授权；确认后会自动继续，无需重新下令。"
        elif out["state"] == "awaiting_window":
            out["message"] = "可信窗口已定位，等待当前监看窗口确认就绪后由服务端自动接续本次请求。"
        elif out["state"] in ("reused_receipt", "completed") or out["trigger_receipt_id"]:
            out["message"] = "已复用原执行回执并打开监看窗口（未重复执行）。"
        elif not out["ok"]:
            out["message"] = out["message"] or "本次执行请求未被接受，未启动研究。"
    elif action in ("watch", "follow"):
        out["message"] = "已定位 Argoism 可见监看窗口（只读，零执行）。" if ui_opened else "请求已登记；未打开窗口（测试参数）。"
    return _emit(out, 0 if out["ok"] else 1)


def _run_demo(args, *, prepare_only=False):
    """Seed an isolated synthetic_practice workspace (if empty), launch native window + local collab worker."""
    try:
        cfg = select_profile(args.profile)
    except Exception as exc:
        return _emit({"ok": False, "error_code": getattr(exc, "code", "INVALID_REQUEST"), "message": str(exc)}, 2)
    if cfg["kind"] != "synthetic_practice":
        return _emit({"ok": False, "error_code": "DEMO_SYNTHETIC_ONLY", "message": "演示入口仅允许用于虚构练习配置 (synthetic_practice)"}, 3)
    fb = lc.frontend_build_info(PRODUCT_ROOT)
    if not fb["ui_ready"]:
        return _emit({"ok": False, "error_code": "UI_BUILD_MISSING", "message": "缺少 frontend/dist 构建产物，请先运行 Build-ArgoLiveUI"}, 3)
    inst = cfg["instance_dir"]
    state_dir = cfg["state_dir"]
    port = cfg["port"]
    inst.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)

    # Seed isolated synthetic fixture only when the instance has not been initialized yet.
    expected_id = lc.instance_id_for(inst)
    from argoism.core import Ledger, now as iso_now
    from argoism.mixed_records import Records
    from argoism.study_service import actor_for
    from argoism import r4_contracts as r4c, r5_contracts as r5c
    from argoism.api import create_app
    from fastapi.testclient import TestClient

    srv_state, srv_info = _check_existing_server(
        port, expected_id, expected_frontend_build=fb["frontend_build_sha256"], expected_version=lc.LIVE_VERSION,
    )
    if srv_state == "stranger":
        return _emit({"ok": False, "error_code": "PORT_IDENTITY_REFUSED", "port": port, "detail": srv_info}, 4)

    seeded_run_id = ""
    if not (inst / "owner.token").is_file() and srv_state == "free":
        app = create_app(inst)
        with TestClient(app) as client:
            sp = client.post("/api/v1/spaces/init", headers={"Idempotency-Key": str(uuid.uuid4())}, json={"space_name": "Argoism 虚构研究演示"})
            owner_id = sp.json()["owner_id"]
            token = (inst / "owner.token").read_text("utf-8").strip()
            h = {"Authorization": f"Bearer {token}", "Idempotency-Key": str(uuid.uuid4())}
            client.post("/api/v1/research-v3", headers=h, json={"action": "install"})
            pr = client.post("/api/v1/r4/projects", headers={"Authorization": f"Bearer {token}", "Idempotency-Key": str(uuid.uuid4())},
                             json={"title": "虚构练习 · 企业数字化转型与生产率", "question": "仅用于桌面一体化与双向协作演示，非真实研究"})
            project_id = pr.json()["id"]

            # Genuinely import a small synthetic 17-col A0 CSV (13 model cols + 4 excluded cols),
            # issue a 13-col compute grant, materialize it, and freeze real dual-layer digests!
            import csv as _csv, io as _io
            from argoism import research_assets as r_assets
            from argoism.core import digest as _digest, sha as _sha
            synth_cols = list(r5c.ALLOWED_13) + ["hq", "soe", "unused_01", "fixture_padding"]
            sbuf = _io.StringIO(newline="")
            sw = _csv.writer(sbuf, lineterminator="\n")
            sw.writerow(synth_cols)
            from argoism.research_panel import synthetic
            for row in list(_csv.reader(_io.StringIO(synthetic())))[1:]:
                dual = synth_cols.index("dual")
                if row[dual]:
                    row[dual] = str(int(float(row[dual])>0))
                sw.writerow([row[0].zfill(4), *row[1:], "excluded", "0", "unused", "A0"])
            raw_csv = sbuf.getvalue().encode("utf-8")
            st_r = client.post(
                "/api/v1/uploads/stage?access_tier=A0&synthetic=true",
                headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "demo-stage-" + _sha(raw_csv)[:12]},
                files={"file": ("demo_synth_17col.csv", raw_csv, "text/csv")},
            )
            ftok = st_r.json()["file_token"]
            imp_r = client.post(
                "/api/v1/datasets/import",
                headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "demo-imp-" + ftok},
                json={
                    "file_token": ftok, "name": "虚构企业面板示例（A0）", "data_layer": "D1",
                    "access_tier": "A0", "synthetic": True, "grain": "panel",
                    "key_spec": {"key_fields": ["code", "year"]},
                    "columns_meta": {k: {"unit": u} for k,u in zip(r5c.MODEL_COLS_11,
                        ["index","log_index","log_asset","log_age","ratio","ratio","binary","log_count","log_count","ratio","score"])},
                    "source_note": "Synthetic 17-col demo CSV (leading zeros, zero real data)",
                },
            )
            ds_id, snap_id = imp_r.json()["dataset_id"], imp_r.json()["snapshot_id"]
            demo_purpose = "Argoism 虚构演示 13 列投影计算授权"
            ss_r = client.post(
                "/api/v1/sessions",
                headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "demo-ss-" + snap_id},
                json={"purpose": demo_purpose, "bindings": [{"dataset_id": ds_id, "snapshot_id": snap_id}]},
            )
            if ss_r.status_code != 200:
                return _emit({"ok": False, "error_code": "DEMO_SESSION_FAILED", "detail": ss_r.text[:240]}, 3)
            sess_id = ss_r.json()["session_id"]
            gr_r = client.post(
                "/api/v1/grants",
                headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "demo-gr-" + snap_id},
                json={
                    "principal_id": owner_id, "session_id": sess_id, "snapshot_id": snap_id,
                    "capability": "compute",
                    "selector": {"columns": list(r5c.ALLOWED_13), "key_filters": [], "purpose": demo_purpose, "destination": "local"},
                    "purpose": demo_purpose, "destination": "local",
                    "expires_at": iso_now(86400),
                },
            )
            if gr_r.status_code != 200:
                return _emit({"ok": False, "error_code": "DEMO_GRANT_FAILED", "detail": gr_r.text[:240]}, 3)
            grant_id = gr_r.json()["grant_id"]

            with app.state.ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, owner_id))
                from argoism import r5_pilot
                req = dict(execution_trigger="delegate_mcp", batch_kind="synthetic_practice",
                           grant_id=grant_id, allow_owner_display=True)
                preview = r5_pilot.preview_pilot(app.state.ledger, s, project_id, req)
                if preview["status"] != "preview":
                    return _emit({"ok":False,"preflight":preview},3)
                seeded_run_id = r5_pilot.approve_pilot(app.state.ledger, s, project_id,
                    dict(request=req, expected=preview["expected"]))["pilot_run_id"]

    if not seeded_run_id:
        ledger = Ledger(inst)
        with ledger.connection() as sql:
            row = sql.execute("SELECT id FROM principals WHERE kind='owner' LIMIT 1").fetchone()
            owner_id = row[0] if row else None
            if owner_id:
                s = Records(sql, actor_for(sql, owner_id))
                runs = r5c.list_pilot_runs(s)
                if runs:
                    seeded_run_id = runs[0]["id"]

    if prepare_only:
        return seeded_run_id
    # Ensure managed server is running, then open native window via watch (zero auto-trigger).
    res_code = main(["watch", "--profile", cfg["name"], "--host", args.host, *(["--no-browser"] if args.no_browser else [])])
    if seeded_run_id and res_code == 0:
        # Spawn detached local collaboration worker for interactive demo.
        trace = state_dir / "demo_worker.ndjson"
        worker_log = open(state_dir / "demo_worker.stderr.log", "ab")
        _spawn_detached(
            [
                sys.executable, "-B", "-m", "argoism.live_collab_worker",
                "--port", str(port), "--instance-dir", str(inst), "--run-id", seeded_run_id,
                "--client-id", "helium-demo-worker", "--ask-divergence-on-precheck",
                "--trace-file", str(trace),
            ],
            cwd=PRODUCT_ROOT, stdout=worker_log,
            env={**os.environ, "PYTHONPATH": str(PRODUCT_ROOT), "PYTHONUTF8": "1"},
        )
        worker_log.close()
    return res_code


if __name__ == "__main__":
    raise SystemExit(main())
