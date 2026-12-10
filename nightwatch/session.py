"""Per-session isolated state, async serialization lock, and gap-timeout sequencer."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from nightwatch.models import Hold, Ruleset
from nightwatch.pipeline import PLAIN_ACK, process_event

if TYPE_CHECKING:
    from nightwatch.compiler import RuleCompiler

logger = logging.getLogger("nightwatch.session")


def event_digest(ev: dict[str, Any]) -> str:
    """Canonical SHA-256 digest of event payload excluding network-delay received_at."""
    canonical = {k: v for k, v in ev.items() if k != "received_at"}
    encoded = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(slots=True)
class PendingEvent:
    """Buffered event waiting for its turn in seq order."""

    ev: dict[str, Any]
    digest: str
    fut: asyncio.Future[tuple[int, dict[str, Any]]]


class Session:
    """Isolated state and strict seq-order sequencer for one simulated night."""

    def __init__(self, sid: str, config: dict[str, Any], compiler: RuleCompiler) -> None:
        self.sid = sid
        self.compiler = compiler
        self.next_seq: int = 1
        self.pending: dict[int, PendingEvent] = {}
        self.results: dict[int, tuple[int, dict[str, Any], str]] = {}
        self.given_up: set[int] = set()

        self.gap_ms: int = config["gap_timeout_ms"]
        self.cap: int = config["hold_capacity_per_hour"]
        self.bal: dict[str, int] = {
            acct["account_id"]: acct["balance"] for acct in config["accounts"]
        }
        self.frozen: set[str] = set()
        self.holds: dict[int, Hold] = {}
        self.hold_used: dict[tuple[int, int, int, int], int] = {}
        self.fraud_payees: set[str] = set()
        self.history: list[dict[str, Any]] = []
        self.ts_monotonic: bool = True
        self.processed_events: dict[int, dict[str, Any]] = {}

        default_cfg = config["rules"]["default"]
        self.ruleset = Ruleset(
            version=config["rules"]["version"],
            default_decision=default_cfg["decision"],
            default_reason=default_cfg["reason"],
            rules=(),
        )

        self.lock = asyncio.Lock()
        self.gap_seq: int | None = None
        self._gap_handle: asyncio.TimerHandle | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    async def submit(self, ev: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Submit a validated event into the sequencer and await its ordered response."""
        seq: int = ev["seq"]
        h = event_digest(ev)

        if seq in self.results:
            st, body, h0 = self.results[seq]
            if h != h0:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return st, body

        if seq < self.next_seq:
            return 409, {"error": "STALE_SEQ"}

        existing = self.pending.get(seq)
        if existing is not None:
            if existing.digest != h:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return await asyncio.shield(existing.fut)

        loop = asyncio.get_running_loop()
        pending = PendingEvent(ev=ev, digest=h, fut=loop.create_future())
        self.pending[seq] = pending
        # Speculatively pre-warm RULES_UPDATE compilation into the shared text cache
        # while waiting behind a gap or lock, keeping total response latency minimal.
        if ev["type"] == "RULES_UPDATE" and seq > self.next_seq:
            self._spawn_bg(self.compiler.prewarm_ruleset(ev["rules"]))
        await asyncio.shield(self._spawn_bg(self._pump()))
        return await asyncio.shield(pending.fut)

    def _spawn_bg(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def _pump(self) -> None:
        async with self.lock:
            await self._pump_locked()

    async def _pump_locked(self) -> None:
        while (p := self.pending.get(self.next_seq)) is not None:
            res = await self._process_safe(p.ev)
            self.results[p.ev["seq"]] = (res[0], res[1], p.digest)
            self.next_seq += 1
            self.pending.pop(p.ev["seq"], None)
            if not p.fut.done():
                p.fut.set_result(res)
        self._arm_gap_timer_locked()

    async def _process_safe(self, ev: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        try:
            return await process_event(self, ev)
        except Exception:
            logger.exception("Unhandled error processing session=%s seq=%s type=%s", self.sid, ev.get("seq"), ev.get("type"))
            return 200, dict(PLAIN_ACK)

    def _arm_gap_timer_locked(self) -> None:
        if self.pending and self.next_seq not in self.pending:
            seq = self.next_seq
            if self.gap_seq != seq:
                if self._gap_handle is not None:
                    self._gap_handle.cancel()
                self.gap_seq = seq
                loop = asyncio.get_running_loop()
                self._gap_handle = loop.call_later(
                    self.gap_ms / 1000.0,
                    lambda s=seq: self._spawn_bg(self._expire(s)),
                )
        else:
            if self._gap_handle is not None:
                self._gap_handle.cancel()
                self._gap_handle = None
            self.gap_seq = None

    async def _expire(self, seq: int) -> None:
        async with self.lock:
            if self.next_seq != seq or seq in self.pending or not self.pending:
                return
            lo = min(self.pending)
            self.given_up.update(range(seq, lo))
            self.next_seq = lo
            self.gap_seq = None
            self._gap_handle = None
            await self._pump_locked()
