"""Windows lowbox, no capabilities. No profile registration or persistent principal."""
import ctypes as c
from ctypes import wintypes as w
from functools import lru_cache
import os
from pathlib import Path
import subprocess
import threading
import time
import uuid

_ACL_LOCK = threading.Lock()


@lru_cache(maxsize=64)
def _has_app_packages_rx(directory):
    r = subprocess.run(["icacls", str(directory)], capture_output=True,
                       timeout=10, creationflags=0x08000000)
    txt = (r.stdout or b"").decode("utf-8", "ignore").upper()
    return "ALL APPLICATION PACKAGES" in txt or "S-1-15-2-1" in txt


def grant(path, sid, access="RX"):
    subprocess.run(["icacls", str(path), "/grant", "*"+sid+":(OI)(CI)"+access, "/Q"],
                   capture_output=True, check=True, timeout=30, creationflags=0x08000000)


def revoke(path, sid):
    subprocess.run(["icacls", str(path), "/remove", "*"+sid, "/Q"],
                   capture_output=True, timeout=30, creationflags=0x08000000)


def execute(exe, args, directory, seconds, control, *, boxed=True, writable=None, projection=None, runtime_dir=None):
    import msvcrt
    import win32job as jobs

    class Capabilities(c.Structure):
        _fields_ = [("sid", c.c_void_p), ("caps", c.c_void_p), ("count", w.DWORD), ("reserved", w.DWORD)]

    class Startup(c.Structure):
        _fields_ = [("size", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR),
                    ("title", w.LPWSTR), ("pad", w.DWORD * 7), ("flags", w.DWORD),
                    ("show", w.WORD), ("size2", w.WORD), ("data", c.c_void_p),
                    ("in_", w.HANDLE), ("out", w.HANDLE), ("err", w.HANDLE), ("attrs", c.c_void_p)]

    class Process(c.Structure):
        _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]

    k = c.WinDLL("kernel32", use_last_error=True)

    def check(result):
        if not result:
            raise c.WinError(c.get_last_error())

    job = jobs.CreateJobObject(None, "")
    info = jobs.QueryInformationJobObject(job, 9)
    info["BasicLimitInformation"].update(LimitFlags=0x2000 | 0x8 | 0x200, ActiveProcessLimit=1)
    info["JobMemoryLimit"] = 1536 * 1024 * 1024
    jobs.SetInformationJobObject(job, 9, info)
    sid = c.c_void_p()
    sid_str = None
    runtime_granted = None
    attr = None
    p = Process()
    handles = []
    read, write = os.pipe()
    sink = os.open(os.devnull, os.O_RDONLY)
    startup = Startup(size=c.sizeof(Startup), flags=0x101)
    out = bytearray()

    def consume():
        while buf := os.read(read, 8192):
            out.extend(buf)
            if len(out) > 1024 * 1024:
                break

    reader = threading.Thread(target=consume, daemon=True)
    try:
        count = 2 if boxed else 1
        size = c.c_size_t()
        k.InitializeProcThreadAttributeList(None, count, 0, c.byref(size))
        buf = c.create_string_buffer(size.value)
        check(k.InitializeProcThreadAttributeList(buf, count, 0, c.byref(size)))
        attr = buf
        startup.attrs = c.addressof(buf)
        if boxed:
            name = "Argoism.Task." + uuid.uuid4().hex
            hr = c.windll.userenv.CreateAppContainerProfile(name, name, name, None, 0, c.byref(sid))
            if hr:
                raise OSError(f"AppContainer unavailable {hr:#x}")
            string = w.LPWSTR()
            check(c.windll.advapi32.ConvertSidToStringSidW(sid, c.byref(string)))
            try:
                sid_str = string.value
                grant(projection or directory, sid_str)
                if runtime_dir and not _has_app_packages_rx(str(runtime_dir)):
                    with _ACL_LOCK:
                        grant(runtime_dir, sid_str, "RX")
                        runtime_granted = runtime_dir
                if writable:
                    grant(writable, sid_str, "M")
                    subprocess.run(["icacls", str(writable), "/setintegritylevel", "(OI)(CI)L"],
                                   capture_output=True, check=True, creationflags=0x08000000)
            finally:
                k.LocalFree(string)
            cap = Capabilities(sid, None, 0, 0)
            check(k.UpdateProcThreadAttribute(attr, 0, 0x20009, c.byref(cap), c.sizeof(cap), None, None))
        for fd in (sink, write):
            os.set_inheritable(fd, True)
            handles.append(msvcrt.get_osfhandle(fd))
        startup.in_, startup.out, startup.err = *handles, handles[1]
        allowed = (w.HANDLE * 2)(*handles)
        check(k.UpdateProcThreadAttribute(attr, 0, 0x20002, allowed, c.sizeof(allowed), None, None))
        env = dict(SystemRoot=os.environ["SystemRoot"], PATH=str(exe.parent)+";"+os.environ["SystemRoot"]+"\\System32",
                   TMP=str(writable or directory), TEMP=str(writable or directory), OPENBLAS_NUM_THREADS="1")
        env.update(windir=env["SystemRoot"], LOCALAPPDATA=str(directory), APPDATA=str(directory), USERPROFILE=str(directory))
        block = c.create_unicode_buffer("".join(f"{a}={b}\0" for a, b in sorted(env.items()))+"\0")
        command = c.create_unicode_buffer(subprocess.list2cmdline([str(exe), *args]))
        check(k.CreateProcessW(str(exe), command, None, None, True, 0x08080404, block, str(directory),
                               c.byref(startup), c.byref(p)))
        ph = w.HANDLE(p.process)
        check(k.AssignProcessToJobObject(w.HANDLE(int(job)), ph))
        if boxed:
            token = w.HANDLE()
            check(c.windll.advapi32.OpenProcessToken(ph, 8, c.byref(token)))
            try:
                value, size = w.DWORD(), w.DWORD()
                check(c.windll.advapi32.GetTokenInformation(token, 29, c.byref(value), 4, c.byref(size)))
                if value.value != 1:
                    raise PermissionError("AppContainer unavailable")
            finally:
                k.CloseHandle(token)
        reader.start()
        os.close(write)
        write = None
        deadline = time.monotonic()+seconds
        while (status := control()) == "paused":
            time.sleep(.12)
            deadline = time.monotonic()+seconds
        if status != "running":
            raise InterruptedError("stopped")
        check(k.ResumeThread(w.HANDLE(p.thread)) != -1)
        while k.WaitForSingleObject(ph, 100) == 258:
            status = control()
            if status == "paused":
                check(c.windll.ntdll.NtSuspendProcess(ph) == 0)
                began = time.monotonic()
                while status == "paused":
                    time.sleep(.12)
                    status = control()
                deadline += time.monotonic()-began
                check(c.windll.ntdll.NtResumeProcess(ph) == 0)
            if status != "running":
                raise InterruptedError("stopped")
            if time.monotonic() > deadline or len(out) > 1048576:
                raise TimeoutError("job budget exceeded")
        reader.join(2)
        exit_code = w.DWORD()
        check(k.GetExitCodeProcess(ph, c.byref(exit_code)))
        if len(out) > 1048576 or reader.is_alive():
            raise ValueError("output budget exceeded")
        return exit_code.value, out.decode("utf-8", "replace")
    finally:
        if p.process:
            k.TerminateProcess(w.HANDLE(p.process), 1)
            k.WaitForSingleObject(w.HANDLE(p.process), 3000)
            k.CloseHandle(w.HANDLE(p.thread))
            k.CloseHandle(w.HANDLE(p.process))
        job.Close()
        if attr is not None:
            k.DeleteProcThreadAttributeList(attr)
        if runtime_granted and sid_str:
            with _ACL_LOCK:
                revoke(runtime_granted, sid_str)
        if sid.value:
            c.windll.advapi32.FreeSid(sid)
            c.windll.userenv.DeleteAppContainerProfile(name)
        if write is not None:
            os.close(write)
        if reader.is_alive():
            reader.join(2)
        os.close(read)
        os.close(sink)
