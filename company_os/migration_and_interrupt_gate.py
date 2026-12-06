"""Contract-Driven Multi-Repo Migration Clusterer & Mixed-Initiative WeakProxy Gate (v1.3.0).

Implements two multi-repository engineering orchestration primitives:
1. ``MigrationEditClusterer`` (Microsoft ``Compose``, arXiv:2612.06202 + WIP-capped Work Streams):
   normalizes cross-repo AST/code transformation hunks into canonical structural signatures so
   hundreds of repository edits compress into bounded principal-reviewable clusters, while
   enforcing per-stream pull request WIP backpressure (``max_open_prs=2``).
2. ``MixedInitiativeInterruptGate`` (CPU ``WeakProxy`` + Decision-Theoretic Interrupt Utility):
   filters routine webhooks on CPU without waking frontier GPU models, and stages human alerts
   into a permissioned outbox only when ``expected_benefit * p_helpful - (1 - p_helpful) * fp_cost``
   clears ``min_utility_threshold``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Mapping, Sequence

_STRING_LIT_RE = re.compile(r"(?:'[^'\\]*(?:\\.[^'\\]*)*'|\"[^\"\\]*(?:\\.[^\"\\]*)*\")")
_NUMBER_LIT_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_IDENT_RE = re.compile(r"\b[a-z_][a-z0-9_]*\b")
_WHITESPACE_RE = re.compile(r"\s+")

# Preserve language keywords and common SDK/API structural tokens while canonicalizing local vars
_PRESERVED_TOKENS: frozenset[str] = frozenset(
    {
        "async",
        "await",
        "def",
        "class",
        "return",
        "import",
        "from",
        "as",
        "with",
        "try",
        "except",
        "raise",
        "if",
        "else",
        "elif",
        "for",
        "in",
        "not",
        "and",
        "or",
        "none",
        "true",
        "false",
        "client",
        "connect",
        "tls",
        "pqc",
        "ml_kem",
        "auth",
        "token",
        "timeout",
        "session",
        "request",
        "response",
        "verify",
    }
)


def canonicalize_edit_pattern(before_code: str, after_code: str) -> str:
    """Normalize local identifiers and literals to extract a structural AST-like edit signature."""

    def _norm(snippet: str) -> str:
        s = _STRING_LIT_RE.sub("<STR>", snippet.strip())
        s = _NUMBER_LIT_RE.sub("<NUM>", s)

        def _replace_ident(match: re.Match[str]) -> str:
            tok = match.group(0)
            if tok.lower() in _PRESERVED_TOKENS:
                return tok
            return "<ID>"

        s = _IDENT_RE.sub(_replace_ident, s)
        return _WHITESPACE_RE.sub(" ", s).strip()

    return f"{_norm(before_code)} ==> {_norm(after_code)}"


@dataclass(frozen=True)
class RepoMigrationEdit:
    """Candidate repository edit produced under a shared migration contract."""

    repo_name: str
    workstream: str
    file_path: str
    before_code: str
    after_code: str
    tests_passed: bool = True


@dataclass(frozen=True)
class EditClusterSummary:
    """Grouped structural transformation pattern for batch principal review."""

    cluster_id: str
    canonical_signature: str
    edit_count: int
    repositories: tuple[str, ...]
    representative_repo: str
    representative_file: str


@dataclass(frozen=True)
class ScheduledMigrationPR:
    """Per-repository PR dispatch decision under WIP-capped workstream backpressure."""

    repo_name: str
    workstream: str
    cluster_id: str
    status: str  # "DISPATCH_PR" | "QUEUED_WIP_BACKPRESSURE" | "BLOCKED_FAILING_TESTS"


@dataclass(frozen=True)
class MigrationClusterReport:
    """Summary of multi-repository edit clustering and WIP-capped PR queue scheduling."""

    total_edits: int
    cluster_count: int
    compression_ratio: float
    dispatched_pr_count: int
    queued_backpressure_count: int
    blocked_failing_count: int
    clusters: tuple[EditClusterSummary, ...]
    schedule: tuple[ScheduledMigrationPR, ...]


class MigrationEditClusterer:
    """Clusters multi-repo edits by structural pattern and enforces WIP<=max_open_prs queues."""

    def __init__(self, *, max_open_prs_per_stream: int = 2) -> None:
        if max_open_prs_per_stream < 1:
            raise ValueError("max_open_prs_per_stream must be >= 1")
        self.max_open_prs_per_stream = max_open_prs_per_stream

    def cluster_and_schedule(
        self,
        edits: Sequence[RepoMigrationEdit],
        *,
        open_prs_by_stream: Mapping[str, int] | None = None,
        approved_cluster_ids: Sequence[str] | None = None,
    ) -> MigrationClusterReport:
        """Group edits into structural clusters and schedule PRs within workstream WIP limits."""
        if not edits:
            raise ValueError("edits must contain at least one RepoMigrationEdit")

        buckets: dict[str, list[RepoMigrationEdit]] = {}
        sig_to_cid: dict[str, str] = {}

        for ed in edits:
            if not ed.repo_name.strip() or not ed.workstream.strip():
                raise ValueError("repo_name and workstream must be non-empty")
            sig = canonicalize_edit_pattern(ed.before_code, ed.after_code)
            if sig not in sig_to_cid:
                digest = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:10]
                sig_to_cid[sig] = f"CLUST-{digest}"
            buckets.setdefault(sig, []).append(ed)

        cluster_summaries: list[EditClusterSummary] = []
        for sig, group in sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            cid = sig_to_cid[sig]
            repos = tuple(sorted({g.repo_name for g in group}))
            rep = group[0]
            cluster_summaries.append(
                EditClusterSummary(
                    cluster_id=cid,
                    canonical_signature=sig,
                    edit_count=len(group),
                    repositories=repos,
                    representative_repo=rep.repo_name,
                    representative_file=rep.file_path,
                )
            )

        live_open: dict[str, int] = {
            k: max(0, int(v)) for k, v in (open_prs_by_stream or {}).items()
        }
        approved_set = set(approved_cluster_ids) if approved_cluster_ids is not None else None

        # Deduplicate per (repo_name, workstream) for PR dispatch accounting
        seen_repo_prs: set[tuple[str, str]] = set()
        scheduled: list[ScheduledMigrationPR] = []
        dispatched = queued = blocked = 0

        for ed in edits:
            sig = canonicalize_edit_pattern(ed.before_code, ed.after_code)
            cid = sig_to_cid[sig]
            key = (ed.repo_name, ed.workstream)
            if key in seen_repo_prs:
                continue
            seen_repo_prs.add(key)

            if not ed.tests_passed or (approved_set is not None and cid not in approved_set):
                status = "BLOCKED_FAILING_TESTS"
                blocked += 1
            else:
                cur = live_open.get(ed.workstream, 0)
                if cur < self.max_open_prs_per_stream:
                    status = "DISPATCH_PR"
                    live_open[ed.workstream] = cur + 1
                    dispatched += 1
                else:
                    status = "QUEUED_WIP_BACKPRESSURE"
                    queued += 1

            scheduled.append(
                ScheduledMigrationPR(
                    repo_name=ed.repo_name,
                    workstream=ed.workstream,
                    cluster_id=cid,
                    status=status,
                )
            )

        compression = round(1.0 - (len(cluster_summaries) / len(edits)), 6)
        return MigrationClusterReport(
            total_edits=len(edits),
            cluster_count=len(cluster_summaries),
            compression_ratio=max(0.0, compression),
            dispatched_pr_count=dispatched,
            queued_backpressure_count=queued,
            blocked_failing_count=blocked,
            clusters=tuple(cluster_summaries),
            schedule=tuple(scheduled),
        )


@dataclass(frozen=True)
class WebhookSignalEvent:
    """Incoming repository or operational event evaluated by the CPU WeakProxy."""

    event_id: str
    event_type: str  # e.g. "heartbeat", "lockfile_bump", "contract_break", "ci_regression"
    changed_lines: int
    touches_contract_surface: bool
    ci_failed: bool
    expected_benefit: float
    p_helpful: float
    fp_cost: float
    target_channel: str = "principal-outbox"


@dataclass(frozen=True)
class InterruptDecision:
    """Per-event WeakProxy and decision-theoretic interrupt verdict."""

    event_id: str
    weak_proxy_woke_gpu: bool
    expected_utility: float
    action: str  # "SLEEP_ZERO_GPU" | "LOG_SILENTLY_NO_INTERRUPT" | "STAGE_PERMISSIONED_OUTBOX"
    outbox_channel: str | None


@dataclass(frozen=True)
class InterruptBatchReport:
    """Batch evaluation summary across operational webhook events."""

    total_events: int
    gpu_wakeups: int
    zero_gpu_filtered: int
    gpu_wakeup_savings_ratio: float
    staged_outbox_count: int
    silent_log_count: int
    decisions: tuple[InterruptDecision, ...]


_ROUTINE_ZERO_GPU_EVENTS: frozenset[str] = frozenset(
    {"heartbeat", "cron_noop", "lockfile_bump", "format_only", "docs_typo"}
)


class MixedInitiativeInterruptGate:
    """Gates GPU model wakeups via a CPU WeakProxy and expected-utility interruption math."""

    def __init__(self, *, min_utility_threshold: float = 1.0, allowed_channels: Sequence[str] = ("principal-outbox", "ops-review-queue")) -> None:
        self.min_utility_threshold = min_utility_threshold
        clean_channels = tuple(sorted({c.strip() for c in allowed_channels if c.strip()}))
        if not clean_channels:
            raise ValueError("allowed_channels must contain at least one channel")
        self.allowed_channels = clean_channels

    def evaluate_event(self, ev: WebhookSignalEvent) -> InterruptDecision:
        """Evaluate a single event through CPU WeakProxy then expected utility math."""
        if not (0.0 <= ev.p_helpful <= 1.0):
            raise ValueError("p_helpful must satisfy 0.0 <= p_helpful <= 1.0")
        if ev.expected_benefit < 0.0 or ev.fp_cost < 0.0:
            raise ValueError("expected_benefit and fp_cost must be non-negative")

        # Stage 1: Zero-GPU CPU WeakProxy filter
        is_routine = (
            ev.event_type.strip().lower() in _ROUTINE_ZERO_GPU_EVENTS
            and not ev.touches_contract_surface
            and not ev.ci_failed
            and ev.changed_lines < 25
        )
        if is_routine:
            return InterruptDecision(
                event_id=ev.event_id,
                weak_proxy_woke_gpu=False,
                expected_utility=0.0,
                action="SLEEP_ZERO_GPU",
                outbox_channel=None,
            )

        # Stage 2: Decision-theoretic interrupt gate
        utility = round(
            ev.expected_benefit * ev.p_helpful - (1.0 - ev.p_helpful) * ev.fp_cost,
            6,
        )
        if utility > self.min_utility_threshold and ev.target_channel in self.allowed_channels:
            return InterruptDecision(
                event_id=ev.event_id,
                weak_proxy_woke_gpu=True,
                expected_utility=utility,
                action="STAGE_PERMISSIONED_OUTBOX",
                outbox_channel=ev.target_channel,
            )

        return InterruptDecision(
            event_id=ev.event_id,
            weak_proxy_woke_gpu=True,
            expected_utility=utility,
            action="LOG_SILENTLY_NO_INTERRUPT",
            outbox_channel=None,
        )

    def evaluate_batch(self, events: Sequence[WebhookSignalEvent]) -> InterruptBatchReport:
        """Evaluate a stream of operational events and compute GPU wakeup savings."""
        if not events:
            raise ValueError("events must contain at least one WebhookSignalEvent")

        decisions = tuple(self.evaluate_event(e) for e in events)
        wakeups = sum(1 for d in decisions if d.weak_proxy_woke_gpu)
        zero_gpu = len(decisions) - wakeups
        staged = sum(1 for d in decisions if d.action == "STAGE_PERMISSIONED_OUTBOX")
        silent = sum(1 for d in decisions if d.action == "LOG_SILENTLY_NO_INTERRUPT")

        return InterruptBatchReport(
            total_events=len(decisions),
            gpu_wakeups=wakeups,
            zero_gpu_filtered=zero_gpu,
            gpu_wakeup_savings_ratio=round(zero_gpu / len(decisions), 6),
            staged_outbox_count=staged,
            silent_log_count=silent,
            decisions=decisions,
        )
