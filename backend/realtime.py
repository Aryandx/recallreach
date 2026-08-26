"""
Real-time push and the background refresh timer.

Two pieces:

  EventBus    an in-process publish/subscribe fanout delivered to browsers over
              Server-Sent Events. Chosen over WebSockets because the traffic is
              entirely server-to-client - a pharmacist's browser never streams
              anything back - and SSE reconnects on its own, survives proxies
              that mangle websocket upgrades, and needs no client library.

  Scheduler   an asyncio task that refreshes the CDSCO feed on an interval and
              re-screens every shelf. Runs inside the application process rather
              than as a separate service, so a single-machine deployment needs
              no cron, no container, and no n8n. When n8n is available it can
              drive the same endpoint instead; the two do not conflict, because
              a run that finds nothing new opens no alerts.

Events are tenant-scoped. A subscriber only ever receives events for the
pharmacies its session is a member of, filtered here rather than in the browser.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone

# How often to re-check CDSCO. The portal publishes monthly, so anything under
# an hour is pure waste; the requirement is a same-day guarantee, and four hours
# gives six checks a day at a cost of roughly seven seconds each.
REFRESH_HOURS = float(os.getenv("REFRESH_HOURS", "4"))
# First run happens shortly after boot rather than immediately, so startup is
# not blocked behind a network call.
STARTUP_DELAY_SECONDS = int(os.getenv("STARTUP_DELAY_SECONDS", "20"))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Event:
    kind: str
    payload: dict
    pharmacy_id: int | None = None      # None = broadcast to everyone
    at: str = field(default_factory=_now_iso)
    seq: int = 0

    def sse(self) -> str:
        body = json.dumps({"kind": self.kind, "at": self.at,
                           "seq": self.seq, **self.payload}, default=str)
        return f"id: {self.seq}\nevent: {self.kind}\ndata: {body}\n\n"


class EventBus:
    def __init__(self, history: int = 100):
        self._subscribers: list[tuple[asyncio.Queue, set[int] | None]] = []
        self._history: deque[Event] = deque(maxlen=history)
        self._seq = 0
        self._lock = asyncio.Lock()

    async def publish(self, kind: str, payload: dict,
                      pharmacy_id: int | None = None) -> None:
        async with self._lock:
            self._seq += 1
            event = Event(kind, payload, pharmacy_id, seq=self._seq)
            self._history.append(event)
            targets = list(self._subscribers)

        for queue, allowed in targets:
            if pharmacy_id is not None and allowed is not None and pharmacy_id not in allowed:
                continue
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # A browser that has stopped reading must not stall the server.
                # Dropping is correct: the client resyncs by refetching on
                # reconnect, so a missed frame costs nothing.
                pass

    def publish_soon(self, kind: str, payload: dict,
                     pharmacy_id: int | None = None) -> None:
        """Publish from synchronous code without awaiting."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self.publish(kind, payload, pharmacy_id))

    async def subscribe(self, allowed: set[int] | None):
        queue: asyncio.Queue = asyncio.Queue(maxsize=64)
        entry = (queue, allowed)
        async with self._lock:
            self._subscribers.append(entry)
        try:
            yield queue
        finally:
            async with self._lock:
                if entry in self._subscribers:
                    self._subscribers.remove(entry)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)


bus = EventBus()


class Scheduler:
    """Owns the periodic refresh and reports its own state for the UI."""

    def __init__(self):
        self.task: asyncio.Task | None = None
        self.running = False
        self.last_run: dict | None = None
        self.last_error: str | None = None
        self.next_run_at: float = 0.0
        self.runs = 0
        self.started_at = time.time()

    def status(self) -> dict:
        return {
            "enabled": self.running,
            "interval_hours": REFRESH_HOURS,
            "next_run_in_seconds": max(0, int(self.next_run_at - time.time()))
            if self.next_run_at else None,
            "next_run_at": datetime.fromtimestamp(
                self.next_run_at, timezone.utc).isoformat(timespec="seconds")
            if self.next_run_at else None,
            "runs_completed": self.runs,
            "last_run": self.last_run,
            "last_error": self.last_error,
            "uptime_seconds": int(time.time() - self.started_at),
            "subscribers": bus.subscriber_count,
        }

    async def _tick(self) -> None:
        """One refresh cycle. Never raises - a failed cycle must not kill the loop."""
        from db import db
        import sync as sync_mod

        await bus.publish("sync_started", {"trigger": "scheduler"})
        started = time.time()
        try:
            # Expired sessions are only ever checked at resolve time, so without
            # this they accumulate in the table forever - one row per sign-in,
            # never reclaimed. The periodic run is the natural place for it.
            from auth import purge_expired_sessions
            purged = await asyncio.to_thread(purge_expired_sessions)
            if purged:
                print(f"  purged {purged} expired session(s)", flush=True)
            # run_sync is blocking (network + sqlite), so it goes to a thread and
            # the event loop keeps serving requests while CDSCO is being read.
            result = await asyncio.to_thread(sync_mod.run_sync, True, True)
            self.runs += 1
            self.last_run = {
                "at": _now_iso(),
                "ok": result.get("ok"),
                "seconds": round(time.time() - started, 1),
                "records": result.get("clean_records"),
                "new_records": result.get("new_records"),
                "alerts_opened": result.get("alerts_opened"),
                "emails_sent": result.get("emails_sent"),
                "months": result.get("coverage", {}).get("months_fetched"),
            }
            self.last_error = None if result.get("ok") else result.get("error")

            await bus.publish("sync_finished", self.last_run)

            # Tell each pharmacy that gained an alert, individually, so a browser
            # only wakes for its own shop.
            if result.get("alerts_opened"):
                for row in db.rows("SELECT id FROM pharmacy"):
                    counts = db.row(
                        """SELECT COUNT(*) AS open,
                                  SUM(CASE WHEN severity='CRITICAL' THEN 1 ELSE 0 END) AS critical
                           FROM alert WHERE pharmacy_id = ? AND status = 'OPEN'""",
                        (row["id"],))
                    await bus.publish("alerts_changed",
                                      {"open": counts["open"] or 0,
                                       "critical": counts["critical"] or 0},
                                      pharmacy_id=row["id"])
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            await bus.publish("sync_failed", {"error": self.last_error})

    async def _loop(self) -> None:
        # A cold database has no feed to match against, so the usual startup
        # delay would leave a first-time user looking at an empty application
        # for half a minute with no explanation. Fetch straight away instead,
        # and only stagger the first run when there is already data to serve.
        from db import db
        cold = db.scalar("SELECT COUNT(*) FROM nsq_batch") == 0
        if cold:
            print("  no CDSCO data yet - fetching now...", flush=True)
        else:
            await asyncio.sleep(STARTUP_DELAY_SECONDS)
        interval = REFRESH_HOURS * 3600
        while self.running:
            self.next_run_at = time.time() + interval
            await self._tick()
            self.next_run_at = time.time() + interval
            try:
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                break

    def start(self) -> None:
        # An offline switch, for tests and for demoing on a machine with no
        # network. Without it every test run pulls the whole CDSCO archive.
        if os.getenv("RECALLREACH_NO_SCHEDULER", "").lower() in ("1", "true"):
            print("  scheduler disabled (RECALLREACH_NO_SCHEDULER)", flush=True)
            return
        if self.task and not self.task.done():
            return
        self.running = True
        self.started_at = time.time()
        self.next_run_at = time.time() + STARTUP_DELAY_SECONDS
        self.task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self.running = False
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):
                pass

    async def trigger_now(self) -> dict:
        """Force a cycle without disturbing the schedule."""
        await self._tick()
        return self.last_run or {}


scheduler = Scheduler()


async def heartbeat(queue: asyncio.Queue):
    """
    SSE stream body. Emits a comment every 20 seconds so that proxies and
    browsers do not treat an idle connection as dead - without it, a quiet
    pharmacy loses its live updates after a minute or two behind nginx.
    """
    yield ": connected\n\n"
    while True:
        try:
            event = await asyncio.wait_for(queue.get(), timeout=20)
            yield event.sse()
        except asyncio.TimeoutError:
            yield f": keepalive {int(time.time())}\n\n"
        except asyncio.CancelledError:
            break
