"""The parsed-output checks at their edges (S2-11): size, repeated files, strict bounds."""

from __future__ import annotations

import pytest

from app.agents.workers.external_contract import (
    MAX_FILES,
    MAX_NOTES,
    MAX_PARSED_OUTPUT_BYTES,
    MAX_PATH_CHARS,
    ExternalOutputError,
    check_output,
    output_size,
    parse_operator_output,
)


def _paths(files: list[dict]) -> list[str]:
    output = parse_operator_output({"summary": "s", "artifact": {"files": files}})
    check_output(output)
    return [f["path"] for f in output["artifact"]["files"]]


def test_the_size_cap_is_inclusive_and_counts_bytes():
    def weighing(size: int) -> dict:
        output = {"summary": "s", "artifact": {"files": [{"path": "a.txt", "content": "é"}]}}
        output["artifact"]["files"][0]["content"] += "x" * (size - output_size(output))
        return output

    check_output(weighing(MAX_PARSED_OUTPUT_BYTES))
    with pytest.raises(ExternalOutputError) as refused:
        check_output(weighing(MAX_PARSED_OUTPUT_BYTES + 1))
    assert refused.value.rule == "output_oversize"


def test_repeats_do_not_use_up_the_file_allowance():
    distinct = [{"path": f"f{i}.txt", "content": "x"} for i in range(MAX_FILES)]

    assert _paths([distinct[0]] * 5 + distinct) == [f["path"] for f in distinct]


def test_a_half_file_does_not_claim_its_path():
    assert _paths([{"path": "a.txt"}, {"path": "a.txt", "content": "whole"}]) == ["a.txt"]


def test_paths_that_only_differ_past_the_clamp_are_one_file():
    stem = "p" * MAX_PATH_CHARS

    assert len(_paths([{"path": stem + "1", "content": "a"}, {"path": stem + "2", "content": "b"}])) == 1


def test_the_strict_model_holds_the_list_bounds():
    check_output({"summary": "s", "critic_notes": ["n"] * MAX_NOTES})
    for over in (
        {"summary": "s", "critic_notes": ["n"] * (MAX_NOTES + 1)},
        {"summary": "s", "artifact": {"files": [{"path": f"{i}", "content": ""} for i in range(MAX_FILES + 1)]}},
    ):
        with pytest.raises(ExternalOutputError) as refused:
            check_output(over)
        assert refused.value.rule == "schema_violation"
