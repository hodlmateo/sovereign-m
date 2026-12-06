"""Collect votes from independent voters and turn them into one decision.

A vote has a direction (+1 long, -1 short, 0 abstain) and a confidence in
[0, 1]. The weighted score is the confidence-weighted average direction over
the total weight of every voter, so an abstention pulls the score toward zero
instead of being ignored. Risk is not a voter: ``RiskBook.veto`` runs after
this and its answer is final.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

LONG = "long"
SHORT = "short"
HOLD = "hold"


@dataclass(frozen=True)
class Vote:
    voter: str
    direction: int
    confidence: float = 1.0
    reason: str = ""

    def __post_init__(self) -> None:
        if self.direction not in (-1, 0, 1):
            raise ValueError("direction must be -1, 0, or 1")
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be between 0 and 1")


@dataclass(frozen=True)
class Decision:
    action: str
    score: float
    confidence: float
    votes: tuple[Vote, ...]
    reason: str


Voter = Callable[[Any], Vote]


def collect_votes(voters: Mapping[str, Voter], context: Any) -> list[Vote]:
    """Ask every voter once. A voter that fails or returns junk abstains.

    A broken voter must not take the desk down, and it must not be able to
    push the score either way, so the failure is recorded as a zero-confidence
    abstention with the error in the reason.
    """
    votes: list[Vote] = []
    for name, voter in voters.items():
        try:
            vote = voter(context)
        except Exception as exc:  # noqa: BLE001 - any voter failure becomes an abstention
            votes.append(Vote(name, 0, 0.0, f"error: {exc!r}"))
            continue
        if not isinstance(vote, Vote):
            votes.append(Vote(name, 0, 0.0, "error: voter did not return a Vote"))
            continue
        votes.append(vote)
    return votes


def weighted_decision(
    votes: Sequence[Vote],
    weights: Mapping[str, float],
    *,
    threshold: float = 0.5,
    default_weight: float = 1.0,
) -> Decision:
    """Weighted average of ``direction * confidence``; act only past ``threshold``."""
    if not 0.0 < threshold <= 1.0:
        raise ValueError("threshold must be in (0, 1]")
    if default_weight < 0:
        raise ValueError("default_weight must not be negative")
    for name, weight in weights.items():
        if weight < 0:
            raise ValueError(f"weight for {name} must not be negative")
    votes = tuple(votes)
    total = 0.0
    signed = 0.0
    for vote in votes:
        weight = weights.get(vote.voter, default_weight)
        total += weight
        signed += weight * vote.direction * vote.confidence
    if total <= 0.0:
        return Decision(HOLD, 0.0, 0.0, votes, "no weight on any vote")
    score = signed / total
    if score >= threshold:
        action = LONG
    elif score <= -threshold:
        action = SHORT
    else:
        action = HOLD
    reason = f"score {score:+.2f} against threshold {threshold:.2f}"
    return Decision(action, score, abs(score), votes, reason)
