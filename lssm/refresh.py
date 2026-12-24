"""Service refresh queue shared by the GTK and Qt main windows.

A refresh queries systemd in a worker thread.  Requests made while one is
running are merged and run once it has finished.  All methods must be called
on the GUI thread; ``run_in_thread`` delivers the result back there.
"""

from __future__ import annotations

from typing import Callable

from . import services
from .services import ServiceStore

# run_in_thread(work, done): call work() in a thread, then done(result, error) on the GUI thread.
RunInThread = Callable[[Callable[[], object], Callable[[object, BaseException | None], None]], None]


class ServiceRefresher:
    def __init__(self, store: ServiceStore, run_in_thread: RunInThread, *,
                 on_busy: Callable[[bool], None],
                 on_done: Callable[[BaseException | None], None],
                 is_closed: Callable[[], bool] = lambda: False) -> None:
        """``on_busy(running)`` when a refresh starts or ends; ``on_done(error)``
        after the store was updated (or the query failed).  Once ``is_closed()``
        is true, requests are ignored, results are dropped and no callback is
        called any more.
        """
        self.store = store
        self._run_in_thread = run_in_thread
        self._on_busy = on_busy
        self._on_done = on_done
        self._is_closed = is_closed
        self.running = False
        self.loaded = False  # a refresh has finished at least once
        self._pending_reload = False
        self._pending_thens: list[Callable[[], None]] = []

    def request(self, reload_units: bool = False, then: Callable[[], None] | None = None) -> None:
        """Re-query systemd (the unit list too when ``reload_units``).

        ``then`` is called after a successful refresh that covers this request.
        Does nothing once the window is closed.
        """
        if self._is_closed():
            return
        self._pending_reload = self._pending_reload or reload_units
        if then is not None:
            self._pending_thens.append(then)
        if self.running:
            return
        reload_units, self._pending_reload = self._pending_reload, False
        thens, self._pending_thens = self._pending_thens, []
        self.running = True
        self._on_busy(True)

        # The worker only queries and returns data; the store is changed on the
        # GUI thread in done(), so pin/unpin made meanwhile cannot be overwritten.
        store = self.store
        pinned_snapshot = list(store.pinned)
        system_snapshot = list(store.system)
        previous = store.info  # replaced as a whole in done(), never changed

        def work():
            if reload_units:
                system = services.list_unit_files()
                pinned = store.read_pinned()
            else:
                system, pinned = system_snapshot, pinned_snapshot
            return system, services.query_services(services.merge_names(pinned, system), previous)

        def done(res, error: BaseException | None) -> None:
            self.running = False
            if self._is_closed():
                return
            self._on_busy(False)
            self.loaded = True
            follow_up = False
            if error is None:
                system, info = res
                if reload_units:
                    store.system = system
                    store.load_pinned()  # re-read here: includes pins saved during the query
                # A service pinned during the query may not have been queried yet.
                follow_up = any(n not in info for n in store.all_names())
                store.info = info
            self._on_done(error)
            if error is None:
                for callback in thens:
                    callback()
            if follow_up or self._pending_reload or self._pending_thens:
                self.request()

        self._run_in_thread(work, done)
