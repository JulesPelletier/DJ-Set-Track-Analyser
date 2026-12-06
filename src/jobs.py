"""
jobs.py - Run a long task in the background and let the page follow it.

The acapella extraction and the set scraping can take hours. They run in a thread; the page asks
for their status every second or so (state, progress, last log lines) and can cancel them.
"""
import threading
import time


class Cancelled(Exception):
    """Raised inside a task to stop it cleanly."""


class Job:
    MAX_LOG = 600

    def __init__(self):
        self.lock = threading.Lock()
        self.cancel_event = threading.Event()
        self.thread = None
        self._reset()

    def _reset(self):
        self.state = "idle"            # idle | running | done | cancelled | error
        self.error = None
        self.done = 0
        self.total = 0
        self.current = ""
        self.lines = []
        self.started = None
        self.finished = None
        self.result = None

    # --- used by the task itself ----------------------------------------------------------
    def log(self, *parts):
        text = " ".join(str(p) for p in parts)
        with self.lock:
            self.lines.extend(text.split("\n"))
            del self.lines[:-self.MAX_LOG]

    def progress(self, done, total, current=""):
        with self.lock:
            self.done, self.total, self.current = done, total, current

    @property
    def cancelled(self):
        return self.cancel_event.is_set()

    def check(self):
        """Call between steps: stops the task if the user pressed Cancel."""
        if self.cancel_event.is_set():
            raise Cancelled()

    # --- used by the server ----------------------------------------------------------------
    @property
    def running(self):
        return self.state == "running"

    def start(self, fn, *args, **kwargs):
        """Run fn(job, *args) in a thread. Returns False if one is already running."""
        with self.lock:
            if self.state == "running":
                return False
            self._reset()
            self.cancel_event.clear()
            self.state = "running"
            self.started = time.time()

        def run():
            try:
                result = fn(self, *args, **kwargs)
                with self.lock:
                    self.result = result
                    self.state = "cancelled" if self.cancel_event.is_set() else "done"
            except Cancelled:
                with self.lock:
                    self.state = "cancelled"
            except SystemExit as exc:            # scripts use sys.exit("message") for readable errors
                with self.lock:
                    self.state, self.error = "error", str(exc.code or "Stopped")
            except Exception as exc:
                with self.lock:
                    self.state, self.error = "error", f"{type(exc).__name__}: {exc}"
            finally:
                with self.lock:
                    self.finished = time.time()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        return True

    def cancel(self):
        self.cancel_event.set()

    def status(self):
        with self.lock:
            return {"state": self.state, "error": self.error, "done": self.done, "total": self.total,
                    "current": self.current, "log": self.lines[-200:], "result": self.result,
                    "seconds": round((self.finished or time.time()) - self.started, 1)
                    if self.started else 0}
