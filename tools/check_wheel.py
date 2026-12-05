"""Check that a built wheel, installed into a fresh environment, has the intended version.

    python tools/check_wheel.py dist                  # intended: src/isitright/__about__.py
    python tools/check_wheel.py dist --expect 2.4.0   # intended: given (a release tag, say)

The version is read in six places, and all of them have to equal the intended one:

* the wheel's file name and the ``Version`` in its ``METADATA`` (read from the archive);
* the top heading of ``CHANGELOG.md`` (``## X.Y.Z[.devN] - Title``), the other place a release
  changes;
* the installed distribution's metadata (``importlib.metadata``), ``isitright.__version__`` and the
  output of the installed ``isitright --version``, in a new virtual environment that holds the wheel
  and nothing of this checkout, run from a temporary directory.

A wheel that already disagrees in the first three places is not installed. The new environment
reaches the running interpreter's site-packages for the dependencies (a ``.pth`` file, so nothing is
downloaded); its own ``site-packages`` comes first, so what is imported is the wheel, and the check
fails if ``isitright`` was imported from anywhere else.
Exit 0 when all agree, 1 when any differs (every place is printed), 2 for a usage problem.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import sysconfig
import tempfile
import venv
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ABOUT = ROOT / "src" / "isitright" / "__about__.py"
CHANGELOG = ROOT / "CHANGELOG.md"
PLACES = (
    "wheel file name",
    "wheel METADATA",
    "CHANGELOG.md",
    "installed metadata",
    "isitright.__version__",
    "isitright --version",
)


def intended_version(expect: str | None) -> str:
    """The version the wheel is meant to have: ``expect``, else the one in ``__about__.py``."""
    if expect:
        return expect
    match = re.search(r'^__version__\s*=\s*"([^"]+)"', ABOUT.read_text(encoding="utf-8"), re.M)
    if match is None:
        raise SystemExit(f"no __version__ in {ABOUT}")
    return match.group(1)


def wheel_name_version(wheel: Path) -> str:
    """The version in ``isitright-<version>-<tags>.whl``."""
    parts = wheel.name.split("-")
    if len(parts) < 5 or parts[0] != "isitright":
        raise ValueError(f"{wheel.name} is not an isitright wheel")
    return parts[1]


def wheel_metadata_version(wheel: Path) -> str:
    """The ``Version`` field of the wheel's ``METADATA``."""
    with zipfile.ZipFile(wheel) as archive:
        names = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
        if len(names) != 1:
            raise ValueError(f"{wheel.name} has {len(names)} METADATA files")
        text = archive.read(names[0]).decode("utf-8")
    match = re.search(r"^Version:\s*(\S+)\s*$", text, re.M)
    if match is None:
        raise ValueError(f"no Version in the METADATA of {wheel.name}")
    return match.group(1)


def changelog_version(text: str) -> str | None:
    """The release named by the first ``##`` heading, which must read ``## X.Y.Z[.devN] - Title``.

    None when there is no ``##`` heading, or the first one is anything else (``## Unreleased``).
    """
    first = re.search(r"^##(?:[ \t].*)?$", text, re.M)
    if first is None:
        return None
    match = re.fullmatch(r"## (\d+\.\d+\.\d+(?:\.dev\d+)?) - \S.*", first.group().rstrip())
    return match.group(1) if match else None


def static_problems(wheel: Path, *, expected: str, changelog: str | None) -> list[str]:
    """What the wheel, its metadata and the changelog say that is not ``expected``."""
    found = {
        "wheel file name": wheel_name_version(wheel),
        "wheel METADATA": wheel_metadata_version(wheel),
        "CHANGELOG.md": changelog,
    }
    return [
        f"{place} says {value!r}, intended {expected!r}"
        for place, value in found.items()
        if value != expected
    ]


def _venv_python(home: Path) -> Path:
    return home / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def _venv_script(home: Path) -> Path:
    return home / ("Scripts/isitright.exe" if sys.platform == "win32" else "bin/isitright")


def _clean_environment() -> dict[str, str]:
    """The environment of the checks: nothing that could put this checkout on the path."""
    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONHOME"}}
    env["PYTHONNOUSERSITE"] = "1"
    return env


def require_import_from(origin: str, folder: Path) -> None:
    """Fail unless ``isitright`` was imported from inside ``folder``, the new environment."""
    if folder.resolve() not in Path(origin).resolve().parents:
        raise RuntimeError(f"isitright was imported from {origin}, not from the wheel")


def installed_versions(wheel: Path) -> dict[str, str]:
    """Install ``wheel`` into a new environment and read the version three ways."""
    env = _clean_environment()
    wheel = wheel.resolve()  # pip runs from another folder
    with tempfile.TemporaryDirectory(prefix="isitright-wheel-check-") as folder:
        home = Path(folder) / "env"
        venv.EnvBuilder(system_site_packages=False, with_pip=True, clear=True).create(home)
        python = str(_venv_python(home))
        # The wheel goes in first: pip must not see an isitright of the parent
        # environment and skip the install.
        subprocess.run(
            [python, "-m", "pip", "install", "--no-deps", "--no-index", "--quiet", str(wheel)],
            check=True,
            env=env,
            cwd=folder,
            capture_output=True,
            text=True,
            timeout=600,
        )
        own = subprocess.run(
            [python, "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        # The dependencies come from the interpreter that runs this script, after the venv's own.
        (Path(own) / "zz_dependencies.pth").write_text(
            sysconfig.get_paths()["purelib"] + "\n", encoding="utf-8"
        )

        def run(*args: str) -> str:
            done = subprocess.run(
                list(args), env=env, cwd=folder, capture_output=True, text=True, timeout=300
            )
            if done.returncode != 0:
                raise RuntimeError(f"{' '.join(args)} exited {done.returncode}: {done.stderr}")
            return done.stdout.strip()

        origin = run(python, "-c", "import isitright; print(isitright.__file__)")
        require_import_from(origin, Path(folder))
        return {
            "installed metadata": run(
                python, "-c", "import importlib.metadata as m; print(m.version('isitright'))"
            ),
            "isitright.__version__": run(
                python, "-c", "import isitright; print(isitright.__version__)"
            ),
            "isitright --version": run(str(_venv_script(home)), "--version").removeprefix(
                "isitright "
            ),
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("dist", type=Path, help="a folder with one isitright wheel, or the wheel")
    parser.add_argument(
        "--expect", help="the intended version (default: src/isitright/__about__.py)"
    )
    parser.add_argument(
        "--changelog", type=Path, default=CHANGELOG, help="the changelog (default: CHANGELOG.md)"
    )
    args = parser.parse_args(argv)
    wheels = (
        [args.dist] if args.dist.suffix == ".whl" else sorted(args.dist.glob("isitright-*.whl"))
    )
    if len(wheels) != 1:
        print(f"expected one isitright wheel in {args.dist}, found {len(wheels)}", file=sys.stderr)
        return 2
    wheel = wheels[0]
    expected = intended_version(args.expect)
    print(f"intended version: {expected}")
    try:
        changelog = changelog_version(args.changelog.read_text(encoding="utf-8"))
        problems = static_problems(wheel, expected=expected, changelog=changelog)
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        print(f"FAIL {wheel.name} cannot be read: {error}")
        print("the wheel was not installed")
        return 1
    if problems:
        for problem in problems:
            print(f"FAIL {problem}")
        print("the wheel was not installed")
        return 1
    values = {
        "wheel file name": wheel_name_version(wheel),
        "wheel METADATA": wheel_metadata_version(wheel),
        "CHANGELOG.md": changelog or "",
    }
    try:
        values.update(installed_versions(wheel))
    except (RuntimeError, subprocess.SubprocessError, OSError) as error:
        detail = getattr(error, "stderr", None) or ""
        print(f"FAIL the wheel could not be installed and read: {error} {detail}".rstrip())
        return 1
    failed = False
    for place in PLACES:
        value = values[place]
        mark = "ok  " if value == expected else "FAIL"
        failed = failed or value != expected
        print(f"{mark} {place}: {value}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
