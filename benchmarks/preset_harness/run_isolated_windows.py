"""Run the preset harness in a throwaway environment on Windows, without elevation.

    python run_isolated_windows.py --commit <sha> [--python <path to a Python 3.12>]

What it does (and the harness does not do by itself):

1. Copies only what the run needs from the given commit (``git archive``: ``pyproject.toml``,
   ``README.md``, ``LICENSE``, ``src/`` and ``benchmarks/preset_harness/``) into a new temporary
   folder, so nothing of the working tree (uncommitted changes, notes, credentials files) comes
   along.
2. Checks the extracted evaluator files against ``reviewed_sha256.json`` (the harness checks again).
3. Creates a fresh virtual environment there and installs ``requirements.lock`` (exact versions,
   checked by hash, wheels only) and the copied isitright. This is the only step that uses the
   network. It runs before the evaluator code, **outside** the AppContainer.
4. Runs ``run_harness.py`` inside a Windows AppContainer whose profile is made for this execution:
   a process with no network capability and with access to files whose ACL names the container,
   here the temporary folder. The environment it receives holds only ``SystemRoot``, ``PATH``,
   ``PYTHONPATH``, ``PYTHONUTF8`` and the temporary folder as ``TEMP``, ``TMP``, ``USERPROFILE``,
   ``LOCALAPPDATA`` and ``APPDATA`` (so no credentials, API keys or tokens). The process is not
   elevated, inherits only its two output handles, and a job object kills it after the time limit
   or above the memory limit.
5. Writes ``results.json``, ``summary.md`` and ``run-info.json`` into a new ``results-<commit>/``
   directory beside this file (one that exists is refused), and deletes the temporary folder and
   the AppContainer profile.

An AppContainer is an operating-system boundary for network and files; it is not a virtual
machine, and it has not been formally verified here. It does not limit CPU. The dependencies are
installed with the user's own permissions, so the hashes show that they are the locked files, not
that they are harmless. This is a utility for these reviewed files, not a sandbox for untrusted
code. If a restriction cannot be established, the script stops without running the evaluator code.
Every execution of the evaluator code needs the repository owner's authorization.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
NEEDED = ["pyproject.toml", "README.md", "LICENSE", "src", "benchmarks/preset_harness"]

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
userenv = ctypes.WinDLL("userenv", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
PSID = ctypes.c_void_p
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
CREATE_NO_WINDOW = 0x08000000
CREATE_SUSPENDED = 0x00000004
PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
WAIT_FAILED = 0xFFFFFFFF
WAIT_TIMEOUT = 0x102
LIMIT_PROCESS_MEMORY = 0x100
LIMIT_KILL_ON_JOB_CLOSE = 0x2000
STARTF_USESTDHANDLES = 0x100
HANDLE_FLAG_INHERIT = 1


class SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [
        ("AppContainerSid", PSID),
        ("Capabilities", ctypes.c_void_p),
        ("CapabilityCount", wintypes.DWORD),
        ("Reserved", wintypes.DWORD),
    ]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
    ]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
    ]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class BASIC_LIMITS(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class EXTENDED_LIMITS(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", BASIC_LIMITS), ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def declare(dll: ctypes.WinDLL, name: str, result: type, *arguments: type) -> None:
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = list(arguments)


# handles and pointers are 64 bits wide: without these ctypes would pass them as C ints
declare(kernel32, "CreateFileW", wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD,
        wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
declare(kernel32, "CreateJobObjectW", wintypes.HANDLE, ctypes.c_void_p, wintypes.LPCWSTR)
declare(kernel32, "SetHandleInformation", wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD,
        wintypes.DWORD)
declare(kernel32, "SetInformationJobObject", wintypes.BOOL, wintypes.HANDLE, ctypes.c_int,
        ctypes.c_void_p, wintypes.DWORD)
declare(kernel32, "AssignProcessToJobObject", wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE)
declare(kernel32, "ResumeThread", wintypes.DWORD, wintypes.HANDLE)
declare(kernel32, "WaitForSingleObject", wintypes.DWORD, wintypes.HANDLE, wintypes.DWORD)
declare(kernel32, "TerminateProcess", wintypes.BOOL, wintypes.HANDLE, wintypes.UINT)
declare(kernel32, "GetExitCodeProcess", wintypes.BOOL, wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD))
declare(kernel32, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
declare(kernel32, "LocalFree", ctypes.c_void_p, ctypes.c_void_p)
declare(advapi32, "FreeSid", ctypes.c_void_p, PSID)


def require(ok: object, what: str) -> None:
    if not ok:
        raise OSError(f"{what} failed: Windows error {ctypes.get_last_error()}")


def create_container(name: str) -> tuple[PSID, str]:
    """A new AppContainer profile. A name that exists already is an error, not reused."""
    sid = PSID()
    hr = userenv.CreateAppContainerProfile(name, name, name, None, 0, ctypes.byref(sid))
    if hr != 0:
        raise OSError(f"cannot create the AppContainer profile: {hr & 0xFFFFFFFF:#x}")
    text = wintypes.LPWSTR()
    if not advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)):
        userenv.DeleteAppContainerProfile(name)
        raise OSError("cannot read the AppContainer SID")
    value = str(text.value)
    kernel32.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    return sid, value


def run_in_container(
    command: list[str], *, sid: PSID, sid_text: str, cwd: Path, folder: Path, env: dict[str, str],
    timeout: float, memory_mb: int, stdout: Path, stderr: Path,
) -> int:
    """Run ``command`` in the AppContainer with ``folder`` as its writable place. Every handle is
    closed, and a process that was started is ended, however this returns."""
    subprocess.run(
        ["icacls", str(folder), "/grant", f"*{sid_text}:(OI)(CI)M", "/T", "/C", "/Q"],
        check=True, capture_output=True,
    )
    handles: list[int] = []
    attributes = None
    job = None
    info = PROCESS_INFORMATION()
    finished = False
    try:
        # the container may write only to files it was given: open the two output files here
        for path in (stdout, stderr):
            path.write_text("", encoding="utf-8")
            subprocess.run(["icacls", str(path), "/grant", f"*{sid_text}:(M)", "/Q"],
                           check=True, capture_output=True)
            handle = kernel32.CreateFileW(str(path), 0x40000000, 3, None, 2, 0x80, None)
            require(handle not in (None, INVALID_HANDLE_VALUE), "CreateFileW")
            handles.append(handle)
            require(
                kernel32.SetHandleInformation(handle, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT),
                "SetHandleInformation",
            )
        size = ctypes.c_size_t()
        kernel32.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        require(
            kernel32.InitializeProcThreadAttributeList(buffer, 2, 0, ctypes.byref(size)),
            "InitializeProcThreadAttributeList",
        )
        attributes = buffer
        capabilities = SECURITY_CAPABILITIES(sid, None, 0, 0)  # no capability: no network access
        inherited = (wintypes.HANDLE * len(handles))(*handles)  # nothing else is inherited
        for attribute, value in (
            (PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES, capabilities),
            (PROC_THREAD_ATTRIBUTE_HANDLE_LIST, inherited),
        ):
            require(
                kernel32.UpdateProcThreadAttribute(
                    attributes, 0, ctypes.c_size_t(attribute), ctypes.byref(value),
                    ctypes.c_size_t(ctypes.sizeof(value)), None, None,
                ),
                "UpdateProcThreadAttribute",
            )
        job = kernel32.CreateJobObjectW(None, None)
        require(job, "CreateJobObjectW")
        limits = EXTENDED_LIMITS()
        limits.BasicLimitInformation.LimitFlags = LIMIT_PROCESS_MEMORY | LIMIT_KILL_ON_JOB_CLOSE
        limits.ProcessMemoryLimit = memory_mb * 1024 * 1024
        require(
            kernel32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)),
            "SetInformationJobObject",
        )
        block = "".join(f"{k}={v}\0" for k, v in env.items()) + "\0"
        data = block.encode("utf-16-le")
        environment = ctypes.create_string_buffer(data, len(data) + 2)  # a double NUL ends it
        startup = STARTUPINFOEXW()
        startup.StartupInfo.cb = ctypes.sizeof(startup)
        startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES
        startup.StartupInfo.hStdOutput, startup.StartupInfo.hStdError = handles
        startup.StartupInfo.hStdInput = None
        startup.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
        require(
            kernel32.CreateProcessW(
                None, ctypes.create_unicode_buffer(subprocess.list2cmdline(command)), None, None,
                True,
                EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW
                | CREATE_SUSPENDED,
                environment, str(cwd), ctypes.byref(startup), ctypes.byref(info),
            ),
            "CreateProcessW",
        )
        # suspended until it is inside the job: it never runs without the limits
        require(kernel32.AssignProcessToJobObject(job, info.hProcess), "AssignProcessToJobObject")
        require(kernel32.ResumeThread(info.hThread) != 0xFFFFFFFF, "ResumeThread")
        waited = kernel32.WaitForSingleObject(info.hProcess, int(timeout * 1000))
        require(waited != WAIT_FAILED, "WaitForSingleObject")
        if waited == WAIT_TIMEOUT:
            return 124
        code = wintypes.DWORD()
        require(kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code)), "GetExitCodeProcess")
        finished = True
        return int(code.value)
    finally:
        if info.hProcess:
            if not finished:
                kernel32.TerminateProcess(info.hProcess, 1)
                kernel32.WaitForSingleObject(info.hProcess, 10_000)
            kernel32.CloseHandle(info.hThread)
            kernel32.CloseHandle(info.hProcess)
        if job:
            kernel32.CloseHandle(job)  # ends anything still in the job
        for handle in handles:
            kernel32.CloseHandle(handle)
        if attributes is not None:
            kernel32.DeleteProcThreadAttributeList(attributes)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--commit", required=True, help="the isitright commit to run (a full SHA)")
    parser.add_argument("--python", default=sys.executable, help="Python 3.12 to build the venv from")
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--memory-mb", type=int, default=2048)
    parser.add_argument("--keep", action="store_true", help="keep the temporary folder")
    parser.add_argument(
        "--out", type=Path, help="the new directory for the results (default: results-<commit>)"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="prepare everything and run the harness's --dry-run (no evaluator code is imported)",
    )
    args = parser.parse_args()
    if sys.platform != "win32":
        sys.exit("this script is for Windows (AppContainer)")
    tree = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain"], capture_output=True, text=True)
    commit = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "--verify", f"{args.commit}^{{commit}}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    suffix = "-dry-run" if args.dry_run else ""
    target = args.out or HERE / f"results-{commit[:12]}{suffix}"
    if target.exists():  # a recorded run is evidence: never overwritten
        sys.exit(f"{target} exists: give another --out")
    root = Path(tempfile.mkdtemp(prefix="isitright-harness-run-", dir=os.environ.get("TEMP")))
    source = root / "source"
    source.mkdir()
    print(f"temporary folder: {root}")
    profile = f"isitright-preset-{uuid.uuid4().hex}"  # one per execution
    sid: PSID | None = None
    try:
        # 1. only what the run needs, from the commit
        archive = subprocess.run(
            ["git", "-C", str(REPO), "archive", "--format=tar", commit, "--", *NEEDED],
            capture_output=True, check=True,
        ).stdout
        tar_path = root / "source.tar"
        tar_path.write_bytes(archive)
        with tarfile.open(tar_path) as tar:
            tar.extractall(source, filter="data")
        harness = source / "benchmarks" / "preset_harness"
        # 2. the reviewed evaluator files, before anything is installed or run
        reviewed = json.loads((harness / "reviewed_sha256.json").read_text("utf-8"))["extracted"]
        for name, expected in reviewed.items():
            if sha256(harness / "extracted" / name) != expected:
                sys.exit(f"extracted/{name} is not the reviewed file: stopping before any install")
        # 3. a fresh environment with the locked requirements (the only network use)
        venv = root / "venv"
        subprocess.run([args.python, "-m", "venv", str(venv)], check=True)
        python = venv / "Scripts" / "python.exe"
        pip = [str(python), "-m", "pip", "install", "--disable-pip-version-check", "-q"]
        subprocess.run([*pip, "--require-hashes", "--only-binary", ":all:",
                        "-r", str(harness / "requirements.lock")], check=True)
        # built with the locked build backend, and nothing resolved beside the lock file
        subprocess.run([*pip, "--no-deps", "--no-build-isolation", str(source)], check=True)
        # A Microsoft Store Python's venv launcher cannot start the real interpreter from inside
        # the container, so the container runs the real interpreter itself with the venv's
        # packages on its path (the same packages, from the same fresh environment).
        base = subprocess.run(
            [args.python, "-c", "import sys; print(sys.base_prefix)"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        interpreter = Path(base) / "python.exe"
        site = venv / "Lib" / "site-packages"
        # 4. the evaluator code runs only in the container, with nothing but what it needs
        temp = root / "tmp"
        temp.mkdir()
        env = {
            "SystemRoot": os.environ["SystemRoot"],
            "PATH": f"{base};{os.environ['SystemRoot']}\\System32",
            "PYTHONPATH": str(site),
            # the container's startup needs these set; all of them point into the temporary folder
            "TEMP": str(temp),
            "TMP": str(temp),
            "USERPROFILE": str(temp),
            "LOCALAPPDATA": str(temp),
            "APPDATA": str(temp),
            "PYTHONUTF8": "1",
        }
        out = root / "results"
        out.mkdir()
        command = [
            str(interpreter), str(harness / "run_harness.py"),
            "--source-commit", commit,
            "--source-tree-changes", "",
            "--out", str(out),
            *(["--dry-run"] if args.dry_run else []),
        ]
        # the precautions, checked from inside the container before any evaluator code runs
        check = (
            "import os, socket, sys\n"
            "bad = []\n"
            "for target in (('1.1.1.1', 53), ('8.8.8.8', 53)):\n"
            "    try:\n"
            "        socket.create_connection(target, timeout=3).close(); bad.append('network ' + target[0])\n"
            "    except OSError:\n"
            "        pass\n"
            "for path in sys.argv[1:]:\n"
            "    try:\n"
            "        os.listdir(path); bad.append('readable ' + path)\n"
            "    except OSError:\n"
            "        pass\n"
            "print('precautions hold' if not bad else 'PRECAUTIONS FAIL: ' + ', '.join(bad))\n"
            "sys.exit(1 if bad else 0)\n"
        )
        outside = [str(Path.home()), str(REPO), os.environ.get("SystemDrive", "C:") + "\\Users"]
        sid, sid_text = create_container(profile)
        probe = run_in_container(
            [str(interpreter), "-c", check, *outside], sid=sid, sid_text=sid_text, cwd=root,
            folder=root, env=env,
            timeout=60, memory_mb=256, stdout=root / "precheck.txt", stderr=root / "precheck-err.txt",
        )
        print((root / "precheck.txt").read_text("utf-8", errors="replace").strip())
        if probe != 0:
            print("the isolation precautions do not hold: stopping before the evaluator code runs")
            return 125
        print("running the harness in an AppContainer (no network, no personal files) ...")
        started = time.monotonic()
        code = run_in_container(
            command, sid=sid, sid_text=sid_text, cwd=harness, folder=root, env=env,
            timeout=args.timeout,
            memory_mb=args.memory_mb, stdout=root / "stdout.txt", stderr=root / "stderr.txt",
        )
        print(f"exit code {code} after {time.monotonic() - started:.1f} s")
        print((root / "stdout.txt").read_text("utf-8", errors="replace")[-1500:])
        if code != 0:
            print("stderr:", (root / "stderr.txt").read_text("utf-8", errors="replace")[-3000:])
            return code
        # 5. the results, into a new directory
        target.mkdir(parents=True)
        for name in ("results.json", "summary.md"):
            shutil.copy2(out / name, target / name)
        (target / "run-info.json").write_text(
            json.dumps(
                {
                    "isitright_commit": commit,
                    "checkout_had_uncommitted_changes_when_started": bool(tree.stdout.strip()),
                    "isolation": "Windows AppContainer without network capability, folder ACL, "
                                 "clean environment, job object limits (not a virtual machine)",
                    "timeout_seconds": args.timeout,
                    "memory_limit_mb": args.memory_mb,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"results copied to {target}")
        return 0
    finally:
        if sid is not None:
            advapi32.FreeSid(sid)
            userenv.DeleteAppContainerProfile(profile)
        if not args.keep:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
