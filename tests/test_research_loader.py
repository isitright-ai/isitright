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
