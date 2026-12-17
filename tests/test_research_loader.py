# Proposed fixture: pending owner review
"""The research pack loads an agent or a support judge from a file by its path.

A file named like an installed module (``json.py``) is the one loaded, and ``sys.path`` is the same
after loading as before. A helper module next to the file can still be imported by it.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from isitright.packs.research.external import load_agent, load_support_judge

from .research_fixtures import task

AGENT = """\
from helper_for_loader_test import LABEL

class Agent:
    label = LABEL
    def run(self, tools, task, seed):
        raise NotImplementedError

agent = Agent()
"""

JUDGE = """\
class Judge:
    label = "file-judge"
    def judge(self, claim, quote, document_text, answer, kind):
        raise NotImplementedError

judge = Judge()
"""


def _folder(tmp_path: Path, name: str, text: str) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    (folder / "json.py").write_text(text, encoding="utf-8")
    (folder / "helper_for_loader_test.py").write_text("LABEL = 'file-agent'\n", encoding="utf-8")
    return folder / "json.py"


def test_an_agent_file_named_like_a_standard_module_is_loaded_from_its_path(
    tmp_path: Path,
) -> None:
    path = _folder(tmp_path, "a", AGENT)
    before = list(sys.path)
    agent = load_agent(f"{path}:agent", task())
    assert agent.label == "file-agent"  # the file's object, not the standard json module
    assert sys.path == before


def test_a_judge_file_named_like_a_standard_module_is_loaded_from_its_path(
    tmp_path: Path,
) -> None:
    path = _folder(tmp_path, "j", JUDGE)
    before = list(sys.path)
    judge = load_support_judge(f"{path}:judge")
    assert judge.label == "file-judge"
    assert sys.path == before


def test_two_files_with_the_same_name_in_two_folders_are_two_judges(tmp_path: Path) -> None:
    first = _folder(tmp_path, "one", JUDGE)
    second = _folder(tmp_path, "two", JUDGE.replace("file-judge", "second-judge"))
    assert load_support_judge(f"{first}:judge").label == "file-judge"
    assert load_support_judge(f"{second}:judge").label == "second-judge"


def test_a_file_that_fails_to_load_leaves_sys_path_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "broken.py"
    path.write_text("raise ImportError('broken on purpose')\n", encoding="utf-8")
    before = list(sys.path)
    from isitright.packs.research.external import ExternalError

    with pytest.raises(ExternalError, match=r"cannot load agent .*broken on purpose"):
        load_agent(f"{path}:agent", task())
    assert sys.path == before


DATACLASS_AGENT = """\
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Agent:
    label: str = "dataclass-agent"
    seen: list[str] = field(default_factory=list)

    def run(self, tools, task, seed):
        raise NotImplementedError


agent = Agent()
"""

DATACLASS_JUDGE = """\
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Judge:
    label: str = "dataclass-judge"

    def judge(self, claim, quote, document_text, answer, kind):
        raise NotImplementedError
"""


def test_an_agent_and_a_judge_written_as_dataclasses_load(tmp_path: Path) -> None:
    """A dataclass looks its module up in sys.modules while the class is built."""
    (tmp_path / "dc_agent.py").write_text(DATACLASS_AGENT, encoding="utf-8")
    (tmp_path / "dc_judge.py").write_text(DATACLASS_JUDGE, encoding="utf-8")
    assert load_agent(f"{tmp_path / 'dc_agent.py'}:agent", task()).label == "dataclass-agent"
    assert load_support_judge(f"{tmp_path / 'dc_judge.py'}:Judge").label == "dataclass-judge"


def test_a_failed_load_leaves_no_module_behind(tmp_path: Path) -> None:
    from isitright.packs.research.external import ExternalError

    (tmp_path / "helper_of_broken.py").write_text("VALUE = 1\n", encoding="utf-8")
    path = tmp_path / "broken_after_import.py"
    path.write_text(
        "import helper_of_broken\nraise ImportError('broken on purpose')\n", encoding="utf-8"
    )
    before = set(sys.modules)
    with pytest.raises(ExternalError, match="broken on purpose"):
        load_agent(f"{path}:agent", task())
    assert set(sys.modules) - before == set()


HELPER_USER = """\
from helper import LABEL


class Judge:
    label = LABEL

    def judge(self, claim, quote, document_text, answer, kind):
        raise NotImplementedError


judge = Judge()
"""


def test_each_folder_imports_its_own_helper(tmp_path: Path) -> None:
    """Two folders, a json.py and a helper.py in each, the helpers different: each judge gets
    the helper next to it, and neither helper is left in sys.modules."""
    for name in ("a", "b"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "json.py").write_text(HELPER_USER, encoding="utf-8")
        (folder / "helper.py").write_text(f"LABEL = {name!r}\n", encoding="utf-8")
    assert load_support_judge(f"{tmp_path / 'a' / 'json.py'}:judge").label == "a"
    assert load_support_judge(f"{tmp_path / 'b' / 'json.py'}:judge").label == "b"
    assert load_support_judge(f"{tmp_path / 'a' / 'json.py'}:judge").label == "a"
    assert "helper" not in sys.modules


def test_a_late_import_fails_when_no_other_module_of_that_name_is_importable(
    tmp_path: Path,
) -> None:
    """Here no module `late_helper` exists elsewhere; in general a later import follows the
    process's normal import rules and may resolve to another installed module."""
    (tmp_path / "late_helper.py").write_text("LABEL = 'late'\n", encoding="utf-8")
    (tmp_path / "late.py").write_text(
        "class Judge:\n"
        "    label = 'late-judge'\n"
        "    def judge(self, *args):\n"
        "        import late_helper\n"
        "        return late_helper.LABEL\n"
        "judge = Judge()\n",
        encoding="utf-8",
    )
    judge = load_support_judge(f"{tmp_path / 'late.py'}:judge")
    with pytest.raises(ModuleNotFoundError, match="late_helper"):
        judge.judge()


NS_USER = """\
from ns.helper import LABEL


class Judge:
    label = LABEL

    def judge(self, claim, quote, document_text, answer, kind):
        raise NotImplementedError


judge = Judge()
"""


def test_a_namespace_package_next_to_the_file_is_isolated_between_loads(tmp_path: Path) -> None:
    """`ns/helper.py` with no `ns/__init__.py` (a namespace package) in two folders."""
    for name in ("a", "b"):
        package = tmp_path / name / "ns"
        package.mkdir(parents=True)
        (tmp_path / name / "judge_ns.py").write_text(NS_USER, encoding="utf-8")
        (package / "helper.py").write_text(f"LABEL = {name!r}\n", encoding="utf-8")
    assert load_support_judge(f"{tmp_path / 'a' / 'judge_ns.py'}:judge").label == "a"
    assert load_support_judge(f"{tmp_path / 'b' / 'judge_ns.py'}:judge").label == "b"
    assert not [k for k in sys.modules if k == "ns" or k.startswith("ns.")]


def test_a_helper_imported_from_elsewhere_does_not_replace_the_one_next_to_the_file(
    tmp_path: Path,
) -> None:
    """A `helper` already imported by ordinary Python imports from folder A: the judge in folder B
    still gets B's helper, and A's module is back in sys.modules afterwards."""
    for name in ("a", "b"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "json.py").write_text(HELPER_USER, encoding="utf-8")
        (folder / "helper.py").write_text(f"LABEL = {name!r}\n", encoding="utf-8")
    sys.path.insert(0, str(tmp_path / "a"))
    try:
        import helper  # type: ignore[import-not-found]
    finally:
        sys.path.remove(str(tmp_path / "a"))
    try:
        assert helper.LABEL == "a"
        assert load_support_judge(f"{tmp_path / 'b' / 'json.py'}:judge").label == "b"
        assert sys.modules["helper"] is helper  # the process's own import is restored
    finally:
        sys.modules.pop("helper", None)


def test_a_standard_module_named_like_a_sibling_is_left_as_imported(tmp_path: Path) -> None:
    """A sibling `random.py` does not replace the standard `random` already imported."""
    import random

    (tmp_path / "random.py").write_text("LABEL = 'local random'\n", encoding="utf-8")
    (tmp_path / "uses_random.py").write_text(
        "import random\n"
        "class Judge:\n"
        "    label = 'std' if hasattr(random, 'shuffle') else 'local'\n"
        "    def judge(self, *args):\n"
        "        raise NotImplementedError\n"
        "judge = Judge()\n",
        encoding="utf-8",
    )
    assert load_support_judge(f"{tmp_path / 'uses_random.py'}:judge").label == "std"
    assert sys.modules["random"] is random


def test_a_folder_named_isitright_next_to_the_file_does_not_replace_isitright(
    tmp_path: Path,
) -> None:
    import isitright

    (tmp_path / "isitright").mkdir()  # a namespace package with the same name
    (tmp_path / "isitright" / "notes.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "uses_isitright.py").write_text(
        "from isitright.packs.research.agents import Credulous\n"
        "class Judge:\n"
        "    label = 'uses-isitright'\n"
        "    agent_class = Credulous\n"
        "    def judge(self, *args):\n"
        "        raise NotImplementedError\n"
        "judge = Judge()\n",
        encoding="utf-8",
    )
    from isitright.packs.research.agents import Credulous

    judge = load_support_judge(f"{tmp_path / 'uses_isitright.py'}:judge")
    assert judge.agent_class is Credulous  # the process's own class, not a second copy
    assert sys.modules["isitright"] is isitright


def test_a_namespace_package_that_a_regular_package_elsewhere_would_win_over_is_refused(
    tmp_path: Path,
) -> None:
    """Folder A (on sys.path) holds a regular package `ns_mixed`; folder B holds a namespace
    package `ns_mixed` (no __init__.py). Python would import A's package for the file in B, so the
    load is refused, naming the fix."""
    from isitright.packs.research.external import ExternalError

    regular = tmp_path / "a" / "ns_mixed"
    regular.mkdir(parents=True)
    (regular / "__init__.py").write_text("", encoding="utf-8")
    (regular / "helper.py").write_text("LABEL = 'a'\n", encoding="utf-8")
    namespace = tmp_path / "b" / "ns_mixed"
    namespace.mkdir(parents=True)
    (namespace / "helper.py").write_text("LABEL = 'b'\n", encoding="utf-8")
    (tmp_path / "b" / "judge_mixed.py").write_text(
        NS_USER.replace("from ns.helper", "from ns_mixed.helper"), encoding="utf-8"
    )
    sys.path.insert(0, str(tmp_path / "a"))
    try:
        with pytest.raises(ExternalError, match=r"ns_mixed.*no __init__\.py.*__init__\.py"):
            load_support_judge(f"{tmp_path / 'b' / 'judge_mixed.py'}:judge")
    finally:
        sys.path.remove(str(tmp_path / "a"))
    assert not [k for k in sys.modules if k == "ns_mixed" or k.startswith("ns_mixed.")]


def test_an_empty_folder_named_like_an_installed_package_does_not_copy_it(tmp_path: Path) -> None:
    """An empty folder `yaml` next to the file is no package of the file: the file gets the
    process's PyYAML, with the same exception class."""
    import yaml

    (tmp_path / "yaml").mkdir()
    (tmp_path / "uses_yaml.py").write_text(
        "import yaml\n"
        "class Judge:\n"
        "    label = 'uses-yaml'\n"
        "    error = yaml.YAMLError\n"
        "    def judge(self, *args):\n"
        "        raise NotImplementedError\n"
        "judge = Judge()\n",
        encoding="utf-8",
    )
    judge = load_support_judge(f"{tmp_path / 'uses_yaml.py'}:judge")
    assert judge.error is yaml.YAMLError
    assert sys.modules["yaml"] is yaml


def test_a_standard_submodule_first_imported_during_a_load_stays_one_module(
    tmp_path: Path,
) -> None:
    """`email` is imported; `email.mime.audio` is not, and the file imports it while a folder
    `email` with Python code sits next to it. Afterwards the process has one `MIMEAudio`."""
    import email

    if "email.mime.audio" in sys.modules:
        pytest.skip("email.mime.audio is already imported in this process")
    assert email
    (tmp_path / "email").mkdir()
    (tmp_path / "email" / "notes.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "uses_email.py").write_text(
        "from email.mime.audio import MIMEAudio\n"
        "class Judge:\n"
        "    label = 'uses-email'\n"
        "    audio = MIMEAudio\n"
        "    def judge(self, *args):\n"
        "        raise NotImplementedError\n"
        "judge = Judge()\n",
        encoding="utf-8",
    )
    judge = load_support_judge(f"{tmp_path / 'uses_email.py'}:judge")
    import email.mime.audio

    assert judge.audio is email.mime.audio.MIMEAudio


def test_a_namespace_package_also_found_elsewhere_as_a_namespace_is_used(tmp_path: Path) -> None:
    """Two namespace portions of one name merge; the one next to the file comes first, so its
    helper is used, and the load is not refused."""
    for name in ("a", "b"):
        package = tmp_path / name / "ns_twice"
        package.mkdir(parents=True)
        (package / "helper.py").write_text(f"LABEL = {name!r}\n", encoding="utf-8")
    (tmp_path / "b" / "judge_twice.py").write_text(
        NS_USER.replace("from ns.helper", "from ns_twice.helper"), encoding="utf-8"
    )
    sys.path.insert(0, str(tmp_path / "a"))
    try:
        judge = load_support_judge(f"{tmp_path / 'b' / 'judge_twice.py'}:judge")
    finally:
        sys.path.remove(str(tmp_path / "a"))
    assert judge.label == "b"


def test_a_dotted_file_name_is_not_taken_for_a_module(tmp_path: Path) -> None:
    """`yaml.backup.py` cannot be imported as `yaml`: the judge gets the process's PyYAML."""
    import yaml

    (tmp_path / "yaml.backup.py").write_text("raise RuntimeError('never imported')\n", "utf-8")
    (tmp_path / "uses_yaml_dotted.py").write_text(
        "import yaml\n"
        "class Judge:\n"
        "    label = 'uses-yaml'\n"
        "    error = yaml.YAMLError\n"
        "    def judge(self, *args):\n"
        "        raise NotImplementedError\n"
        "judge = Judge()\n",
        encoding="utf-8",
    )
    judge = load_support_judge(f"{tmp_path / 'uses_yaml_dotted.py'}:judge")
    assert judge.error is yaml.YAMLError
    assert sys.modules["yaml"] is yaml


def test_sibling_names_come_from_whole_import_suffixes(tmp_path: Path) -> None:
    import importlib.machinery

    from isitright.packs.research import external

    extension = importlib.machinery.EXTENSION_SUFFIXES[0]  # e.g. .cp312-win_amd64.pyd
    for name in ("plain.py", f"fastmod{extension}", "yaml.backup.py", "not-a-name.py"):
        (tmp_path / name).write_text("", encoding="utf-8")
    (tmp_path / "fake_ns").mkdir()
    (tmp_path / "fake_ns" / "inner.py").mkdir()  # a folder named like a module file
    modules, namespaces = external._siblings(tmp_path, "own")
    assert modules == {"plain", "fastmod"}
    assert namespaces == set()


def test_folders_whose_names_cannot_be_imported_are_not_searched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from isitright.packs.research import external

    for name in (".git", "not-a-name", "valid_ns"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "module.py").write_text("", encoding="utf-8")
    searched: list[str] = []
    original = external._has_python

    def recording(folder: Path) -> bool:
        searched.append(folder.name)
        return original(folder)

    monkeypatch.setattr(external, "_has_python", recording)
    assert external._siblings(tmp_path, "own") == (set(), {"valid_ns"})
    assert searched == ["valid_ns"]
