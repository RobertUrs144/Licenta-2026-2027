"""Compares two image sizes on UR Fall, using the cross-validated results of tune_fall.py.

  compare_sizes.py eval/scenarios/m3-fall.toml <derived 320>.json <derived 416>.json

The larger size is only considered if it gets size_margin more sequences right.
Writes results/derived/m3-fall/compare-<small>-<large>.json with provenance.
"""

import argparse
import json
import shlex
import sys
import tomllib
from pathlib import Path

from common import ROOT, git_state, sha256
from tune_fall import DERIVED_FALL


def compare(small: dict, large: dict, margin: int) -> dict:
    if small["size"] >= large["size"]:
        raise ValueError("give the smaller size first")
    for key in ("scenario_sha256", "commit"):
        if small["provenance"][key] != large["provenance"][key]:
            raise ValueError(f"the two results have a different {key}")
    sequences = small["fold_of_sequence"].keys()
    if sequences != large["fold_of_sequence"].keys():
        raise ValueError("the two results cover different sequences")
    wrong = [set(result["cross_validated"]["wrong_sequences"]) for result in (small, large)]
    correct = [len(sequences) - len(w) for w in wrong]
    return {
        "sizes": [small["size"], large["size"]],
        "sequences": len(sequences),
        "correct": correct,
        "only_smaller_right": sorted(wrong[1] - wrong[0]),
        "only_larger_right": sorted(wrong[0] - wrong[1]),
        "margin": margin,
        "consider_larger": correct[1] - correct[0] >= margin,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("scenario", type=Path)
    parser.add_argument("smaller", type=Path)
    parser.add_argument("larger", type=Path)
    args = parser.parse_args(argv)
    try:
        git = git_state()
        if git["changed"]:
            raise ValueError("uncommitted changes: " + ", ".join(git["changed"]))
        margin = tomllib.loads(args.scenario.read_text())["evaluation"]["size_margin"]
        data = compare(json.loads(args.smaller.read_text()), json.loads(args.larger.read_text()), margin)
    except (OSError, ValueError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    arguments = sys.argv if argv is None else [__file__, *argv]
    data["provenance"] = {
        "script": str(Path(__file__).resolve().relative_to(ROOT)),
        "commit": git["commit"],
        "command": shlex.join([Path(sys.executable).name, *arguments]),
        "inputs": {path.name: sha256(path) for path in (args.smaller, args.larger)},
    }
    DERIVED_FALL.mkdir(parents=True, exist_ok=True)
    output = DERIVED_FALL / "compare-{}-{}.json".format(*data["sizes"])
    output.write_text(json.dumps(data, indent=1) + "\n")
    for size, correct in zip(data["sizes"], data["correct"], strict=True):
        print(f"{size}: {correct} of {data['sequences']} sequences right")
    print("only the smaller size right:", ", ".join(data["only_smaller_right"]) or "none")
    print("only the larger size right:", ", ".join(data["only_larger_right"]) or "none")
    print("consider the larger size" if data["consider_larger"] else "keep the smaller size")
    print(f"written to {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
