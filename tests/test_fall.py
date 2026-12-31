"""The fall rule on made-up boxes: a scene is a function of time that returns the people in view."""

import random

import pytest

from vision.detector import Detection
from vision.fall import Fall, FallParams, FallRule


def params(**changes) -> FallParams:
    values = dict(down_ratio=1.0, drop_fraction=0.45, drop_s=0.8, conf=0.25, lost_counts=True,
                  stay_s=2.0, settle_s=1.0, forget_s=2.0)  # fmt: skip
    return FallParams(**(values | changes))


def box(x=100.0, top=100.0, h=200.0, w=80.0, score=0.9) -> Detection:
    return Detection(x, top, x + w, top + h, score)


STAND = box()
LYING = box(x=60, top=260, h=60, w=200)


def mix(a: Detection, b: Detection, share: float) -> Detection:
    share = min(1.0, max(0.0, share))
    fields = ("x1", "y1", "x2", "y2")
    return Detection(*(getattr(a, f) + share * (getattr(b, f) - getattr(a, f)) for f in fields), a.score)


def moves(*keys):
    """Scene of one person: (time, box) keys, linear in between."""

    def scene(t):
        for (t0, a), (t1, b) in zip(keys, keys[1:], strict=False):
            if t < t1:
                return [mix(a, b, (t - t0) / (t1 - t0))]
        return [keys[-1][1]]

    return scene


SIT = box(top=180, h=120, w=100)
BENT = box(top=190, h=110, w=130)
CHAIR = SIT
SCENES = {  # name: (scene, alarms)
    "quick fall": (moves((0, STAND), (1, STAND), (1.4, LYING)), 1),
    "slow lying down": (moves((0, STAND), (1, STAND), (6, LYING)), 0),
    "bending and rising": (moves((0, STAND), (1, STAND), (1.5, BENT), (2.2, BENT), (2.7, STAND)), 0),
    "quick sitting": (moves((0, STAND), (1, STAND), (1.4, SIT)), 0),
    "fall from a chair": (moves((0, CHAIR), (1, CHAIR), (1.4, LYING)), 1),
}


def times(rate, end=7.0):
    if rate == "irregular":
        rng, t, out = random.Random(1), 0.0, []
        while t < end:
            out.append(t)
            t += rng.uniform(0.03, 0.15)
        return out
    return [i / rate for i in range(int(end * rate))]


def run(scene, ts, p=None) -> list[Fall]:
    rule = FallRule(p or params())
    return [fall for t in ts if (fall := rule.update(t, scene(t)))]


def feed(rule, *steps):
    """steps: (time, box or None)."""
    return [fall for t, person in steps if (fall := rule.update(t, [person] if person else []))]


@pytest.mark.parametrize("rate", [10, 15, 30, "irregular"])
@pytest.mark.parametrize("name", SCENES)
def test_same_decision_at_any_frame_rate(name, rate):
    scene, expected = SCENES[name]
    alarms = run(scene, times(rate))
    assert len(alarms) == expected
    for fall in alarms:
        assert 1.0 < fall.t_drop <= 1.55 and 2.0 - 1e-6 <= fall.t_alarm - fall.t_drop <= 2.3


@pytest.mark.parametrize(
    "last_box, lost_counts, expected",
    [
        (box(top=200, h=150), True, 1),  # dropped, never detected lying
        (box(top=200, h=150), False, 0),
        (LYING, True, 1),  # one box of the lying person, then lost
        (LYING, False, 1),
    ],
)
def test_lost_after_the_drop(last_box, lost_counts, expected):
    rule = FallRule(params(lost_counts=lost_counts))
    steps = [(0.0, STAND), (0.25, last_box)] + [(0.25 + i / 4, None) for i in range(1, 30)]
    assert len(feed(rule, *steps)) == expected


def test_one_wrong_upright_frame_does_not_cancel():
    rule = FallRule(params())
    steps = [(i / 4, LYING) for i in range(1, 12)]
    steps[3] = (1.0, box(top=250, h=120))
    # Later by the two steps next to the wrong frame, which do not count as down.
    assert feed(rule, (0.0, STAND), *steps) == [Fall(0.25, 2.75)]


@pytest.mark.parametrize("missed", [{5}, {3, 9}, {2, 6, 10, 14, 18, 22, 26}])
def test_standing_with_missed_frames_after_a_jump(missed):
    """A drop-like jump of the box, then standing with single missed frames."""
    rule = FallRule(params())
    steps = [(i / 10, None if i in missed else box(top=200, h=190)) for i in range(1, 60)]
    assert feed(rule, (0.0, STAND), *steps) == []


def test_missed_frame_after_the_person_stood_up_again():
    """Crouched for 1.5 s, then standing. One missed frame afterwards must not raise an alarm:
    the person was seen upright again within stay_s."""
    rule = FallRule(params())
    crouch = [(i / 4, BENT) for i in range(1, 7)]  # 0.25 to 1.5 s
    standing = [(1.75, STAND), (2.0, STAND), (2.25, None), (2.5, STAND)]
    assert feed(rule, (0.0, STAND), *crouch, *standing) == []


def test_two_stray_upright_boxes_do_not_count_as_one_second_upright():
    """ADR: a person not detected after a drop counts as down, and only 1 s upright cancels."""
    rule = FallRule(params())
    stray = box(top=250, h=120)
    steps = [(0.0, STAND), (0.25, LYING), (0.5, stray)]
    steps += [(0.5 + i / 4, None) for i in range(1, 5)] + [(1.75, stray)]
    steps += [(1.75 + i / 4, None) for i in range(1, 12)]
    assert len(feed(rule, *steps)) == 1


@pytest.mark.parametrize("other_x, other_score", [(500, 0.99), (600, 0.5)])
def test_second_person_does_not_take_over(other_x, other_score):
    fall, _ = SCENES["quick fall"]
    for first_seen in (0.0, 1.7):  # in view from the start (lower score) or entering later

        def scene(t, first_seen=first_seen):
            other = box(x=other_x + 20 * t, score=other_score if first_seen else 0.5)
            return fall(t) + ([other] if t >= first_seen else [])

        assert len(run(scene, times(15))) == 1


def test_bystander_who_drops_is_not_followed():
    other = moves((0, box(x=600, score=0.5)), (1, box(x=600, score=0.5)), (1.4, box(x=560, top=260, h=60)))
    assert run(lambda t: [STAND, *other(t)], times(15)) == []


def test_weak_false_box_does_not_hold_on_to_the_rule():
    """The person is missed for one frame and only a piece of furniture is detected."""
    furniture = box(x=200, top=200, h=100, w=90, score=0.3)
    rule = FallRule(params())
    feed(rule, (0.0, STAND))
    rule.update(0.1, [furniture])
    fall = moves((0.2, STAND), (1, STAND), (1.4, LYING))
    alarms = [f for i in range(2, 60) if (f := rule.update(i / 10, [furniture, *fall(i / 10)]))]
    assert len(alarms) == 1


def test_far_person_does_not_cancel_a_fall():
    """The fallen person is not detected, and someone else stands at the other end of the room."""
    rule = FallRule(params())
    steps = [(0.25 + i / 4, box(x=900)) for i in range(1, 4)] + [(1.25 + i / 4, None) for i in range(12)]
    assert len(feed(rule, (0.0, STAND), (0.25, LYING), *steps)) == 1


@pytest.mark.parametrize("lost_counts, expected", [(True, 1), (False, 1)])
def test_long_gap_then_one_upright_box(lost_counts, expected):
    """The time without a detection never counts as time upright."""
    rule = FallRule(params(lost_counts=lost_counts))
    steps = [(0.25, box(top=200, h=150)), *((0.5 + i / 4, None) for i in range(5))]
    steps += [(1.75, box(top=250, h=120)), *((2.0 + i / 4, LYING) for i in range(12))]
    assert len(feed(rule, (0.0, STAND), *steps)) == expected


def test_found_again_far_away_is_the_same_person():
    rule = FallRule(params())
    far_lying = box(x=900, top=260, h=60, w=200)
    steps = [(0.0, STAND), (0.25, box(top=200, h=150))] + [(0.5 + i / 4, None) for i in range(3)]
    steps += [(1.25 + i / 4, far_lying) for i in range(8)]
    assert len(feed(rule, *steps)) == 1
    assert rule.down


def test_one_alarm_per_fall_then_rearmed():
    scene = moves((0, STAND), (1, STAND), (1.4, LYING), (8, LYING), (9, STAND), (12, STAND), (12.4, LYING))
    alarms = run(scene, times(15, 20))
    assert len(alarms) == 2 and alarms[1].t_drop > 12


@pytest.mark.parametrize("gap, taken", [(2.0, STAND), (2.01, box(x=900, score=0.99))])
def test_forgetting(gap, taken):
    """Up to forget_s the nearest person is kept; after it the best score is taken."""
    rule = FallRule(params())
    feed(rule, (0.0, STAND), (1.0, None))
    near, far = box(score=0.5), box(x=900, top=260, h=60, w=200, score=0.99)
    rule.update(gap, [])  # the frames in between have no person
    rule.update(gap + 0.05, [near, far])
    assert rule.down is (taken.x1 == 900)


def test_a_candidate_is_not_forgotten():
    rule = FallRule(params(forget_s=0.5))
    assert len(feed(rule, (0.0, STAND), (0.25, LYING), (5.0, None), (7.5, None))) == 1


def test_low_scores_are_ignored():
    rule = FallRule(params(conf=0.25))
    assert feed(rule, (0.0, STAND), (0.25, box(top=260, h=60, w=200, score=0.249))) == [] and not rule.down
    rule.update(0.5, [box(top=260, h=60, w=200, score=0.25)])
    assert rule.down


def test_posture_while_seen_lost_and_forgotten():
    for lost_counts in (True, False):
        rule = FallRule(params(lost_counts=lost_counts))
        seen = [(rule.update(t, people), rule.down)[1] for t, people in
                [(0.0, []), (0.1, [LYING]), (0.2, []), (2.5, []), (2.6, [STAND])]]  # fmt: skip
        assert seen == [False, True, True, False, False]


@pytest.mark.parametrize(
    "top, height, t, dropped",
    [(200, 100, 0.75, True), (199.9, 100, 0.75, False), (200, 100, 0.76, False)],
)
def test_exact_drop_limits(top, height, t, dropped):
    rule = FallRule(params(drop_fraction=0.5, drop_s=0.75))
    lying = box(top=top, h=height, w=200)
    assert len(feed(rule, (0.0, STAND), (t, lying), (t + 2.0, lying))) == dropped


@pytest.mark.parametrize("height, down", [(80.0, True), (80.1, False)])
def test_exact_down_ratio(height, down):
    rule = FallRule(params(down_ratio=1.0))
    rule.update(0.0, [box(h=height, w=80)])
    assert rule.down is down


@pytest.mark.parametrize("alarm_at, count", [(2.25, 1), (2.249, 0)])
def test_exact_stay(alarm_at, count):
    assert len(feed(FallRule(params()), (0.0, STAND), (0.25, LYING), (alarm_at, LYING))) == count


@pytest.mark.parametrize("last_upright, count", [(2.0, 0), (1.99, 1)])
def test_exact_settle(last_upright, count):
    upright = box(top=250, h=120)
    steps = [(0.0, STAND), (0.25, LYING), (1.0, upright), (last_upright, upright)]
    assert len(feed(FallRule(params()), *steps, (2.5, LYING), (4.5, LYING))) == count
