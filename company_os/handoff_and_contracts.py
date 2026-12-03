"""Version-bound optimistic-concurrency commit contracts & 5-field multi-agent handoff envelopes.

Implements two multi-agent coordination safeguards:
1. ``VersionBoundCommitContract`` (RevGuard pattern, arXiv:2611.40161): binds every agent write
   to ``(base_sha256, allowed_paths, preview_diff_sha256)`` so concurrent lanes never silently
   clobber newer repository or knowledge-store revisions (0 stale-read overwrites).
2. ``HandoffConstraintEnvelope`` (arXiv:2612.01514): enforces a non-empty 5-field handoff packet
   (``goal_done_criteria``, ``hard_constraints``, ``verified_facts``, ``touched_paths_hashes``,
   ``open_risks``) to prevent mid-task constraint amnesia when Agent A hands off to Agent B.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Mapping, Sequence


def sha256_text(text: str) -> str:
    """Return canonical hex SHA-256 of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CommitContractVerdict:
    """Result of verifying a version-bound multi-agent write contract."""

    accepted: bool
    reason: str
    stale_paths: tuple[str, ...]
    unauthorized_paths: tuple[str, ...]
    new_hashes: dict[str, str]


@dataclass(frozen=True)
class VersionBoundCommitContract:
    """Immutable write contract pinned to exact base hashes and allowed file paths."""

    agent_id: str
    allowed_paths: tuple[str, ...]
    expected_base_hashes: Mapping[str, str]
    proposed_contents: Mapping[str, str]
    preview_diff_sha256: str

    @classmethod
    def create(
        cls,
        *,
        agent_id: str,
        allowed_paths: Sequence[str],
        expected_base_hashes: Mapping[str, str],
        proposed_contents: Mapping[str, str],
    ) -> VersionBoundCommitContract:
        clean_agent = agent_id.strip()
        if not clean_agent:
            raise ValueError("agent_id must be non-empty")
        clean_allowed = tuple(sorted({p.strip() for p in allowed_paths if p.strip()}))
        if not clean_allowed:
            raise ValueError("allowed_paths must be non-empty")
        if not proposed_contents:
            raise ValueError("proposed_contents must be non-empty")

        canonical_diff = "\n".join(
            f"{path}:{sha256_text(content)}"
            for path, content in sorted(proposed_contents.items())
        )
        return cls(
            agent_id=clean_agent,
            allowed_paths=clean_allowed,
            expected_base_hashes=dict(expected_base_hashes),
            proposed_contents=dict(proposed_contents),
            preview_diff_sha256=sha256_text(canonical_diff),
        )

    def verify_and_commit(self, live_store: Mapping[str, str]) -> CommitContractVerdict:
        """Verify path authorization, preview digest integrity, and optimistic base hashes."""
        allowed_set = set(self.allowed_paths)
        unauthorized = sorted(p for p in self.proposed_contents if p not in allowed_set)
        if unauthorized:
            return CommitContractVerdict(
                accepted=False,
                reason="Write touches paths outside contract allowed_paths",
                stale_paths=(),
                unauthorized_paths=tuple(unauthorized),
                new_hashes={},
            )

        expected_preview = sha256_text(
            "\n".join(
                f"{path}:{sha256_text(content)}"
                for path, content in sorted(self.proposed_contents.items())
            )
        )
        if expected_preview != self.preview_diff_sha256:
            return CommitContractVerdict(
                accepted=False,
                reason="preview_diff_sha256 mismatch against proposed_contents",
                stale_paths=(),
                unauthorized_paths=(),
                new_hashes={},
            )

        stale: list[str] = []
        for path in sorted(self.proposed_contents):
            live_content = live_store.get(path)
            live_hash = sha256_text(live_content) if live_content is not None else "ABSENT"
            expected_hash = self.expected_base_hashes.get(path, "ABSENT")
            if live_hash != expected_hash:
                stale.append(path)

        if stale:
            return CommitContractVerdict(
                accepted=False,
                reason="Stale base revision detected; refresh state before retrying commit",
                stale_paths=tuple(stale),
                unauthorized_paths=(),
                new_hashes={},
            )

        merged_hashes = {
            path: sha256_text(content) for path, content in sorted(self.proposed_contents.items())
        }
        return CommitContractVerdict(
            accepted=True,
            reason="Version-bound commit verified cleanly",
            stale_paths=(),
            unauthorized_paths=(),
            new_hashes=merged_hashes,
        )


@dataclass(frozen=True)
class HandoffValidationResult:
    """Validation result for a 5-field inter-agent handoff packet."""

    accepted: bool
    completeness_score: float
    missing_or_weak_fields: tuple[str, ...]
    envelope_sha256: str


def validate_handoff_envelope(
    *,
    from_agent: str,
    to_agent: str,
    goal_done_criteria: str,
    hard_constraints: Sequence[str],
    verified_facts: Sequence[str],
    touched_paths_hashes: Mapping[str, str],
    open_risks: Sequence[str],
) -> HandoffValidationResult:
    """Enforce all 5 handoff fields to eliminate mid-task constraint loss (arXiv:2612.01514)."""
    if not from_agent.strip() or not to_agent.strip():
        raise ValueError("from_agent and to_agent must be non-empty")
    if from_agent.strip() == to_agent.strip():
        raise ValueError("from_agent and to_agent must be distinct roles")

    missing: list[str] = []
    if len(goal_done_criteria.strip()) < 10:
        missing.append("goal_done_criteria")
    clean_constraints = [c.strip() for c in hard_constraints if c.strip()]
    if not clean_constraints:
        missing.append("hard_constraints")
    clean_facts = [f.strip() for f in verified_facts if f.strip()]
    if not clean_facts:
        missing.append("verified_facts")
    clean_paths = {k.strip(): v.strip() for k, v in touched_paths_hashes.items() if k.strip() and v.strip()}
    if not clean_paths:
        missing.append("touched_paths_hashes")
    clean_risks = [r.strip() for r in open_risks if r.strip()]
    if not clean_risks:
        missing.append("open_risks")

    score = (5 - len(missing)) / 5.0
    canonical = "|".join(
        [
            from_agent.strip(),
            to_agent.strip(),
            goal_done_criteria.strip(),
            ";".join(clean_constraints),
            ";".join(clean_facts),
            ";".join(f"{k}={v}" for k, v in sorted(clean_paths.items())),
            ";".join(clean_risks),
        ]
    )
    return HandoffValidationResult(
        accepted=len(missing) == 0,
        completeness_score=round(score, 4),
        missing_or_weak_fields=tuple(missing),
        envelope_sha256=sha256_text(canonical),
    )
