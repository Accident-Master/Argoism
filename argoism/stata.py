"""Local Stata BYOL. All launched do-files are supplied by the application."""

from hashlib import file_digest
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile

from argoism.core import Problem, canonical
from argoism.storage import atomic_write


EXECUTABLES = ("StataMP-64.exe", "StataSE-64.exe", "StataBE-64.exe", "Stata-64.exe",
               "stata-mp", "stata-se", "stata")
PROBE = 'display c(stata_version)\n'
ADAPTER_VERSION = 1


def file_sha256(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def configured_path(ledger):
    path = ledger.root / "stata-local.json"
    if not path.is_file():
        return None
    import json

    try:
        return json.loads(path.read_text(encoding="utf-8"))["executable"]
    except (OSError, ValueError, KeyError, TypeError):
        raise Problem(409, "STATA_CONFIG_INVALID", "Reset the local Stata executable setting") from None


def configure(ledger, executable):
    if executable is not None:
        validate_executable(executable)
    atomic_write(ledger.root / "stata-local.json", canonical({"executable": executable}).encode("utf-8"))


def validate_executable(value):
    path = Path(value)
    if (not path.is_absolute() or not path.is_file() or
        (os.name == "nt" and path.suffix.casefold() != ".exe") or not os.access(path, os.X_OK)):
        raise Problem(409, "STATA_EXECUTABLE_INVALID", "Select an installed Stata executable")
    return path.resolve()


def find_stata(ledger):
    for source, value in (("owner_setting", configured_path(ledger)), ("environment", os.getenv("ARGOISM_STATA"))):
        if value:
            return validate_executable(value), source
    for name in EXECUTABLES:
        if value := shutil.which(name):
            return validate_executable(value), "PATH"
    for variable in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        if parent := os.getenv(variable):
            for directory in sorted(Path(parent).glob("Stata*"), reverse=True):
                for name in EXECUTABLES:
                    if (directory / name).is_file():
                        return validate_executable(directory / name), "standard_installation"
    raise Problem(409, "STATA_NOT_FOUND", "Install Stata or select its executable in local settings")


def runtime_environment(executable, root):
    path = [str(executable.parent), os.defpath]
    environment = {"TEMP": str(root), "TMP": str(root), "TMPDIR": str(root)}
    if os.name == "nt":
        system = os.environ["SYSTEMROOT"]
        path = [str(executable.parent), str(Path(system) / "System32")]
        environment["SYSTEMROOT"] = system
    return {**environment, "PATH": os.pathsep.join(path)}


def batch(executable, root, source, *, timeout=30, invoke=None, products=()):
    """Check a fresh in-process completion signal and the expected output files."""
    nonce = secrets.token_hex(16)
    for name in ("status.txt", "task.do", "job.do", "job.log", *products):
        if (root / name).exists():
            raise Problem(409, "STATA_BATCH_NOT_FRESH", "The Stata batch directory contains an earlier output")
    wrapper = f'''clear all
set more off
capture noisily do task.do
local task_rc = _rc
local edition "`c(flavor)'"
if c(MP) local edition "MP"
else if c(SE) local edition "SE"
file open argoism_status using status.txt, write text
file write argoism_status "{nonce}" _n "`task_rc'" _n "`c(stata_version)'" _n "`edition'" _n
file close argoism_status
exit, clear
'''
    (root / "task.do").write_bytes(source.encode("utf-8"))
    (root / "job.do").write_bytes(wrapper.encode("utf-8"))
    args = [str(executable), "/e", "do", "job.do"] if os.name == "nt" else [str(executable), "-b", "do", "job.do"]
    try:
        exit_code = (invoke(args, root, timeout) if invoke else subprocess.run(
            args, cwd=root, env=runtime_environment(executable, root), timeout=timeout, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode)
    except subprocess.TimeoutExpired:
        raise Problem(408, "STATA_TIMEOUT", "Stata exceeded the batch time limit", retryable=True) from None
    except OSError:
        raise Problem(409, "STATA_LAUNCH_FAILED", "Stata could not start. Check the installation and license") from None
    try:
        signal = (root / "status.txt").read_text(encoding="ascii").splitlines()
        token, result, version, edition = signal
        return_code = int(result)
        if token != nonce or not version.replace(".", "").isdecimal() or not edition.isalpha():
            raise ValueError
    except (OSError, ValueError):
        raise Problem(409, "STATA_NO_COMPLETION", "Stata did not complete this batch. Check the license and installation") from None
    if exit_code or return_code:
        raise Problem(422, "STATA_COMMAND_FAILED", f"Stata command failed with r({return_code}), process exit {exit_code}")
    if any(not (root / name).is_file() or not (root / name).stat().st_size for name in products):
        raise Problem(409, "STATA_OUTPUT_MISSING", "Stata completed without the expected output")
    return {"version": version, "edition": edition, "process_exit": exit_code,
            "command_exit": return_code, "completion_verified": True}


def detect(ledger):
    executable, source = find_stata(ledger)
    with tempfile.TemporaryDirectory(prefix="argoism Stata ") as directory:
        result = batch(executable, Path(directory), PROBE)
    return {**result, "status": "ready", "source": source, "executable_name": executable.name,
            "binary_sha256": file_sha256(executable), "adapter_version": ADAPTER_VERSION}
