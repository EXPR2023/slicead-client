from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QThread

from slicead.app import debug


def _owner_name(owner: object | str | None) -> str:
    if isinstance(owner, str):
        return owner
    if owner is None:
        return "UnknownOwner"
    return owner.__class__.__name__


def thread_identity(thread: QThread | None, name: str = "") -> str:
    if thread is None:
        return f"{name or 'thread'}:none"

    thread_name = ""
    try:
        thread_name = thread.objectName() or ""
    except RuntimeError:
        thread_name = "<deleted>"

    label = name or thread.__class__.__name__
    if thread_name:
        label = f"{label}/{thread_name}"
    return f"{label}@{hex(id(thread))}"


def log_thread_event(
    owner: object | str | None,
    event: str,
    thread: QThread | None,
    *,
    name: str = "",
    extra: str = "",
) -> None:
    ident = thread_identity(thread, name=name)
    suffix = f" | {extra}" if extra else ""
    print(f"[Thread] {debug.timestamp()} {_owner_name(owner)} {event} {ident}{suffix}")


def stop_qthread(
    owner: object | str | None,
    thread: QThread | None,
    *,
    name: str,
    request_stop: Optional[Callable[[], None]] = None,
    wait_ms: int = 3000,
    terminate_wait_ms: int = 1000,
    allow_terminate: bool = False,
) -> bool:
    if thread is None:
        return True

    try:
        running = bool(thread.isRunning())
    except RuntimeError:
        running = False

    log_thread_event(owner, "stop-begin", thread, name=name, extra=f"running={running}")

    if request_stop is not None:
        try:
            request_stop()
            log_thread_event(owner, "stop-requested", thread, name=name)
        except Exception as exc:
            log_thread_event(owner, "stop-request-failed", thread, name=name, extra=str(exc))

    if running:
        try:
            thread.requestInterruption()
        except RuntimeError:
            pass
        except Exception:
            pass

        try:
            thread.quit()
        except RuntimeError:
            pass
        except Exception:
            pass

        try:
            stopped = bool(thread.wait(int(wait_ms)))
        except RuntimeError:
            stopped = True
        except Exception:
            stopped = False
    else:
        stopped = True

    if (not stopped) and allow_terminate:
        log_thread_event(
            owner,
            "stop-timeout-terminate",
            thread,
            name=name,
            extra=f"wait_ms={int(wait_ms)}",
        )
        try:
            thread.terminate()
            try:
                thread.wait(int(terminate_wait_ms))
            except Exception:
                pass
        except RuntimeError:
            pass
        except Exception:
            pass

    try:
        is_running_after = bool(thread.isRunning())
    except RuntimeError:
        is_running_after = False

    log_thread_event(
        owner,
        "stop-end",
        thread,
        name=name,
        extra=f"running={is_running_after}",
    )
    return not is_running_after
