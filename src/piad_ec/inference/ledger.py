"""Finalize-once decision ledger: the invariant the future decision service must keep (D60).

One final decision per image_id. Results arriving after finalisation (e.g. a late cloud reply) are recorded as late
and NEVER change the decision. Thresholding / routing policy is not implemented here.
"""
from __future__ import annotations

from dataclasses import dataclass, field

DECISIONS = ("accept", "reject", "review")  # review: no model verdict (system failure); see piad_ec.service.policy
SOURCES = ("edge", "cloud", "edge_fallback", "system_failure", "fail_safe")  # system_failure (fail_safe: earlier name)


class AlreadyFinal(RuntimeError):
    pass


@dataclass
class FinalDecision:
    image_id: str
    decision: str
    source: str
    request_ids: tuple[str, ...]
    decided_utc: str


@dataclass
class DecisionLedger:
    """``max_entries`` / ``max_late_results`` bound the memory of a long-running service (None: unbounded). The
    window only needs to cover results that can still arrive (late cloud replies are bounded by the request timeout);
    in the service the database primary key remains the authoritative one-decision-per-item guarantee."""
    _final: dict = field(default_factory=dict)
    late_results: list = field(default_factory=list)
    max_entries: int | None = None
    max_late_results: int | None = None
    evicted: int = 0

    def finalize(self, image_id: str, decision: str, source: str, request_ids: tuple[str, ...], decided_utc: str) -> FinalDecision:
        if decision not in DECISIONS or source not in SOURCES:
            raise ValueError(f"decision must be in {DECISIONS}, source in {SOURCES}")
        if image_id in self._final:
            raise AlreadyFinal(f"{image_id} already decided ({self._final[image_id].decision} by {self._final[image_id].source})")
        d = FinalDecision(image_id, decision, source, tuple(request_ids), decided_utc)
        self._final[image_id] = d
        while self.max_entries is not None and len(self._final) > self.max_entries:
            self._final.pop(next(iter(self._final)))       # oldest decision (dicts keep insertion order)
            self.evicted += 1
        return d

    def is_final(self, image_id: str) -> bool:
        return image_id in self._final

    def get(self, image_id: str) -> FinalDecision | None:
        return self._final.get(image_id)

    def offer_result(self, record: dict, received_utc: str) -> bool:
        """True if the record may still be used for a decision; False (logged as late) if the item is final."""
        if record["image_id"] in self._final:
            self.late_results.append({"image_id": record["image_id"], "request_id": record["request_id"],
                                      "role": record["role"], "received_utc": received_utc,
                                      "final_decision": self._final[record["image_id"]].decision})
            if self.max_late_results is not None and len(self.late_results) > self.max_late_results:
                del self.late_results[0]
            return False
        return True
