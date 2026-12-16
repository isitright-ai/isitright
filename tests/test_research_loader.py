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


def test_a_helper_imported_inside_a_function_later_fails_loudly(tmp_path: Path) -> None:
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
