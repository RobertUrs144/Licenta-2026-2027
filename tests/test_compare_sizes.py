import copy
import json

import pytest

import compare_sizes


def result(size, wrong):
    return {
        "size": size,
        "fold_of_sequence": {f"s{i}": 0 for i in range(10)},
        "cross_validated": {"wrong_sequences": wrong},
        "provenance": {"scenario_sha256": "a", "commit": "b"},
    }


@pytest.mark.parametrize(
    "small, large, consider",
    [(["s1", "s2"], [], True), (["s1", "s2"], ["s3"], False), (["s1"], ["s1"], False), ([], ["s1"], False)],
)
def test_margin(small, large, consider):
    data = compare_sizes.compare(result(320, small), result(416, large), 2)
    assert data["consider_larger"] is consider
    assert data["correct"] == [10 - len(small), 10 - len(large)]
    assert data["only_larger_right"] == sorted(set(small) - set(large))
    assert data["only_smaller_right"] == sorted(set(large) - set(small))


@pytest.mark.parametrize("problem", ["order", "commit", "scenario_sha256", "sequences"])
def test_results_that_do_not_fit_are_refused(problem):
    small, large = result(320, []), copy.deepcopy(result(416, []))
    if problem == "order":
        small, large = large, small
    elif problem == "sequences":
        large["fold_of_sequence"].pop("s0")
    else:
        large["provenance"][problem] = "other"
    with pytest.raises(ValueError):
        compare_sizes.compare(small, large, 2)


@pytest.mark.parametrize("changed, code", [([], 0), (["x.py"], 2)])
def test_main(tmp_path, monkeypatch, changed, code):
    monkeypatch.setattr(compare_sizes, "git_state", lambda: {"commit": "c", "changed": changed})
    monkeypatch.setattr(compare_sizes, "DERIVED_FALL", tmp_path / "derived")
    (tmp_path / "s.toml").write_text("[evaluation]\nsize_margin = 2\n")
    for size in (320, 416):
        (tmp_path / f"{size}.json").write_text(json.dumps(result(size, [])))
    paths = [str(tmp_path / name) for name in ("s.toml", "320.json", "416.json")]
    assert compare_sizes.main(paths) == code
    output = tmp_path / "derived" / "compare-320-416.json"
    assert output.exists() is (code == 0)
    if code == 0:
        assert set(json.loads(output.read_text())["provenance"]["inputs"]) == {"320.json", "416.json"}
