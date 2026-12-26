# SPDX-License-Identifier: AGPL-3.0-or-later
"""Store integration for the opt-in background learner.

Configuration is separate from the permissive legacy settings parser: a
malformed learning configuration stops learning rather than enabling defaults.
Only an explicit project/root mapping can receive source batches or files.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from noblivion.learning import LearningLedger, LeaseLost, StepAside
from noblivion.learning_batch import batch_options
from noblivion.learning_night import recent_alert, write_report
from noblivion.learning_probe import LoadProbe, probe_options
from noblivion.learning_schedule import local_now, open_window, schedule_options, window_wait

log = logging.getLogger("noblivion.learning")


class ShareTooSmall(ValueError):
    """``budget.max_busy_share`` allows less than one call an hour (NOBLIVION-260)."""


def load_settings(data_dir: Path) -> dict:
    path = data_dir / "learning.json"
    if not path.exists():
        return {"enabled": False, "scopes": []}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or type(value.get("enabled", False)) is not bool:
        raise ValueError("invalid learning settings")
    scopes = value.get("scopes", [])
    if not isinstance(scopes, list):
        raise ValueError("learning scopes must be a list")
    seen = set()
    for scope in scopes:
        if not isinstance(scope, dict):
            raise ValueError("invalid learning scope")
        project, root = scope.get("project"), scope.get("root")
        if not isinstance(project, str) or not project or not isinstance(root, str) or not root:
            raise ValueError("learning scopes require project and root")
        folder = Path(scope.get("memory_dir", "")).expanduser()
        if not folder.is_absolute() or folder.parent.name != root:
            raise ValueError("learning memory_dir must be absolute and match root")
        if (project, root) in seen:
            raise ValueError("duplicate learning scope")
        seen.add((project, root))
    value["scopes"] = scopes
    prune_options(value)
    value["enabled"] = bool(scopes) and value.get("enabled", True)
    if value["enabled"]:
        try:
            miner_option(value)
            worker_options(value)
            probe_options(value)
            schedule_options(value)
            batch_options(value)
        except ShareTooSmall:
            log.warning(
                "budget.max_busy_share allows less than one call of worker.timeout_seconds "
                "(at least 300 s with the new miner) an hour; learning is off. Raise the "
                "share, lower the timeout or select the old miner"
            )
            value["enabled"] = False
        except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
            log.warning("invalid learning provider or limits; learning is off")
            value["enabled"] = False
    return value


def settings_report(data_dir: Path, now=None) -> dict:
    """The schedule and load probe part of ``noblivion learning status`` (NOBLIVION-266).

    Reads learning.json in ``data_dir``; a bad file or block is reported, not raised.
    """
    from noblivion.learning_schedule import schedule_report

    try:
        settings = load_settings(data_dir)
    except Exception as exc:  # noqa: BLE001 - status reports a bad file
        return {"enabled": False, "error": type(exc).__name__}
    report: dict = {"enabled": settings["enabled"]}
    try:
        report["schedule"] = schedule_report(schedule_options(settings), now or local_now())
    except ValueError:
        report["schedule"] = {"error": "invalid"}
    try:
        probe = probe_options(settings)
    except ValueError:
        report["load_probe"] = {"error": "invalid"}
    else:
        report["load_probe"] = (
            None if probe is None else {"strict": probe["strict"], "gauge": probe["gauge"]}
        )
    try:
        report["batch"] = {"enabled": batch_options(settings)}
    except ValueError:
        report["batch"] = {"error": "invalid"}
    alert = recent_alert(data_dir, now=(now or local_now()).timestamp())
    if alert:
        report["night_alert"] = alert
    return report


def permitted(settings: dict, project: str, root: str) -> bool:
    return settings.get("enabled") is True and any(
        s["project"] == project and s["root"] == root for s in settings["scopes"]
    )


def capture(store, payload: dict) -> dict:
    settings = load_settings(store.data_dir)
    project = payload.get("project", payload.get("namespace", store.namespace))
    root = payload.get("root", "")
    if project != store.namespace or not permitted(settings, project, root):
        raise ValueError("learning is disabled for this scope")
    with store.connection() as conn:
        receipt = LearningLedger(conn).capture_batch(dict(payload, project=project))
    if receipt.get("refused"):
        log.info("learning capture refused %d records", receipt["refused"])
    return receipt


def memory_dirs(data_dir: Path, namespace: str) -> list[Path]:
    try:
        settings = load_settings(data_dir)
    except (ValueError, OSError, TypeError):
        log.error("invalid learning settings; scanning legacy folders only")
        return []
    # Continue indexing accepted notes after contribution is disabled.
    return [
        Path(s["memory_dir"]).expanduser() for s in settings["scopes"] if s["project"] == namespace
    ]


def use_allowed(conn, project: str, root: str, session_id: str = "") -> bool:
    return LearningLedger(conn).read_allowed(project, root, session_id)


def summary(store, project: str, root: str, session_id: str = "") -> dict:
    with store.connection() as conn:
        if not use_allowed(conn, project, root, session_id):
            return {"summary": "", "reason": "memory use disabled"}
        ledger = LearningLedger(conn)
        result = {
            "summary": ledger.summary(project, root, session_id=session_id),
            "reason": None,
            # What a prompt context could draw on. 0 lets the prompt hook skip its call.
            "context_items": ledger.context_items(project, root, session_id),
        }
        alert = recent_alert(store.data_dir)
        if alert:
            result["night_alert"] = alert
        return result


def controls(store, body: dict) -> dict:
    project = body.get("project", store.namespace)
    root, session_id = body.get("root", ""), body.get("session_id", "")
    if not all(isinstance(v, str) and len(v) <= 512 for v in (project, root, session_id)):
        raise ValueError("invalid control scope")
    flags = {k: body[k] for k in ("use", "contribute", "paused") if k in body}
    if not flags or any(type(v) is not bool for v in flags.values()):
        raise ValueError("controls must be booleans")
    with store.connection() as conn:
        ledger = LearningLedger(conn)
        ledger.set_controls(project, root, session_id, **flags)
        return ledger.effective_controls(project, root, session_id)


def project_and_index(store, ledger: LearningLedger, settings: dict) -> None:
    """Replay file effects before indexing, then acknowledge verified hashes."""
    for scope in settings["scopes"]:
        ledger.project_pending(
            scope["project"], scope["root"], Path(scope["memory_dir"]).expanduser()
        )
    # Index under the store's existing lock; an outage leaves the outbox
    # written, not acknowledged, so a later pass can complete it.
    with store.connection() as conn:
        result = store.scan_once(conn)
    if result is not None:
        for scope in settings["scopes"]:
            ledger.acknowledge_index(scope["project"], scope["root"])


PRUNE_INTERVAL = 3600.0


def prune_options(settings: dict) -> dict | None:
    """The ``prune`` block of learning.json, or None when automatic pruning is off.

    Pruning deletes data, so it is opt in: ``"prune": {"enabled": true}``, with optional
    ``pending_days`` and ``retention_days`` (14 each). ``noblivion learning prune`` runs it by hand.
    """
    block = settings.get("prune")
    if block is None:
        return None
    if (
        not isinstance(block, dict)
        or set(block) - {"enabled", "pending_days", "retention_days"}
        or type(block.get("enabled", False)) is not bool
    ):
        raise ValueError("invalid learning prune settings")
    if block.get("enabled", False) is not True:
        return None
    return {key: value for key, value in block.items() if key != "enabled"}


PASS_INTERVAL = 5.0
# A hard bound on worker threads, whatever budget.max_concurrency says.
MAX_WORKERS = 16
# How often a worker that waits for a call slot renews its job lease.
SLOT_WAIT_SECONDS = 5.0
# At a store stop, how long the supervisor waits for the worker loops before it
# gives back the jobs that they still lease. A model call in flight is not
# waited for: its job goes back to pending (NOBLIVION-248).
STOP_JOIN_SECONDS = 5.0


def worker_count(settings: dict | None) -> int:
    """The number of worker loops: budget.max_concurrency, 0 when learning is off."""
    if not settings or settings.get("enabled") is not True:
        return 0
    _, _, budget = worker_options(settings)
    return max(0, min(MAX_WORKERS, math.ceil(budget.max_concurrency)))


class CallSlots:
    """The model calls that may run at once in this store, resizable at run time.

    The ledger counts reservations across processes (``reserve`` refuses at
    ``max_concurrency``). These slots make the workers of one store wait for
    each other in turn, so a scale-down or a scale-up never turns a busy slot
    into a ``BudgetExceeded`` deferral of a started job.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._limit = 0
        self._used = 0

    @property
    def limit(self) -> int:
        with self._cond:
            return self._limit

    @property
    def used(self) -> int:
        with self._cond:
            return self._used

    def set_limit(self, limit: int) -> None:
        with self._cond:
            self._limit = limit
            self._cond.notify_all()

    def acquire(self, stop: threading.Event, renew: Callable[[], None]) -> bool:
        """Take a slot. False when the store stops or the limit falls to 0.

        ``renew`` runs between waits, outside the lock, to keep the job lease.
        """
        while True:
            with self._cond:
                # Check the stop first: a free slot must not start a call
                # while the store shuts down.
                if stop.is_set() or self._limit <= 0:
                    return False
                if self._used < self._limit:
                    self._used += 1
                    return True
                self._cond.wait(SLOT_WAIT_SECONDS)
                if stop.is_set() or self._limit <= 0:
                    return False
                if self._used < self._limit:
                    self._used += 1
                    return True
            renew()

    def release(self) -> None:
        with self._cond:
            self._used = max(0, self._used - 1)
            self._cond.notify_all()


class PooledLedger(LearningLedger):
    """A worker's ledger: each model call holds one call slot from reserve to settle."""

    def __init__(self, conn, pool: LearningPool):
        super().__init__(conn)
        self._pool = pool
        self._held = False
        # True from the reservation until settle: the call is sent, or about to be.
        self._sent = False

    def claim(self, worker_id: str, lease_seconds: float = 120, max_attempts: int = 4, **kwargs):
        # A stopping store takes no new job: its leases are given back at the stop.
        if self._pool.stop.is_set():
            return None
        # NOBLIVION-266: outside the night window no job is claimed. A batch item
        # (NOBLIVION-267) is planned inside the claim, so also only in the window.
        start, quota = self._pool.merge_window()
        if self._pool.schedule is not None and start is None:
            return None
        # NOBLIVION-269: a folder merged in this window waits for the next one.
        if start is not None:
            kwargs["window_start"] = start
            kwargs["merge_quota"] = quota
            if quota > 0:
                kwargs["scopes"] = self._pool.scopes()
        return super().claim(
            worker_id, lease_seconds=lease_seconds, max_attempts=max_attempts, **kwargs
        )

    def reserve(self, job_id: str, lease_token: str, *, limits, **estimates):
        if not self._held:
            lease_seconds = self._pool.lease_seconds

            def renew() -> None:
                self.renew_lease(job_id, lease_token, lease_seconds)

            if not self._pool.slots.acquire(self._pool.stop, renew):
                # A stop or a scale-down to 0 while this job waits: give the job
                # back at once, keep its attempt, and write nothing more.
                self.defer(job_id, lease_token, retry_delay=0, error="LearningWorkerStopped")
                raise LeaseLost("learning worker stopped")
            self._held = True
        # The current budget, not the one read when the job started: a limit
        # that changed while the job ran applies to its next call.
        current = self._pool.budget or limits
        try:
            # NOBLIVION-266: outside the night window the job goes back with its
            # attempt and checkpoint, and looks again at the window start.
            wait = self._pool.window_wait()
            if wait > 0:
                raise StepAside("window", wait)
            # NOBLIVION-260: another client queues at the shared model server.
            # Checked after the slot wait, before the reservation row, so the job
            # goes back at once and holds no lease while it waits. Only the calls
            # learning has sent count as its own: a slot that waits for its check
            # is not a call the server runs. One loop at a time checks and
            # reserves, so two loops never pass on the same reading.
            with self._pool.send_lock:
                start, quota = self._pool.merge_window()
                if quota > 0 and self.merge_should_yield(
                    job_id,
                    lease_token,
                    start,
                    quota,
                    self._pool.max_attempts,
                    batch_options(self._pool.settings or {}),
                    self._pool.scopes(),
                ):
                    raise StepAside("merge quota", 0)
                wait = self._pool.probe_hold(own_running=self._pool.in_flight)
                if wait > 0:
                    raise StepAside("queue", wait)
                reservation = super().reserve(job_id, lease_token, limits=current, **estimates)
                self._pool.call_sent()
                self._sent = True
            return reservation
        except BaseException:
            self.release()
            raise

    def settle(self, reservation_id: str, **actuals) -> None:
        try:
            super().settle(reservation_id, **actuals)
        finally:
            self.release()

    def release(self) -> None:
        """Free the call slot. Safe to call when no slot is held."""
        if self._sent:
            self._sent = False
            self._pool.call_ended()
        if self._held:
            self._held = False
            self._pool.slots.release()


class LearningPool:
    """Up to ``budget.max_concurrency`` worker loops for one store (NOBLIVION-242).

    One supervisor reads learning.json, prunes, projects and indexes. Each
    worker loop claims jobs through the ledger lease with its own database
    connection and the latest settings the supervisor published.
    """

    def __init__(self, store):
        self.store = store
        self.stop: threading.Event = store._jobs_stop
        self.slots = CallSlots()
        # NOBLIVION-266: learning's calls the model server can see, from the
        # reservation to settle. The strict probe counts only these as its own.
        self.send_lock = threading.Lock()
        self._in_flight = 0
        self._in_flight_lock = threading.Lock()
        self.settings: dict | None = None
        self.budget = None
        self.probe: LoadProbe | None = None
        # NOBLIVION-266: the night window, and the clock it is read by.
        self.schedule: dict | None = None
        self.clock = local_now
        self.lease_seconds: float = 120.0
        self.poll_seconds: float = PASS_INTERVAL
        self.max_attempts = 4
        self.call_seconds = 60.0
        self.retry_delay = 30.0
        self.desired = 0
        # NOBLIVION-253: one hold for all worker loops while the provider is down.
        self._provider_lock = threading.Lock()
        self._provider_backoff = 0.0
        self._provider_hold_until = 0.0
        self.provider_unreachable_since: float | None = None
        # The lease owner of each worker loop this pool started (NOBLIVION-248).
        self.worker_ids: set[str] = set()
        # NOBLIVION-296: the MinerMemory of all loops, from the first loop on.
        self.memory = None
        self._threads: dict[int, threading.Thread] = {}
        self._last_prune = float("-inf")

    def update(self, settings: dict | None) -> None:
        """Publish one settings snapshot and start or retire worker loops."""
        desired = 0
        try:
            desired = worker_count(settings)
            if desired:
                _, worker, budget = worker_options(settings)
                self.budget, self.lease_seconds = budget, worker.lease_seconds
                self.poll_seconds = worker.poll_seconds
                self.max_attempts = worker.max_attempts
                self.call_seconds = call_seconds(settings, worker)
                self.retry_delay = worker.retry_delay
                self._set_probe(probe_options(settings))
                self.schedule = schedule_options(settings)
        except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
            desired = 0
        self.settings = settings if desired else None
        if not desired:
            self.probe = None
            self.schedule = None
        self.desired = desired
        self.slots.set_limit(desired)
        for index in range(desired):
            thread = self._threads.get(index)
            if thread is None or not thread.is_alive():
                thread = threading.Thread(
                    target=self._work,
                    args=(index,),
                    name=f"noblivion-learning-{index}",
                    daemon=True,
                )
                self._threads[index] = thread
                thread.start()

    def _set_probe(self, options: dict | None) -> None:
        """Follow ``load_probe`` live: a new block replaces the probe, none removes it."""
        if options is None:
            self.probe = None
        elif self.probe is None or not self.probe.same(options):
            self.probe = LoadProbe(options)

    def probe_hold(self, own_running: int = 0) -> float:
        """The probe's hold; ``own_running`` is learning's own calls in flight."""
        probe = self.probe
        return probe.hold(own_running) if probe is not None else 0.0

    @property
    def in_flight(self) -> int:
        with self._in_flight_lock:
            return self._in_flight

    def call_sent(self) -> None:
        with self._in_flight_lock:
            self._in_flight += 1

    def call_ended(self) -> None:
        with self._in_flight_lock:
            self._in_flight = max(0, self._in_flight - 1)

    def window_wait(self) -> float:
        """Seconds until the night window opens; 0 inside it or with no window."""
        return window_wait(self.schedule, self.clock())

    def scopes(self):
        return (
            {(s["project"], s["root"]) for s in self.settings["scopes"]}
            if self.settings is not None
            else None
        )

    def merge_window(self):
        """Window start and reserved model seconds (NOBLIVION-294)."""
        schedule, now = self.schedule, self.clock()
        bounds = open_window(schedule, now)
        if bounds is None:
            return None, 0
        start, end = bounds
        return start, schedule["merge_share"] * (end - start) * self.slots.limit

    def step_aside(self) -> float:
        """Seconds a worker loop waits before it claims a job; 0 when it may go on.

        NOBLIVION-266: outside the night window nothing is claimed. NOBLIVION-260:
        other clients at the model server come next, then the rolling-hour share
        cap. A failed look never blocks learning, unless the probe is strict
        (then it waits one pass): the reservation checks the share again,
        inside its transaction.
        """
        wait = self.window_wait()
        if wait > 0:
            return wait
        try:
            # Only the calls this store has sent are learning's own.
            wait = self.probe_hold(own_running=self.in_flight)
            budget = self.budget
            if wait <= 0 and budget is not None and budget.max_busy_share < 1:
                with self.store.connection() as conn:
                    wait = LearningLedger(conn).share_wait(budget, self.call_seconds)
            return wait
        except Exception as exc:  # noqa: BLE001 - never stop a worker loop here
            log.error("learning step-aside check failed: %s", type(exc).__name__)
            probe = self.probe
            # NOBLIVION-266: a strict probe waits when it cannot tell.
            return PASS_INTERVAL if probe is not None and probe.strict else 0.0

    def alive(self) -> int:
        return sum(thread.is_alive() for thread in self._threads.values())

    def _work(self, index: int) -> None:
        """One worker loop. A loop above the current count ends after its job."""
        from noblivion.learning_miner_worker import MinerMemory
        from noblivion.learning_worker import provider_answered

        with self._in_flight_lock:
            self.memory = self.memory or MinerMemory()
        worker_id = f"learning-{uuid.uuid4().hex}-{index}"
        self.worker_ids.add(worker_id)
        while not self.stop.is_set():
            settings = self.settings
            if settings is None or index >= self.desired:
                return
            hold = self._provider_hold_until - time.monotonic()
            if hold > 0:
                self.stop.wait(hold)
                continue
            wait = self.step_aside()
            if wait > 0:
                # Look again within one pass interval: a cleared queue, a raised
                # cap or a changed learning.json takes effect within 5 seconds.
                self.stop.wait(min(wait, PASS_INTERVAL))
                continue
            result: dict = {"status": "failed"}
            ledger = None
            try:
                with self.store.connection() as conn:
                    ledger = PooledLedger(conn, self)
                    result = run_once(
                        ledger,
                        settings,
                        worker_id=worker_id,
                        embedding=getattr(self.store, "embedding", None),
                        memory=self.memory,
                    )
            except Exception as exc:  # noqa: BLE001 - pending work survives this pass
                log.error("learning pass failed: %s", type(exc).__name__)
            finally:
                if ledger is not None:
                    ledger.release()
            if result.get("error") == "Provider:unavailable":
                self._provider_down()
                continue
            if provider_answered(result):
                # Only a real answer ends the hold. A timeout, a transport error
                # or a job that made no call leaves the delay as it is.
                self._provider_up()
            if result.get("status") != "done":
                self.stop.wait(self.poll_seconds)

    def _provider_down(self) -> None:
        """Hold every worker loop; the hold doubles each time a new probe fails.

        A loop that failed during a hold another loop set does not double it, so
        three loops that fail together wait retry_delay, not four times it.
        """
        from noblivion.learning_worker import UNAVAILABLE_MAX_DELAY

        now = time.monotonic()
        with self._provider_lock:
            if now >= self._provider_hold_until:
                self._provider_backoff = min(
                    max(self.retry_delay, self._provider_backoff * 2), UNAVAILABLE_MAX_DELAY
                )
                self._provider_hold_until = now + self._provider_backoff
            if self.provider_unreachable_since is None:
                self.provider_unreachable_since = time.time()
                log.warning("learning provider unreachable; workers wait and keep attempts")

    def _provider_up(self) -> None:
        with self._provider_lock:
            if self.provider_unreachable_since is not None:
                log.info("learning provider reachable again")
            self._provider_backoff = 0.0
            self._provider_hold_until = 0.0
            self.provider_unreachable_since = None

    def pass_once(self) -> None:
        """Read the settings, prune, publish them to the workers, project and index."""
        try:
            settings = load_settings(self.store.data_dir)
        except Exception as exc:  # noqa: BLE001 - an invalid file stops the workers
            self.update(None)
            log.error("learning pass failed: %s", type(exc).__name__)
            return
        if not settings["scopes"]:
            self.update(None)
            return
        try:
            with self.store.connection() as conn:
                ledger = LearningLedger(conn)
                try:
                    write_report(conn, self.store.data_dir, settings, self.clock())
                except Exception as exc:  # noqa: BLE001 - a report must never stop learning
                    log.warning("learning night report failed: %s", type(exc).__name__)
                options = prune_options(settings)
                if options is not None and time.monotonic() - self._last_prune >= PRUNE_INTERVAL:
                    self._last_prune = time.monotonic()
                    counts = ledger.prune(**options)
                    if any(counts.values()):
                        log.info("learning prune: %s", json.dumps(counts, sort_keys=True))
                self.update(settings)
                project_and_index(self.store, ledger, settings)
        except Exception as exc:  # noqa: BLE001 - pending work survives this pass
            log.error("learning pass failed: %s", type(exc).__name__)

    def busy(self) -> bool:
        """True while a worker of this pool holds a job, or a job can run now.

        The store does not stop for idle while this is true (NOBLIVION-248).
        """
        settings = self.settings
        scopes = {(s["project"], s["root"]) for s in settings["scopes"]} if settings else set()
        extra = {}
        if settings and batch_options(settings):
            extra["batch"] = True  # NOBLIVION-267; off, the call is as before
        with self.store.connection() as conn:
            return LearningLedger(conn).work_open(
                set(self.worker_ids),
                scopes,
                max_attempts=self.max_attempts,
                limits=self.budget if settings else None,
                call_seconds=self.call_seconds,
                window_start=self.merge_window()[0],
                **extra,
            )

    def shutdown(self, timeout: float = 0.0) -> None:
        """Stop starting calls; join the loops when a timeout is given.

        At a store stop, the jobs that this pool's workers still lease go back
        to pending with no attempt charged (NOBLIVION-248). Before, each stop
        cost each leased job one attempt through "lease expired".
        """
        self.desired = 0
        self.slots.set_limit(0)
        deadline = time.monotonic() + timeout
        for thread in self._threads.values():
            thread.join(max(0.0, deadline - time.monotonic()))
        if not self.stop.is_set() or not self.worker_ids:
            return
        try:
            with self.store.connection() as conn:
                count = LearningLedger(conn).release_leases(set(self.worker_ids))
            if count:
                log.info("learning stop: %d leased job(s) given back", count)
        except Exception as exc:  # noqa: BLE001 - the lease then expires as before
            log.error("learning stop: lease release failed: %s", type(exc).__name__)


def run(store) -> None:
    """The supervisor: one pass every 5 s. A bad pass never kills the loop."""
    pool = LearningPool(store)
    store._learning_pool = pool
    try:
        while not store._jobs_stop.is_set():
            pool.pass_once()
            store._jobs_stop.wait(PASS_INTERVAL)
    finally:
        pool.shutdown(timeout=STOP_JOIN_SECONDS)


def miner_option(settings: dict) -> str:
    """The miner of the extract jobs: "new" (default) or "old" (NOBLIVION-296)."""
    miner = settings.get("miner", "new")
    if miner not in ("new", "old"):
        raise ValueError("learning miner must be new or old")
    return miner


def call_seconds(settings: dict, worker) -> float:
    """The longest time that one call reserves. The new miner sets its own timeout."""
    if miner_option(settings) == "new":
        from noblivion.learning_miner_worker import CALL_SECONDS

        return max(worker.timeout_seconds, CALL_SECONDS)
    return worker.timeout_seconds


def worker_options(settings: dict):
    """Validate the local provider and finite limits without contacting a model."""
    from noblivion.learning import BudgetLimits
    from noblivion.learning_worker import OpenAICompatibleProvider, WorkerSettings

    provider = OpenAICompatibleProvider(**settings["provider"])
    worker = WorkerSettings(**settings.get("worker", {}))
    budget = BudgetLimits(**settings.get("budget", {}))
    if (
        budget.window_seconds <= 0
        or any(
            type(value) not in (int, float) or not math.isfinite(value) or value < 0
            for value in vars(budget).values()
        )
        or budget.max_busy_share > 1
    ):
        raise ValueError("invalid learning budget")
    # A call reserves call_seconds. A cap that allows less than that in
    # an hour (0 included) would refuse every call and say nothing.
    if budget.max_busy_share < 1 and budget.max_busy_share * 3600 * max(
        1, budget.max_concurrency
    ) < call_seconds(settings, worker):
        raise ShareTooSmall("budget.max_busy_share allows no call")
    return provider, worker, budget


def run_once(
    ledger: LearningLedger,
    settings: dict,
    *,
    worker_id: str | None = None,
    embedding=None,
    memory=None,
):
    """Construct an explicitly configured local worker; no provider fallback.

    ``embedding`` is the store's EmbeddingService for the semantic selection
    of extraction contract 3 (NOBLIVION-243), or None for keyword order.
    ``memory`` is the MinerMemory that the worker loops share (NOBLIVION-296).
    """
    from noblivion.learning_worker import LearningWorker

    worker = LearningWorker(
        ledger,
        *worker_options(settings),
        worker_id=worker_id,
        allowed_scopes={(s["project"], s["root"]) for s in settings["scopes"]},
        embedding=embedding,
        batch=batch_options(settings),
        miner=miner_option(settings),
        memory=memory,
    )
    return worker.run_once()


def context(store, body: dict) -> dict:
    """Current, bounded source-labelled context for one caller and project root."""
    from noblivion.learning_consolidation import ConsolidationLedger

    project = body.get("project", body.get("namespace", store.namespace))
    root = body.get("root", "")
    query = body.get("query", body.get("q", ""))
    session = body.get("session_id", "")
    if project != store.namespace:
        raise ValueError("invalid context namespace")
    with store.connection() as conn:
        return ConsolidationLedger(LearningLedger(conn)).context(
            project,
            root,
            query,
            session_id=session,
            limit_chars=body.get("limit_chars", 6000),
            include_conflicts=body.get("include_conflicts") is True,
        )
