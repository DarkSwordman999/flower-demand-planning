"""Opt-in bounded lifetime for independent forecasting computations."""

from __future__ import annotations

import atexit
import multiprocessing
import threading
from concurrent.futures import ProcessPoolExecutor


class WarmForecastPool:
    """One pool per service process; serialized submissions, bounded idle memory lifetime."""

    def __init__(
        self, executor_factory=ProcessPoolExecutor, timer_factory=threading.Timer
    ):
        self._factory = executor_factory
        self._timer_factory = timer_factory
        self._lock = threading.RLock()
        self._pool = None
        self._workers = 0
        self._timer = None
        self._generation = 0

    def _cancel_timer(self):
        self._generation += 1
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _close_locked(self):
        self._cancel_timer()
        if self._pool is not None:
            pool, self._pool = self._pool, None
            self._workers = 0
            pool.shutdown(wait=True, cancel_futures=True)

    def shutdown(self):
        with self._lock:
            self._close_locked()

    def _on_idle(self, generation):
        with self._lock:
            if generation == self._generation:
                self._close_locked()

    def map(self, fn, jobs, workers, idle_seconds):
        if not 2 <= workers <= 32 or not 1 <= idle_seconds <= 600:
            raise ValueError("invalid warm pool configuration")
        with self._lock:
            self._cancel_timer()
            if self._pool is None or self._workers != workers:
                self._close_locked()
                self._pool = self._factory(
                    max_workers=workers, mp_context=multiprocessing.get_context("spawn")
                )
                self._workers = workers
            try:
                result = list(self._pool.map(fn, jobs))
            except BaseException:
                self._close_locked()
                raise
            generation = self._generation
            timer = self._timer_factory(idle_seconds, self._on_idle, args=(generation,))
            timer.daemon = True
            self._timer = timer
            timer.start()
            return result


pool = WarmForecastPool()
atexit.register(pool.shutdown)
