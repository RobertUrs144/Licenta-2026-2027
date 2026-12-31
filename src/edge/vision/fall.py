"""Decides from the person boxes over time whether someone has fallen.

A quick drop of the top of the box starts a candidate. It becomes a fall if the person is not
seen upright again for stay_s. Uses timestamps only, so it works at any frame rate, live or offline.
"""

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass

from vision.detector import Detection

TOLERANCE_S = 1e-6  # rounding of added times


@dataclass(frozen=True, slots=True)
class FallParams:
    down_ratio: float  # box height / width at or below this is "down"
    drop_fraction: float  # how far the top of the box must fall, in heights of the person
    drop_s: float  # within this time
    conf: float  # boxes below this score are ignored
    lost_counts: bool  # after a drop, a person who is not detected counts as down
    stay_s: float  # not seen upright for this long after the drop: a fall
    settle_s: float  # upright for this long: not a fall, or ready for the next one
    forget_s: float  # a person lost for this long is forgotten, unless a drop came before


@dataclass(frozen=True, slots=True)
class Fall:
    t_drop: float
    t_alarm: float


class FallRule:
    """Follows one person. Call update() for every processed frame, in time order."""

    def __init__(self, params: FallParams):
        self.params = params
        self._forget()

    def _forget(self) -> None:
        self.down = False  # posture now; for a lost person the assumed one
        self._person: Detection | None = None  # last box of the followed person
        self._seen_t = 0.0
        self._history: deque[tuple[float, float, float]] = deque()  # time, top, height
        self._t_drop: float | None = None  # set from the drop until the person is upright again
        self._alarmed = False
        # Time spent in each posture since the drop. Only the time between two frames with the
        # same posture counts, so a single wrong or missed frame changes little.
        self._down_s = self._upright_s = 0.0
        self._previous: tuple[float, str] | None = None  # time and posture of the previous frame

    def update(self, t: float, people: Sequence[Detection]) -> Fall | None:
        person = self._follow(t, [p for p in people if p.score >= self.params.conf])
        if person:
            self._person, self._seen_t = person, t
            self.down = _height(person) <= self.params.down_ratio * _width(person)
            if self._dropped(t, person) and self._t_drop is None:
                self._t_drop = t
        elif self._t_drop is not None and self.params.lost_counts:
            self.down = True
        elif t - self._seen_t > self.params.forget_s and (self._t_drop is None or not self._waiting()):
            self._forget()
        return None if self._t_drop is None else self._after_drop(t, person is not None)

    def _waiting(self) -> bool:
        """After a drop: an alarm is active, or the person was last seen down."""
        return self._alarmed or self.down

    def _follow(self, t: float, people: list[Detection]) -> Detection | None:
        last = self._person
        if last is None:
            return max(people, key=lambda p: p.score, default=None)
        # The longer the person was not detected, the farther they may have moved.
        reach = max(_height(last), _width(last)) * (1 + t - self._seen_t)
        near = [p for p in people if _distance(p, last) <= reach]
        if self._t_drop is None:
            # Weighted by score, so that a weak false box cannot hold on to the rule.
            return max(near, key=lambda p: p.score / (1 + _distance(p, last) / reach), default=None)
        return min(near, key=lambda p: _distance(p, last), default=None)

    def _dropped(self, t: float, person: Detection) -> bool:
        while self._history and t - self._history[0][0] > self.params.drop_s:
            self._history.popleft()
        drop = max(((person.y1 - top) / height for _, top, height in self._history), default=0.0)
        self._history.append((t, person.y1, _height(person)))
        return drop >= self.params.drop_fraction

    def _after_drop(self, t: float, seen: bool) -> Fall | None:
        posture = "down" if self.down else "upright" if seen else "unknown"
        if self._previous and self._previous[1] == posture:
            if posture == "down":
                self._down_s += t - self._previous[0]
            elif posture == "upright":
                self._upright_s += t - self._previous[0]
        self._previous = (t, posture)
        if self.down and seen:
            self._upright_s = 0.0
        if self._upright_s >= self.params.settle_s - TOLERANCE_S:
            person, history = self._person, self._history
            self._forget()
            self._person, self._seen_t, self._history = person, t, history
        elif not self._alarmed and self._down_s >= self.params.stay_s - TOLERANCE_S:
            self._alarmed = True
            return Fall(self._t_drop, t)
        return None


def _height(p: Detection) -> float:
    return p.y2 - p.y1


def _width(p: Detection) -> float:
    return p.x2 - p.x1


def _distance(a: Detection, b: Detection) -> float:
    return (((a.x1 + a.x2 - b.x1 - b.x2) / 2) ** 2 + ((a.y1 + a.y2 - b.y1 - b.y2) / 2) ** 2) ** 0.5
