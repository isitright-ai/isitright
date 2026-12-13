"""Run the preset harness in a throwaway environment on Windows, without elevation.

    python run_isolated_windows.py --commit <sha> [--python <path to a Python 3.12>]

What it does (and the harness does not do by itself):

1. Copies only what the run needs from the given commit (``git archive``: ``pyproject.toml``,
   ``README.md``, ``LICENSE*``, ``src/`` and ``benchmarks/preset_harness/``) into a new temporary
   folder, so nothing of the working tree (uncommitted changes, notes, credentials files) comes
   along.
2. Creates a fresh virtual environment there and installs the pinned requirements and the copied
   isitright. This is the only step that uses the network, and it runs before the evaluator code.
3. Checks the extracted evaluator files against ``reviewed_sha256.json`` (the harness checks again).
4. Runs ``run_harness.py`` inside a Windows AppContainer: a process with no network capability and
   with access only to files whose ACL names the container, here the temporary folder. The
   environment it receives holds only ``SystemRoot``, ``PATH`` and the temporary folder as
   ``TEMP``, ``TMP``, ``USERPROFILE``, ``LOCALAPPDATA`` and ``APPDATA`` (so no credentials, API
   keys or tokens), the process is not elevated, and a job object kills it after
   the time limit or above the memory limit.
5. Copies ``results.json`` and ``summary.md`` into ``benchmarks/preset_harness/results/`` of the
   checkout it was started from, and deletes the temporary folder and the AppContainer profile.

An AppContainer is an operating-system boundary for network and files; it is not a virtual
machine. It does not limit CPU, and a local administrator could open the folder. It is the
isolation this procedure accepts. If any precaution cannot be set up, the script stops without
running the evaluator code.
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
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PROFILE = "isitright-preset-harness"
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


def container_sid() -> tuple[PSID, str]:
    sid = PSID()
    hr = userenv.CreateAppContainerProfile(PROFILE, PROFILE, PROFILE, None, 0, ctypes.byref(sid))
    if (hr & 0xFFFFFFFF) == 0x800700B7:  # the profile exists from an earlier run
        hr = userenv.DeriveAppContainerSidFromAppContainerName(PROFILE, ctypes.byref(sid))
    if hr != 0:
        raise OSError(f"cannot create the AppContainer profile: {hr & 0xFFFFFFFF:#x}")
    text = wintypes.LPWSTR()
    advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text))
    return sid, str(text.value)


def run_in_container(
    command: list[str], *, cwd: Path, folder: Path, env: dict[str, str], timeout: float, memory_mb: int,
    stdout: Path, stderr: Path,
) -> int:
    """Run ``command`` in the AppContainer with ``folder`` as its only writable place."""
    sid, sid_text = container_sid()
    subprocess.run(
        ["icacls", str(folder), "/grant", f"*{sid_text}:(OI)(CI)M", "/T", "/C", "/Q"],
        check=True, capture_output=True,
    )
    capabilities = SECURITY_CAPABILITIES(sid, None, 0, 0)  # no capability: no network access
    size = ctypes.c_size_t()
    kernel32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
    attributes = ctypes.create_string_buffer(size.value)
    if not kernel32.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)):
        raise OSError("InitializeProcThreadAttributeList failed")
    if not kernel32.UpdateProcThreadAttribute(
        attributes, 0, PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
        ctypes.byref(capabilities), ctypes.sizeof(capabilities), None, None,
    ):
        raise OSError("UpdateProcThreadAttribute failed")
    block = "".join(f"{k}={v}\0" for k, v in env.items()) + "\0"
    data = block.encode("utf-16-le")
    environment = ctypes.create_string_buffer(data, len(data) + 2)  # a double NUL ends the block
    # the container may write only to files it was given: open the two output files here
    handles = []
    for path in (stdout, stderr):
        path.write_text("", encoding="utf-8")
        subprocess.run(["icacls", str(path), "/grant", f"*{sid_text}:(M)", "/Q"],
                       check=True, capture_output=True)
        handle = kernel32.CreateFileW(str(path), 0x40000000, 3, None, 2, 0x80, None)
        kernel32.SetHandleInformation(handle, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT)
        handles.append(handle)
    startup = STARTUPINFOEXW()
    startup.StartupInfo.cb = ctypes.sizeof(startup)
    startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES
    startup.StartupInfo.hStdOutput, startup.StartupInfo.hStdError = handles
    startup.StartupInfo.hStdInput = None
    startup.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
    info = PROCESS_INFORMATION()
    ok = kernel32.CreateProcessW(
        None, ctypes.create_unicode_buffer(subprocess.list2cmdline(command)), None, None, True,
        EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW | CREATE_SUSPENDED,
        environment, str(cwd), ctypes.byref(startup), ctypes.byref(info),
    )
    if not ok:
        raise OSError(f"CreateProcess failed: {ctypes.get_last_error()}")
    job = kernel32.CreateJobObjectW(None, None)
    limits = EXTENDED_LIMITS()
    limits.BasicLimitInformation.LimitFlags = LIMIT_PROCESS_MEMORY | LIMIT_KILL_ON_JOB_CLOSE
    limits.ProcessMemoryLimit = memory_mb * 1024 * 1024
    kernel32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
    kernel32.AssignProcessToJobObject(job, info.hProcess)
    kernel32.ResumeThread(info.hThread)
    if kernel32.WaitForSingleObject(info.hProcess, int(timeout * 1000)) == WAIT_TIMEOUT:
        kernel32.TerminateProcess(info.hProcess, 1)
        return 124
    code = wintypes.DWORD()
    kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    for handle in handles:
        kernel32.CloseHandle(handle)
    return int(code.value)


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
    root = Path(tempfile.mkdtemp(prefix="isitright-harness-run-", dir=os.environ.get("TEMP")))
    source = root / "source"
    source.mkdir()
    print(f"temporary folder: {root}")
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
        # 3. the reviewed evaluator files, before anything is installed or run
        reviewed = json.loads((harness / "reviewed_sha256.json").read_text("utf-8"))["extracted"]
        for name, expected in reviewed.items():
            if sha256(harness / "extracted" / name) != expected:
                sys.exit(f"extracted/{name} is not the reviewed file: stopping before any install")
        # 2. a fresh environment with the pinned requirements (the only network use)
        venv = root / "venv"
        subprocess.run([args.python, "-m", "venv", str(venv)], check=True)
        python = venv / "Scripts" / "python.exe"
        subprocess.run([str(python), "-m", "pip", "install", "--disable-pip-version-check", "-q",
                        "-r", str(harness / "requirements.txt")], check=True)
        subprocess.run([str(python), "-m", "pip", "install", "--disable-pip-version-check", "-q",
                        str(source)], check=True)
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
        probe = run_in_container(
            [str(interpreter), "-c", check, *outside], cwd=root, folder=root, env=env,
            timeout=60, memory_mb=256, stdout=root / "precheck.txt", stderr=root / "precheck-err.txt",
        )
        print((root / "precheck.txt").read_text("utf-8", errors="replace").strip())
        if probe != 0:
            print("the isolation precautions do not hold: stopping before the evaluator code runs")
            return 125
        print("running the harness in an AppContainer (no network, no personal files) ...")
        started = time.monotonic()
        code = run_in_container(
            command, cwd=harness, folder=root, env=env, timeout=args.timeout,
            memory_mb=args.memory_mb, stdout=root / "stdout.txt", stderr=root / "stderr.txt",
        )
        print(f"exit code {code} after {time.monotonic() - started:.1f} s")
        print((root / "stdout.txt").read_text("utf-8", errors="replace")[-1500:])
        if code != 0:
            print("stderr:", (root / "stderr.txt").read_text("utf-8", errors="replace")[-3000:])
            return code
        # 5. the results, into the checkout this script was started from
        target = HERE / ("results-dry-run" if args.dry_run else "results")
        target.mkdir(exist_ok=True)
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
        if not args.keep:
            userenv.DeleteAppContainerProfile(PROFILE)
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
