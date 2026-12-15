"""Comparison policies for data answers: tolerance and its basis, named answers, frames, text."""

from __future__ import annotations

import math

import pytest

pytest.importorskip("pandas")

from isitright.core.compare import NumericComparator
from isitright.packs.data.comparison import (
    AnswerPolicy,
    CannotJudge,
    DataComparator,
    FramePolicy,
    decimals_in,
    decimals_named,
    named_answers,
    normalize_answer,
    undefined_answer,
)


def frame(
    columns: list[str], data: list[list[object]], dtypes: list[str], index: list[int]
) -> dict:
    return {"__frame__": {"columns": columns, "dtypes": dtypes, "index": index, "data": data}}


def test_the_decimals_a_question_asks_for_set_the_tolerance_and_its_basis() -> None:
    assert decimals_in("Round to two decimal places.") == 2
    assert decimals_in("rounded to 4 decimal places and also to 2 decimal places") == 2
    assert decimals_in("no rounding mentioned") is None
    policy = AnswerPolicy.for_question("Round your answer to 2 decimal places.")
    assert policy.abs_tol == pytest.approx(0.01) and "2 decimal places" in policy.basis
    default = AnswerPolicy.for_question("How many?")
    assert default.abs_tol == 1e-9 and "floating-point noise" in default.basis


def test_one_unit_in_the_last_place_survives_float_noise_at_large_magnitudes() -> None:
    cmp = DataComparator(AnswerPolicy.for_question("rounded to 2 decimal places"))
    # a rounding that differs by one unit at a tie, on numbers of a few million
    assert cmp.compare({"m": 2243963.3}, "@m[2243963.31]").matches
    assert cmp.compare({"m": 2268418.13}, "@m[2268418.14]").matches
    assert cmp.compare({"m": 2243963.31}, "@m[2243963.3]").matches
    assert not cmp.compare({"m": 2243963.3}, "@m[2243963.32]").matches  # two units apart
    assert not cmp.compare({"m": 1.0}, "@m[1.02]").matches


def test_the_policy_goes_into_the_report_with_its_basis() -> None:
    described = DataComparator(AnswerPolicy.for_question("2 decimal places")).describe()
    assert described["numbers"]["basis"].startswith("question asks for 2")
    assert described["text"] == "normalized"


def test_named_answers_in_the_benchmark_format_are_parsed() -> None:
    assert named_answers("@a[1.50] @Mean Fare[2]") == {"a": 1.5, "meanfare": 2.0}
    assert named_answers("no pairs here") is None
    assert normalize_answer("@yes[ Yes ]") == {"yes": "Yes"}
    assert normalize_answer({"type": "number", "value": 3}) == 3.0


def test_numbers_match_within_the_tolerance_and_text_after_normalization() -> None:
    cmp = DataComparator(AnswerPolicy.for_question("2 decimal places"))
    assert cmp.compare({"m": 1.234}, "@m[1.24]").matches
    miss = cmp.compare({"m": 1.0}, "@m[1.5]")
    assert not miss.matches and "answer[m]" in (miss.difference or "")
    assert cmp.compare({"s": "Yes"}, "@s[yes]").matches
    assert not cmp.compare({"a": 1.0}, "@b[1]").matches
    assert not cmp.compare({"a": 1.0}, "narrative text").matches


def test_a_list_answer_matches_a_comma_separated_string() -> None:
    cmp = DataComparator()
    assert cmp.compare({"c": ["Kuwait", "Saudi Arabia"]}, "@c[Kuwait, Saudi Arabia]").matches
    assert cmp.compare({"c": []}, "@c[]").matches
    assert not cmp.compare({"c": ["Kuwait"]}, "@c[Kuwait, Oman]").matches


def test_an_answer_that_is_not_data_cannot_be_judged() -> None:
    result = DataComparator().compare({"a": 1}, {"a": {"__other__": "Foo: <obj>"}})
    assert result.inconclusive and not result.matches
    with pytest.raises(CannotJudge):
        normalize_answer({"__other__": "x"})


def test_an_undefined_reference_answer_is_not_compared() -> None:
    assert undefined_answer({"m": {"__float__": "nan"}})
    assert undefined_answer("@m[nan]")
    assert not undefined_answer({"m": 1.0})
    assert DataComparator().compare({"m": float("nan")}, "@m[nan]").matches


def test_frames_compare_by_column_dtype_kind_and_values() -> None:
    left = frame(["a", "b"], [[1, 2.0], [3, 4.0]], ["int64", "float64"], [0, 1])
    same = frame(["a", "b"], [[1, 2.0], [3, 4.0]], ["int64", "float64"], [5, 6])
    assert DataComparator().compare(left, same).matches  # the index is ignored by default
    strict = DataComparator(AnswerPolicy(frame=FramePolicy(index="strict")))
    assert not strict.compare(left, same).matches
    other_dtype = frame(["a", "b"], [[1, 2.0], [3, 4.0]], ["Int64", "float32"], [0, 1])
    assert DataComparator().compare(left, other_dtype).matches  # same kind
    text_dtype = frame(["a", "b"], [["1", 2.0], ["3", 4.0]], ["object", "float64"], [0, 1])
    assert "dtype" in (DataComparator().compare(left, text_dtype).difference or "")
    exact = DataComparator(AnswerPolicy(frame=FramePolicy(dtype="strict")))
    assert not exact.compare(left, other_dtype).matches
    swapped = frame(["b", "a"], [[2.0, 1], [4.0, 3]], ["float64", "int64"], [0, 1])
    assert not DataComparator().compare(left, swapped).matches
    free = DataComparator(AnswerPolicy(frame=FramePolicy(column_order="ignore")))
    assert free.compare(left, swapped).matches
    reordered = frame(["a", "b"], [[3, 4.0], [1, 2.0]], ["int64", "float64"], [0, 1])
    assert not DataComparator().compare(left, reordered).matches
    rows_free = DataComparator(AnswerPolicy(frame=FramePolicy(row_order="ignore")))
    assert rows_free.compare(left, reordered).matches
    short = frame(["a", "b"], [[1, 2.0]], ["int64", "float64"], [0])
    assert "row count" in (DataComparator().compare(left, short).difference or "")
    assert "table" in (DataComparator().compare(left, 3.0).difference or "")


def test_a_list_of_names_has_no_order_but_the_same_names() -> None:
    cmp = DataComparator()
    assert cmp.compare({"c": ["Kuwait", "Saudi Arabia"]}, "@c[Saudi Arabia, Kuwait]").matches
    assert not cmp.compare({"c": ["Kuwait", "Oman"]}, "@c[Saudi Arabia, Kuwait]").matches
    assert not cmp.compare({"c": [1.0, 2.0]}, "@c[2, 1]").matches  # numbers keep their order


def test_quote_characters_around_a_name_or_list_item_are_not_part_of_it() -> None:
    cmp = DataComparator()
    expected = {"c": ["Kuwait", "Saudi Arabia"]}
    assert cmp.compare(expected, "@c['Kuwait', 'Saudi Arabia']").matches
    assert cmp.compare(expected, '@c["Saudi Arabia", "Kuwait"]').matches
    assert cmp.compare(expected, "@c[['Kuwait', 'Saudi Arabia']]").matches  # the brackets too
    assert cmp.compare({"country": "Congo"}, "@country['Congo']").matches
    assert not cmp.compare(expected, "@c['Kuwait', 'Oman']").matches


BLOCKS = (
    "@continent_name[africa]\n@r[0.43]\n@sig[non-significant]\n"
    "@continent_name[asia]\n@r[0.38]\n@sig[non-significant]\n"
    "@continent_name[europe]\n@r[0.78]\n@sig[significant]\n"
)


def groups(*rows: tuple[str, float, str]) -> list[dict[str, object]]:
    return [{"continent_name": c, "r": r, "sig": s} for c, r, s in rows]


def test_a_repeated_block_of_answers_is_a_list_of_groups_compared_without_order() -> None:
    parsed = named_answers(BLOCKS)
    assert parsed is not None and len(parsed["__records__"]) == 3
    assert parsed["__records__"][1] == {
        "continentname": "asia",
        "r": 0.38,
        "sig": "non-significant",
    }
    cmp = DataComparator(AnswerPolicy.for_question("rounded to two decimal places"))
    ordered = groups(
        ("africa", 0.43, "non-significant"),
        ("asia", 0.38, "non-significant"),
        ("europe", 0.78, "significant"),
    )
    assert cmp.compare(ordered, BLOCKS).matches
    assert cmp.compare(list(reversed(ordered)), BLOCKS).matches  # the order of groups is free
    wrong_value = groups(
        ("africa", 0.43, "non-significant"),
        ("asia", 0.99, "non-significant"),
        ("europe", 0.78, "significant"),
    )
    miss = cmp.compare(wrong_value, BLOCKS)
    assert not miss.matches and "asia" in (miss.difference or "")
    missing_group = groups(("africa", 0.43, "non-significant"), ("asia", 0.38, "non-significant"))
    assert "3 groups" in (cmp.compare(missing_group, BLOCKS).difference or "") or (
        "2 groups" in (cmp.compare(missing_group, BLOCKS).difference or "")
    )
    renamed = groups(
        ("africa", 0.43, "non-significant"),
        ("asia", 0.38, "non-significant"),
        ("oceania", 0.78, "significant"),
    )
    assert "no group" in (cmp.compare(renamed, BLOCKS).difference or "")
    assert not cmp.compare(ordered, "@r[0.43]").matches  # groups against a single answer
    assert not cmp.compare({"r": 0.43}, BLOCKS).matches  # a single answer against groups


# --- 0.9: exactly 2 ulps, and decimals per named answer ------------------------------------------

PEARSON = (
    "Calculate the Pearson correlation between x and y. Format: @r_value[r_value] "
    '@p_value[p_value] where "r_value" is a number rounded to two decimal places, and '
    '"p_value" is a number rounded to four decimal places.'
)


def test_the_ulp_margin_is_exactly_the_number_of_ulps_stated() -> None:
    from isitright.core.compare import NumericComparator

    two = NumericComparator(0.0, 0.0, "exact", ulps=2)
    one_step = math.nextafter(1.0, 2.0)
    two_steps = math.nextafter(one_step, 2.0)
    three_steps = math.nextafter(two_steps, 2.0)
    assert two.compare(1.0, two_steps).matches
    assert not two.compare(1.0, three_steps).matches
    assert not NumericComparator(0.0, 0.0, "exact").compare(1.0, one_step).matches


def test_a_tie_one_unit_apart_matches_with_two_ulps_and_no_relative_term() -> None:
    policy = AnswerPolicy.for_question("Round to two decimal places.")
    assert (policy.abs_tol, policy.rel_tol, policy.ulps) == (0.01, 0.0, 2)
    numbers = policy.describe()["numbers"]
    assert numbers["ulps"] == 2 and numbers["rel_tol"] == 0.0
    assert DataComparator(policy).compare(2243963.30, 2243963.31).matches
    assert not DataComparator(policy).compare(2243963.30, 2243963.32).matches


def test_each_named_answer_gets_the_decimals_its_own_clause_states() -> None:
    policy = AnswerPolicy.for_question(PEARSON)
    assert policy.abs_tol == 0.01 and policy.per_answer == {"pvalue": 4}
    described = policy.describe()["numbers_per_answer"]["pvalue"]
    assert described["abs_tol"] == 0.0001 and "4 decimal places for pvalue" in described["basis"]
    comparator = DataComparator(policy)
    expected = "@r_value[0.53] @p_value[0.0012]"
    assert comparator.compare(expected, "@r_value[0.539] @p_value[0.0012]").matches  # r: 0.01
    outcome = comparator.compare(expected, "@r_value[0.53] @p_value[0.0019]")
    assert not outcome.matches and "pvalue" in (outcome.difference or "")
    # 0.6 to 0.8 used the fewest decimals for every answer and accepted this
    assert (
        DataComparator(AnswerPolicy(abs_tol=0.01, rel_tol=0.0, ulps=2))
        .compare(expected, "@r_value[0.53] @p_value[0.0019]")
        .matches
    )


RESPECTIVELY = (
    "Format: @r_value[r_value] @p_value[p_value] where r_value and p_value are rounded to "
    "two decimal places and four decimal places respectively."
)


def test_respectively_gives_each_answer_its_precision_in_order() -> None:
    policy = AnswerPolicy.for_question(RESPECTIVELY)
    assert policy.per_answer == {"pvalue": 4} and policy.undetermined == {}
    assert policy.abs_tol == 0.01
    comparator = DataComparator(policy)
    expected = "@r_value[0.53] @p_value[0.0012]"
    assert comparator.compare(expected, "@r_value[0.539] @p_value[0.0012]").matches
    outcome = comparator.compare(expected, "@r_value[0.53] @p_value[0.0019]")
    assert not outcome.matches and "pvalue" in (outcome.difference or "")


def test_respectively_follows_the_order_the_answers_are_listed_in() -> None:
    text = (
        "Format: @r_value[r_value] @p_value[p_value] where p_value and r_value are rounded to "
        "two decimal places and four decimal places respectively."
    )
    policy = AnswerPolicy.for_question(text)
    assert policy.per_answer == {"rvalue": 4} and policy.abs_tol == 0.01  # p_value: 2, r_value: 4


def test_a_precision_the_text_does_not_settle_is_reported_and_judged_both_ways() -> None:
    # three answers, two precisions, "respectively": the pairing is not given
    unmatched = (
        "Format: @a[a] @b[b] @c[c] where a, b and c are rounded to two decimal places and four "
        "decimal places respectively."
    )
    policy = AnswerPolicy.for_question(unmatched)
    assert policy.undetermined == {"a": [2, 4], "b": [2, 4], "c": [2, 4]}
    assert policy.per_answer == {}
    split = (
        "Format: @r_value[r_value] @p_value[p_value] where r_value is rounded to two decimal "
        "places and p_value to four decimal places or to six decimal places."
    )
    policy = AnswerPolicy.for_question(split)
    assert policy.undetermined == {"pvalue": [4, 6]}
    assert "pvalue" not in policy.per_answer
    note = policy.describe()["precision_undetermined"]["pvalue"]
    assert note["named"] == [4, 6] and "inconclusive" in note["note"]
    assert "without saying which applies" in policy.numeric("pvalue").describe()["basis"]
    comparator = DataComparator(policy)
    expected = "@r_value[0.53] @p_value[0.0012]"
    # within the coarser precision and outside the finer one: the question does not say
    unsure = comparator.compare(expected, "@r_value[0.53] @p_value[0.00121]")
    assert unsure.inconclusive and not unsure.matches
    assert comparator.compare(expected, "@r_value[0.53] @p_value[0.0012000004]").matches
    # a policy with nothing undetermined says nothing about it
    assert "precision_undetermined" not in AnswerPolicy.for_question(PEARSON).describe()


# --- ambiguous precision: both plausible tolerances ----------------------------------------------

TWO_OR_FOUR = (
    "Format: @mean[mean] where the mean is rounded to two decimal places, "
    "or to four decimal places."
)


@pytest.mark.parametrize(
    ("candidate", "verdict"),
    [
        (0.12340004, "match"),  # both tolerances accept
        (0.1236, "cannot judge"),  # two decimals accept, four reject
        (0.20, "disagree"),  # both reject
    ],
)
def test_an_ambiguous_precision_decides_only_when_both_readings_agree(
    candidate: float, verdict: str
) -> None:
    outcome = DataComparator(AnswerPolicy.for_question(TWO_OR_FOUR)).compare(
        "@mean[0.1234]", f"@mean[{candidate}]"
    )
    got = "match" if outcome.matches else "cannot judge" if outcome.inconclusive else "disagree"
    assert got == verdict, outcome.difference


def test_a_definite_disagreement_outweighs_an_undecided_answer() -> None:
    policy = AnswerPolicy.for_question(
        "Format: @a[a] @b[b] where a is rounded to two decimal places or four decimal places, "
        "and b is rounded to two decimal places."
    )
    # the first answer is undecided by the policy itself, not only by the comparison below
    assert policy.undetermined == {"a": [2, 4]} and policy.per_answer == {}
    comparator = DataComparator(policy)
    alone = comparator.compare("@a[0.1234] @b[1.00]", "@a[0.1236] @b[1.00]")
    assert alone.inconclusive and not alone.matches
    outcome = comparator.compare("@a[0.1234] @b[1.00]", "@a[0.1236] @b[9.00]")
    assert not outcome.matches and not outcome.inconclusive and "[b]" in str(outcome.difference)


def test_a_later_clause_that_contradicts_the_first_is_not_ignored() -> None:
    policy = AnswerPolicy.for_question(
        "Format: @r_value[r] @p_value[p] where p_value is rounded to two decimal places. "
        "r_value is rounded to two decimal places. Report p_value to four decimal places."
    )
    assert policy.undetermined == {"pvalue": [2, 4]} and "pvalue" not in policy.per_answer


def test_respectively_contradicted_by_a_clause_is_undetermined() -> None:
    policy = AnswerPolicy.for_question(RESPECTIVELY + " Round r_value to three decimal places.")
    assert policy.undetermined == {"rvalue": [2, 3]} and policy.per_answer == {"pvalue": 4}


def test_an_answer_without_a_stated_precision_is_ambiguous_when_several_are_named() -> None:
    policy = AnswerPolicy.for_question(
        "Format: @r_value[r] @p_value[p] @slope[s] where r_value is rounded to two decimal places "
        "and p_value is rounded to four decimal places."
    )
    assert policy.per_answer == {"rvalue": 2, "pvalue": 4}
    assert policy.default_undetermined == [2, 4]
    comparator = DataComparator(policy)
    base = "@r_value[0.53] @p_value[0.0012] @slope[1.234]"
    unsure = comparator.compare(base, "@r_value[0.53] @p_value[0.0012] @slope[1.236]")
    assert unsure.inconclusive, unsure.difference
    # the settled answers keep their own precision
    assert not comparator.compare(base, "@r_value[0.53] @p_value[0.0015] @slope[1.234]").matches
    assert comparator.compare(base, "@r_value[0.534] @p_value[0.0012] @slope[1.234]").matches
    assert policy.describe()["precision_undetermined_otherwise"]["named"] == [2, 4]


def test_a_task_that_states_one_answers_decimals_keeps_the_others_the_question_settles(
    tmp_path,  # type: ignore[no-untyped-def]
) -> None:
    from isitright.packs.data.task import load_task

    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "t.csv").write_text("x\n1\n", encoding="utf-8")
    (tmp_path / "gold.py").write_text("result = 1\n", encoding="utf-8")
    (tmp_path / "task.yaml").write_text(
        "id: t\nquestion: 'Format: @r_value[r] @slope[s] @p_value[p] where r_value is rounded "
        "to two decimal places and p_value to four decimal places.'\nfiles: [{file: t.csv}]\n"
        "answer: {per_answer: {slope: 3}}\n",
        encoding="utf-8",
    )
    policy = load_task(tmp_path).policy
    assert policy.per_answer == {"rvalue": 2, "pvalue": 4, "slope": 3}


def _task_policy(tmp_path, question: str, answer: str) -> AnswerPolicy:  # type: ignore[no-untyped-def]
    from isitright.packs.data.task import load_task

    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "t.csv").write_text("x\n1\n", encoding="utf-8")
    (tmp_path / "gold.py").write_text("result = 1\n", encoding="utf-8")
    (tmp_path / "task.yaml").write_text(
        f"id: t\nquestion: '{question}'\nfiles: [{{file: t.csv}}]\nanswer: {answer}\n",
        encoding="utf-8",
    )
    return load_task(tmp_path).policy


SETTLED = (
    "Format: @mean[m] @p_value[p] where mean is rounded to two decimal places and p_value is "
    "rounded to four decimal places."
)


def test_an_explicit_precision_keeps_what_the_question_settles_for_the_other_answers(
    tmp_path,  # type: ignore[no-untyped-def]
) -> None:
    policy = _task_policy(tmp_path, SETTLED, "{per_answer: {mean: 3}}")
    assert policy.per_answer == {"mean": 3, "pvalue": 4}
    comparator = DataComparator(policy)
    base = "@mean[1.000] @p_value[0.0012]"
    assert comparator.compare(base, "@mean[1.0004] @p_value[0.0012]").matches  # three decimals
    outcome = comparator.compare(base, "@mean[1.000] @p_value[0.0015]")  # four decimals
    assert not outcome.matches and not outcome.inconclusive and "pvalue" in str(outcome.difference)


@pytest.mark.parametrize("written", ["p_value", "P_Value", "P_VALUE", "pvalue"])
def test_an_explicit_answer_name_is_matched_like_a_name_in_the_question(
    tmp_path,  # type: ignore[no-untyped-def]
    written: str,
) -> None:
    question = (
        "Format: @r_value[r] @p_value[p] where r_value is rounded to two decimal places and "
        "p_value to four decimal places or six decimal places."
    )
    assert AnswerPolicy.for_question(question).undetermined == {"pvalue": [4, 6]}
    policy = _task_policy(tmp_path, question, "{per_answer: {" + written + ": 4}}")
    assert policy.per_answer == {"pvalue": 4} and policy.undetermined == {}
    outcome = DataComparator(policy).compare(
        "@r_value[0.53] @p_value[0.0012]", "@r_value[0.53] @p_value[0.0015]"
    )
    assert not outcome.matches and not outcome.inconclusive


def test_an_explicit_precision_clears_the_ambiguity_only_of_the_answers_it_names(
    tmp_path,  # type: ignore[no-untyped-def]
) -> None:
    question = (
        "Format: @a[a] @b[b] where a is rounded to two decimal places or four decimal places, "
        "and b is rounded to two decimal places or four decimal places."
    )
    assert AnswerPolicy.for_question(question).undetermined == {"a": [2, 4], "b": [2, 4]}
    policy = _task_policy(tmp_path, question, "{per_answer: {A: 3}}")
    assert policy.per_answer == {"a": 3} and policy.undetermined == {"b": [2, 4]}
    comparator = DataComparator(policy)
    assert comparator.compare("@a[1.000] @b[1.0000]", "@a[1.0004] @b[1.0000]").matches
    unsure = comparator.compare("@a[1.000] @b[1.0000]", "@a[1.000] @b[1.0004]")
    assert unsure.inconclusive


def test_an_explicit_precision_for_an_answer_the_question_leaves_open_keeps_the_others_open(
    tmp_path,  # type: ignore[no-untyped-def]
) -> None:
    question = (
        "Format: @r_value[r] @p_value[p] @slope[s] where r_value is rounded to two decimal "
        "places and p_value is rounded to four decimal places."
    )
    policy = _task_policy(tmp_path, question, "{per_answer: {slope: 3}}")
    assert policy.per_answer == {"rvalue": 2, "pvalue": 4, "slope": 3}
    assert policy.default_undetermined == [2, 4]  # the fallback for any other answer is kept
    assert policy.strictest("slope") is None  # slope itself is settled


def test_a_stated_tolerance_replaces_what_the_question_settled_even_with_per_answer(
    tmp_path,  # type: ignore[no-untyped-def]
) -> None:
    policy = _task_policy(tmp_path, SETTLED, "{abs_tol: 0.001, per_answer: {Mean: 2}}")
    assert policy.per_answer == {"mean": 2}  # p_value is no longer four decimals
    assert policy.abs_tol == 0.001 and policy.undetermined == {}


# --- a precision named without "to" or "by", and one named before the answer it belongs to -------


@pytest.mark.parametrize(
    "text",
    [
        "Round mean to four decimal places or two decimal places.",
        "Round mean to two decimal places or four decimal places.",
        "Round mean to 4 decimals or 2 decimals.",
        "Round the mean to two decimal places, or four decimal places if you prefer.",
        "Round to the nearest four decimal places and two decimal places.",
        "Two decimal places, or four decimal places.",
    ],
)
def test_every_precision_a_text_names_is_found_with_or_without_to(text: str) -> None:
    assert decimals_named(text) == [2, 4]


def test_a_precision_is_read_from_a_number_word_up_to_ten_or_from_digits() -> None:
    assert decimals_named("Round to seven decimal places or to ten decimal places.") == [7, 10]
    assert decimals_named("Zero decimal places, or 3 decimal places.") == [0, 3]
    assert decimals_named("Several decimal places, or ³ decimal places.") == []  # not a number


@pytest.mark.parametrize(
    "question",
    [
        "Round mean to four decimal places or two decimal places.",
        "Round mean to two decimal places or four decimal places.",
    ],
)
def test_a_bare_answer_with_two_precisions_is_ambiguous_in_either_order(question: str) -> None:
    policy = AnswerPolicy.for_question(question)
    assert policy.default_undetermined == [2, 4]
    comparator = DataComparator(policy)
    assert comparator.compare(0.1234, 0.1234).matches
    unsure = comparator.compare(0.1234, 0.1236)  # inside two decimals, outside four
    assert unsure.inconclusive and not unsure.matches
    clear = comparator.compare(0.1234, 0.30)
    assert not clear.matches and not clear.inconclusive


@pytest.mark.parametrize("written", ["two decimal places or four", "four decimal places or two"])
def test_a_named_answer_given_two_precisions_without_to_is_undetermined(written: str) -> None:
    policy = AnswerPolicy.for_question(
        f"Format: @mean[mean] where the mean is rounded to {written} decimal places."
    )
    assert policy.undetermined == {"mean": [2, 4]} and policy.per_answer == {}
    assert DataComparator(policy).compare("@mean[0.1234]", "@mean[0.1236]").inconclusive


@pytest.mark.parametrize(("first", "second"), [("two", "four"), ("four", "two")])
def test_a_precision_named_before_its_answer_is_not_given_to_the_answer_before_it(
    first: str, second: str
) -> None:
    policy = AnswerPolicy.for_question(
        "Format: @r_value[r_value] @p_value[p_value]. "
        f"Round to {first} decimal places for r_value and to {second} decimal places for p_value."
    )
    # the text does not say which answer the second precision belongs to, so neither is settled
    assert policy.per_answer == {}
    assert policy.undetermined == {"rvalue": [2, 4], "pvalue": [2, 4]}
    comparator = DataComparator(policy)
    base = "@r_value[0.530] @p_value[0.0012]"
    for changed in ("@r_value[0.534] @p_value[0.0012]", "@r_value[0.530] @p_value[0.0016]"):
        unsure = comparator.compare(base, changed)
        assert unsure.inconclusive and not unsure.matches, changed
    clear = comparator.compare(base, "@r_value[0.90] @p_value[0.0012]")
    assert not clear.matches and not clear.inconclusive


def test_a_precision_before_the_first_answer_without_for_is_not_given_to_the_answer_after_it() -> (
    None
):
    # "to two decimal places" comes first; the clause rule would give "four" to r_value
    policy = AnswerPolicy.for_question(
        "Format: @r_value[r] @p_value[p]. Report to two decimal places the r_value and, to four "
        "decimal places, the p_value."
    )
    assert policy.per_answer == {}
    assert policy.undetermined == {"rvalue": [2, 4], "pvalue": [2, 4]}


def test_a_precision_attached_to_a_later_answer_by_for_is_not_given_to_the_earlier_one() -> None:
    policy = AnswerPolicy.for_question(
        "Format: @r_value[r] @p_value[p]. Round r_value to two decimal places and to four "
        "decimal places for p_value."
    )
    assert policy.per_answer == {}
    assert policy.undetermined == {"rvalue": [2, 4], "pvalue": [2, 4]}


def test_one_precision_named_before_the_answers_is_given_to_all_of_them() -> None:
    policy = AnswerPolicy.for_question(
        "Format: @r_value[r] @p_value[p]. Round to two decimal places for r_value and p_value."
    )
    assert policy.undetermined == {} and policy.default_undetermined == []
    assert policy.abs_tol == 0.01 and policy.per_answer == {}


def test_answers_each_followed_by_their_precision_are_still_settled() -> None:
    policy = AnswerPolicy.for_question(
        "Format: @r_value[r] @p_value[p]. Report r_value to two decimal places, p_value to four "
        "decimal places."
    )
    assert policy.per_answer == {"pvalue": 4} and policy.undetermined == {}


def test_two_precisions_without_named_answers_are_ambiguous() -> None:
    policy = AnswerPolicy.for_question(
        "Round intermediate values to four decimal places and the result to two decimal places."
    )
    assert policy.default_undetermined == [2, 4]
    assert DataComparator(policy).compare(0.1234, 0.1236).inconclusive


@pytest.mark.parametrize("written", ["P_Value", "p_value", "P_VALUE"])
def test_the_case_of_an_answer_name_does_not_matter(written: str) -> None:
    policy = AnswerPolicy.for_question(
        f"Format: @r_value[r] @p_value[p] where r_value is rounded to two decimal places and "
        f"{written} is rounded to four decimal places."
    )
    assert policy.per_answer == {"pvalue": 4} and policy.undetermined == {}


def test_one_precision_for_everything_stays_decided() -> None:
    policy = AnswerPolicy.for_question("Round every value to two decimal places.")
    assert not policy.undetermined and not policy.default_undetermined
    assert "precision_undetermined" not in str(policy.describe())


def test_a_task_that_states_its_tolerance_is_not_ambiguous(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from isitright.packs.data.task import load_task

    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "t.csv").write_text("x\n1\n", encoding="utf-8")
    (tmp_path / "gold.py").write_text("result = 1\n", encoding="utf-8")
    head = f"id: t\nquestion: '{TWO_OR_FOUR}'\nfiles: [{{file: t.csv}}]\n"
    (tmp_path / "task.yaml").write_text(head, encoding="utf-8")
    loaded = load_task(tmp_path).policy
    assert loaded.undetermined == {"mean": [2, 4]}
    assert DataComparator(loaded).compare("@mean[0.1234]", "@mean[0.1236]").inconclusive
    (tmp_path / "task.yaml").write_text(
        head + "answer: {abs_tol: 0.001, basis: stated}\n", encoding="utf-8"
    )
    stated = load_task(tmp_path).policy
    assert stated.undetermined == {} and stated.default_undetermined == []
    assert DataComparator(stated).compare("@mean[0.1234]", "@mean[0.1236]").matches
    (tmp_path / "task.yaml").write_text(
        head + "answer: {per_answer: {mean: 2}}\n", encoding="utf-8"
    )
    assert load_task(tmp_path).policy.undetermined == {}


def test_a_stated_tolerance_also_settles_the_answers_the_question_leaves_open(
    tmp_path,  # type: ignore[no-untyped-def]
) -> None:
    from isitright.packs.data.task import load_task

    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "t.csv").write_text("x\n1\n", encoding="utf-8")
    (tmp_path / "gold.py").write_text("result = 1\n", encoding="utf-8")
    head = (
        "id: t\nquestion: Round steps to four decimal places and the result to two decimal places."
        "\nfiles: [{file: t.csv}]\n"
    )
    (tmp_path / "task.yaml").write_text(head, encoding="utf-8")
    assert load_task(tmp_path).policy.default_undetermined == [2, 4]
    (tmp_path / "task.yaml").write_text(head + "answer: {abs_tol: 0.001}\n", encoding="utf-8")
    stated = load_task(tmp_path).policy
    assert stated.default_undetermined == []
    assert DataComparator(stated).compare(0.1234, 0.1236).matches


@pytest.mark.parametrize("value", [".nan", ".inf", "-1"])
def test_a_task_tolerance_that_is_not_a_finite_non_negative_number_is_refused(
    tmp_path,
    value: str,  # type: ignore[no-untyped-def]
) -> None:
    from isitright.packs.data.task import TaskError, load_task

    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "t.csv").write_text("x\n1\n", encoding="utf-8")
    (tmp_path / "gold.py").write_text("result = 1\n", encoding="utf-8")
    (tmp_path / "task.yaml").write_text(
        f"id: t\nquestion: q\nfiles: [{{file: t.csv}}]\nanswer: {{abs_tol: {value}}}\n",
        encoding="utf-8",
    )
    with pytest.raises(TaskError, match="tolerance"):
        load_task(tmp_path)


# --- replay judges with the policy the report recorded -------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        PEARSON,  # per-answer decimals and the two-ulp margin
        TWO_OR_FOUR,
        "Format: @a[a] @b[b] where a is rounded to two decimal places, and b "
        "to four decimal places "
        "or two decimal places.",
        "Round to two decimal places.",
        "How many?",
    ],
)
def test_the_replayed_policy_is_the_recorded_one(question: str) -> None:
    from isitright.packs.data.reports import _policy

    recorded = AnswerPolicy.for_question(question)
    replayed = _policy(recorded.describe(), None)  # type: ignore[arg-type]
    assert replayed.describe() == recorded.describe()
    for pair in [
        ("@p_value[0.0012]", "@p_value[0.0015]"),
        ("@mean[0.1234]", "@mean[0.1236]"),
        ("@a[2243963.30] @b[1.0]", "@a[2243963.31] @b[1.0]"),
    ]:
        assert DataComparator(replayed).compare(*pair) == DataComparator(recorded).compare(*pair)


def test_the_replayed_policy_keeps_the_frame_rules() -> None:
    from isitright.packs.data.reports import _policy

    recorded = AnswerPolicy(frame=FramePolicy(row_order="ignore", column_order="ignore"))
    assert _policy(recorded.describe(), None).frame == recorded.frame  # type: ignore[arg-type]


# --- the numeric comparator at its boundaries ----------------------------------------------------


def _ulps_only(count: int = 2) -> NumericComparator:
    return NumericComparator(0.0, 0.0, "margin only", ulps=count)


@pytest.mark.parametrize("power", [1.0, 1024.0, 2.0**52])
def test_the_margin_follows_the_larger_operand_across_a_power_of_two(power: float) -> None:
    """Spacing below a power of two is half the spacing above it: two ulps of the larger operand
    are four representable steps downwards, and the margin is not a count of steps."""
    below = power
    for _ in range(4):
        below = math.nextafter(below, 0.0)
    assert _ulps_only(1).compare(power, below).matches is False
    assert _ulps_only(2).compare(power, below).matches is True
    assert _ulps_only(2).compare(power, math.nextafter(below, 0.0)).matches is False


def test_the_margin_at_subnormal_values() -> None:
    tiny = math.ulp(0.0)
    assert _ulps_only().compare(0.0, 2 * tiny).matches
    assert not _ulps_only().compare(0.0, 3 * tiny).matches
    assert not NumericComparator(0.0, 0.0, "exact").compare(0.0, tiny).matches


def test_opposite_signs_are_compared_by_their_difference() -> None:
    assert not _ulps_only().compare(1.0, -1.0).matches
    assert NumericComparator(2.0, 0.0, "wide").compare(1.0, -1.0).matches
    assert not NumericComparator(1.9, 0.0, "narrower").compare(1.0, -1.0).matches
    huge = 1.7976931348623157e308
    assert not _ulps_only().compare(huge, -huge).matches  # the difference overflows to infinity


@pytest.mark.parametrize(("magnitude", "apart", "matches"), [(1e6, 0.02, False), (1e16, 4.0, True)])
def test_at_large_magnitudes_the_margin_can_exceed_the_stated_tolerance(
    magnitude: float, apart: float, matches: bool
) -> None:
    two_decimals = NumericComparator(0.01, 0.0, "two decimals", ulps=2)
    assert two_decimals.compare(magnitude, magnitude + apart).matches is matches


def test_integers_beyond_the_float_range_of_exactness_are_not_told_apart() -> None:
    """A limitation, stated in the docs: inputs are converted to floats."""
    assert NumericComparator(0.0, 0.0, "exact").compare(2**53, 2**53 + 1).matches


@pytest.mark.parametrize(
    ("abs_tol", "rel_tol", "ulps"),
    [
        (float("nan"), 0.0, 0),
        (float("inf"), 0.0, 0),
        (0.0, float("nan"), 0),
        (0.0, float("inf"), 0),
        (0.0, 0.0, -1),
        (-0.1, 0.0, 0),
    ],
)
def test_a_tolerance_must_be_finite_and_non_negative(
    abs_tol: float, rel_tol: float, ulps: int
) -> None:
    with pytest.raises(ValueError, match="finite and non-negative"):
        NumericComparator(abs_tol, rel_tol, "basis", ulps=ulps)
