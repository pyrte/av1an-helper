"""Processes for av1an helper."""
from __future__ import annotations

import os
from pathlib import Path
import queue
import shlex
import signal
import subprocess
import threading
import time
from typing import Any
from .models import EncodeError


def captured(command: list[str], timeout: int = 60) -> str:
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EncodeError(f"Could not run {command[0]}: {exc}") from exc
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-6000:]
        raise EncodeError(f"{Path(command[0]).name} exited with code {result.returncode}:\n{detail}")
    return result.stdout + (result.stderr if not result.stdout else "")


def run_av1an(command: list[str], work: Path) -> None:
    # A separate process group lets Ctrl+C stop av1an AND its encoders on POSIX.
    process = subprocess.Popen(command, cwd=work, stdin=subprocess.DEVNULL,
                               start_new_session=(os.name != "nt"))
    try:
        code = process.wait()
    except KeyboardInterrupt:
        stop_process(process)
        raise
    if code:
        raise EncodeError(f"av1an exited with code {code}; inspect logs in {work}")


def stop_process(process: subprocess.Popen) -> None:
    def stop(force: bool) -> None:
        try:
            if os.name != "nt":
                os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
            elif force:
                process.kill()
            else:
                process.terminate()
        except ProcessLookupError:
            pass
    stop(False)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        stop(True)
        process.wait()


def stream_process(command: list[str], work: Path, log: Path, on_line: Any,
                   timeout: float | None = None, *, cancel_event: threading.Event | None = None) -> float:
    """Drain both pipes, with optional cooperative cancellation from a caller."""
    def check_cancel() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise EncodeError(f"{Path(command[0]).name} cancelled")
    check_cancel()
    started = time.monotonic()
    with log.open("a", encoding="utf-8") as report:
        report.write("Command: " + shlex.join(command) + "\n")
        report.flush()
        process = subprocess.Popen(command, cwd=work, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, errors="replace", bufsize=1,
                                   start_new_session=(os.name != "nt"))
        pending: queue.Queue = queue.Queue(maxsize=256)
        cancelled = threading.Event()
        def enqueue(item: Any) -> None:
            while not cancelled.is_set():
                try:
                    pending.put(item, timeout=0.1)
                    return
                except queue.Full:
                    pass
        def drain(pipe: Any, kind: str) -> None:
            try:
                for line in pipe:
                    enqueue((kind, line))
            finally:
                pipe.close()
                enqueue((kind, None))
        readers = [threading.Thread(target=drain, args=(pipe, kind), daemon=True)
                   for pipe, kind in ((process.stdout, "stdout"), (process.stderr, "stderr"))]
        try:
            for reader in readers:
                reader.start()
            ended = 0
            while ended < 2:
                check_cancel()
                if timeout is not None and time.monotonic() - started > timeout:
                    raise EncodeError(f"{Path(command[0]).name} timed out after {timeout:g}s")
                try:
                    kind, line = pending.get(timeout=0.2)
                except queue.Empty:
                    continue
                if line is None:
                    ended += 1
                elif kind == "stderr":
                    report.write(line)
                    report.flush()
                else:
                    on_line(line.rstrip("\r\n"), report, time.monotonic() - started)
            # A child can close both pipes before exiting. Keep cancellation
            # and timeout observable even during this final wait.
            while True:
                check_cancel()
                if timeout is not None and time.monotonic() - started > timeout:
                    raise EncodeError(f"{Path(command[0]).name} timed out after {timeout:g}s")
                try:
                    code = process.wait(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    pass
            if code:
                raise EncodeError(f"{Path(command[0]).name} exited with code {code}; inspect {log}")
        except BaseException:
            cancelled.set()
            stop_process(process)
            raise
        finally:
            cancelled.set()
            for reader in readers:
                if reader.ident is not None:
                    reader.join(timeout=2)
        return time.monotonic() - started

