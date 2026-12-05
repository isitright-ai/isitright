"""``tools/check_wheel.py``: a built wheel, installed into a fresh environment, agrees with the
intended version in every place the version is read.

The places are the wheel's file name and ``METADATA``, the installed distribution's metadata,
``isitright.__version__`` and the output of the installed ``isitright --version``. The intended
version is the one in ``src/isitright/__about__.py`` (or ``--expect``), and the top heading of
``CHANGELOG.md`` has to name the same release. The tests that build a wheel need ``uv``.
"""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "check_wheel.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_wheel", TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_wheel"] = module
    spec.loader.exec_module(module)
    return module


def _intended() -> str:
    text = (ROOT / "src" / "isitright" / "__about__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    assert match is not None
    return match.group(1)


def _fake_wheel(directory: Path, version: str, metadata_version: str | None = None) -> Path:
    wheel = directory / f"isitright-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(
            f"isitright-{version}.dist-info/METADATA",
            f"Metadata-Version: 2.4\nName: isitright\nVersion: {metadata_version or version}\n",
        )
    return wheel


def test_the_version_is_read_from_the_wheel_name_and_metadata(tmp_path: Path) -> None:
    check = _load()
    wheel = _fake_wheel(tmp_path, "1.2.3", metadata_version="1.2.4")
    assert check.wheel_name_version(wheel) == "1.2.3"
    assert check.wheel_metadata_version(wheel) == "1.2.4"


def test_the_top_changelog_heading_gives_the_release_it_names() -> None:
    check = _load()
    assert check.changelog_version(
        "# Changelog\n\n## 2.4.0.dev0 - Hardening\n\n## 2.3.1 - x\n"
    ) == ("2.4.0.dev0")
    assert check.changelog_version("# Changelog\n\nno heading\n") is None


@pytest.mark.parametrize(
    ("name", "metadata", "changelog", "expected_in_problem"),
    [
        ("2.4.0", "2.4.0", "2.4.0", None),
        ("2.4.0", "2.4.1", "2.4.0", "METADATA"),
        ("2.4.1", "2.4.0", "2.4.0", "file name"),
        ("2.4.0", "2.4.0", "2.3.1", "CHANGELOG.md"),
    ],
)
def test_static_disagreements_are_named(
    tmp_path: Path, name: str, metadata: str, changelog: str, expected_in_problem: str | None
) -> None:
    check = _load()
    wheel = _fake_wheel(tmp_path, name, metadata_version=metadata)
    problems = check.static_problems(wheel, expected="2.4.0", changelog=changelog)
    if expected_in_problem is None:
        assert problems == []
    else:
        assert any(expected_in_problem in p for p in problems), problems


def test_a_package_imported_from_outside_the_new_environment_is_refused(tmp_path: Path) -> None:
    """The versions read in the environment would then be the checkout's, not the wheel's."""
    check = _load()
    inside = tmp_path / "env" / "Lib" / "site-packages" / "isitright" / "__init__.py"
    check.require_import_from(str(inside), tmp_path)
    with pytest.raises(RuntimeError, match="not from the wheel"):
        check.require_import_from(str(ROOT / "src" / "isitright" / "__init__.py"), tmp_path)


def test_a_folder_reached_through_a_link_is_the_same_environment(tmp_path: Path) -> None:
    """On macOS the temporary folder is a link (``/var`` is ``/private/var``): the package is
    imported from the resolved path, which is inside the environment all the same."""
    real = tmp_path / "real"
    (real / "env" / "site-packages" / "isitright").mkdir(parents=True)
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available")
    inside = real / "env" / "site-packages" / "isitright" / "__init__.py"
    _load().require_import_from(str(inside), link)


def test_a_wheel_that_disagrees_with_the_intended_version_is_not_installed(tmp_path: Path) -> None:
    """Nothing is installed when the wheel already disagrees: the failure names the wheel."""
    wheel = _fake_wheel(tmp_path, "0.0.1")
    result = subprocess.run(
        [sys.executable, str(TOOL), str(tmp_path)],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=120,
    )
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert f"wheel file name says '0.0.1', intended '{_intended()}'" in result.stdout
    assert "the wheel was not installed" in result.stdout
    assert wheel.exists()


def _build(tmp_path: Path) -> Path:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not installed")
    out = tmp_path / "dist"
    done = subprocess.run(
        [uv, "build", "--wheel", "--out-dir", str(out)],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=600,
    )
    assert done.returncode == 0, done.stderr
    return next(out.glob("isitright-*.whl"))


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _build(tmp_path_factory.mktemp("built"))


def _run(wheel_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(TOOL), str(wheel_dir), *args],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=600,
    )


def test_a_built_wheel_installed_in_a_fresh_environment_agrees_everywhere(built: Path) -> None:
    result = _run(built.parent)
    assert result.returncode == 0, (result.stdout, result.stderr)
    intended = _intended()
    for place in (
        "wheel file name",
        "wheel METADATA",
        "installed metadata",
        "isitright.__version__",
        "isitright --version",
        "CHANGELOG.md",
    ):
        assert place in result.stdout, (place, result.stdout)
    assert result.stdout.count(intended) >= 6, result.stdout


def test_a_different_intended_version_fails_and_names_what_it_found(built: Path) -> None:
    result = _run(built.parent, "--expect", "9.9.9")
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "9.9.9" in result.stdout + result.stderr
    assert _intended() in result.stdout + result.stderr


def test_a_wheel_whose_code_disagrees_with_its_metadata_fails(tmp_path: Path, built: Path) -> None:
    """The metadata and the file name say the intended version, ``__about__.py`` inside the wheel
    does not: the installed ``__version__`` and the CLI show it."""
    intended = _intended()
    tampered_dir = tmp_path / "tampered"
    tampered_dir.mkdir()
    tampered = tampered_dir / built.name
    with zipfile.ZipFile(built) as source, zipfile.ZipFile(tampered, "w") as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "isitright/__about__.py":
                data = data.replace(intended.encode(), b"0.0.1")
            target.writestr(item, data)
    result = _run(tampered_dir)
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "FAIL isitright.__version__: 0.0.1" in result.stdout, result.stdout
    assert "FAIL isitright --version: 0.0.1" in result.stdout, result.stdout
    assert f"ok   installed metadata: {intended}" in result.stdout, result.stdout


@pytest.mark.parametrize(
    "text",
    [
        "# Changelog\n\n## Unreleased\n\nPending.\n\n## 2.4.0.dev0 - Previous release\n",
        "# Changelog\n\n## 2.4.0.dev0\n\n## 2.3.1 - x\n",
        "# Changelog\n\n##\tUnreleased\n\n## 2.4.0.dev0 - Previous release\n",
        "# Changelog\n\n##\n\n## 2.4.0.dev0 - Previous release\n",
        "# Changelog\n\n## 2.4.0.dev0 Hardening\n",
        "# Changelog\n\n## Release 2.4.0.dev0 - Hardening\n",
    ],
)
def test_a_top_heading_that_is_not_a_release_heading_names_no_release(text: str) -> None:
    """Only the first ``##`` heading counts, and it has to read ``## X.Y.Z[.devN] - Title``."""
    assert _load().changelog_version(text) is None


def test_a_file_that_is_not_a_wheel_fails_with_a_diagnostic_not_a_traceback(
    tmp_path: Path,
) -> None:
    (tmp_path / "isitright-2.4.0-py3-none-any.whl").write_text("not a zip", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(TOOL), str(tmp_path), "--expect", "2.4.0"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=120,
    )
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "FAIL isitright-2.4.0-py3-none-any.whl cannot be read" in result.stdout
    assert "Traceback" not in result.stderr


def _tiny_wheel(directory: Path, version: str) -> Path:
    """A complete ``isitright`` wheel with a console script, small enough to install in a second."""
    wheel = directory / f"isitright-{version}-py3-none-any.whl"
    info = f"isitright-{version}.dist-info"
    files = {
        "isitright/__init__.py": (
            f'__version__ = "{version}"\n\n\ndef main() -> None:\n'
            f'    print("isitright {version}")\n'
        ),
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: isitright\nVersion: {version}\n",
        f"{info}/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        ),
        f"{info}/entry_points.txt": "[console_scripts]\nisitright = isitright:main\n",
        f"{info}/RECORD": "",
    }
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return wheel


def test_a_wheel_given_by_a_relative_path_is_installed(tmp_path: Path) -> None:
    """The install runs from another folder, so a relative ``dist`` must not be handed to pip as
    it is (this is how CI calls the tool)."""
    version = "2.4.0"
    dist = tmp_path / "dist"
    dist.mkdir()
    _tiny_wheel(dist, version)
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(f"# Changelog\n\n## {version} - Test\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(TOOL), "dist", "--expect", version, "--changelog", str(changelog)],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=600,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.count("ok   ") == 6, result.stdout


def test_the_wheel_is_installed_even_when_the_parent_environment_has_the_same_version(
    tmp_path: Path,
) -> None:
    """If pip could see the parent's copy it would skip the install, and the versions read would be
    the parent's. The package imported afterwards has to be the one in the fresh environment."""
    import venv

    version = "2.4.0"
    wheel = _tiny_wheel(tmp_path, version)
    parent = tmp_path / "parent"
    venv.EnvBuilder(with_pip=True, clear=True).create(parent)
    scripts = parent / ("Scripts" if sys.platform == "win32" else "bin")
    python = str(scripts / ("python.exe" if sys.platform == "win32" else "python"))
    subprocess.run(
        [python, "-m", "pip", "install", "--no-deps", "--no-index", "--quiet", str(wheel)],
        check=True,
        capture_output=True,
        timeout=600,
    )
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(f"# Changelog\n\n## {version} - Test\n", encoding="utf-8")
    result = subprocess.run(
        [python, str(TOOL), str(tmp_path), "--expect", version, "--changelog", str(changelog)],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=600,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.count("ok   ") == 6, result.stdout
