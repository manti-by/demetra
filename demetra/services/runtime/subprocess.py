import asyncio
import ctypes
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from demetra.library.constants import OS_ENV_ALLOWLIST
from demetra.library.exceptions import StreamLineLimitError
from demetra.library.models import SessionEnvironment
from demetra.services.runtime.utils import live_stream
from demetra.settings import OS_ENV_PROJECT_OPTINS, SUBPROCESS_READ_LIMIT, SUBPROCESS_TIMEOUT


TERMINATION_GRACE_PERIOD = 5.0
TERMINATION_CONFIRM_TIMEOUT = 5.0
TERMINATION_POLL_INTERVAL = 0.05
TERMINATION_QUIESCE_ROUNDS = 3
TERMINATION_REAP_TIMEOUT = 1.0
DESCENDANT_DISCOVERY_INITIAL_INTERVAL = 0.01
DESCENDANT_SNAPSHOT_INTERVAL = 1.0
DESCENDANT_REAP_MAX_INTERVAL = 1.0
PR_SET_CHILD_SUBREAPER = 36

_SUBREAPER_PID: int | None = None
_TRACKED_OWNER_PID: int | None = None
_TRACKED_DESCENDANTS: dict[int, str] = {}
_TRACKED_PGIDS: set[int] = set()
_ACTIVE_ROOT_PIDS: set[int] = set()
_REAPER_TASK: asyncio.Task[None] | None = None
_REAPER_LOOP: asyncio.AbstractEventLoop | None = None
_REAPER_WAKE_EVENT: asyncio.Event | None = None


def filter_os_env(project_id: str | None = None) -> dict[str, str]:
    """Return the host OS environment restricted to the allowlist.

    Only keys in ``OS_ENV_ALLOWLIST`` plus any per-project opt-in keys
    (``OS_ENV_PROJECT_OPTINS``) are forwarded; everything else from the host
    OS is dropped.

    Args:
        project_id: Optional project id whose opt-in tokens are forwarded.

    Returns:
        dict[str, str]: The filtered OS environment.
    """
    allowed_keys = set(OS_ENV_ALLOWLIST)
    if project_id is not None:
        allowed_keys.update(OS_ENV_PROJECT_OPTINS.get(project_id, []))
    return {key: value for key, value in os.environ.items() if key in allowed_keys}


def build_subprocess_env(
    environment: SessionEnvironment | None = None,
    *,
    project_id: str | None = None,
    target_path: Path | None = None,
    forward_tracing: bool = False,
) -> dict[str, str]:
    """Build the environment for a subprocess from the env layers.

    The layers are merged in order OS (allowlisted) → the session environment
    (:attr:`SessionEnvironment.subprocess_env`, itself user-shared → project →
    derived tracing vars), so project overrides user-shared on key conflict.
    This is the single place where the subprocess environment is assembled.

    The derived tracing vars are always present in
    :attr:`SessionEnvironment.subprocess_env` and therefore win over the OS
    layer: ``LANGSMITH_TRACING``, ``LANGSMITH_ENDPOINT``, ``LANGSMITH_PROJECT``
    and ``TRACE_TO_LANGSMITH``. They are platform-wide, sourced only from
    ``settings.py`` — a project that opted one of those keys in via
    ``OS_ENV_PROJECT_OPTINS`` has it overridden here. Other ``LANGSMITH_*`` keys
    from the project, user or OS layers (e.g. ``LANGSMITH_WORKSPACE_ID``) are
    not filtered and reach the child unchanged.

    ``LANGSMITH_API_KEY`` is the exception: it is the shared platform
    credential, so it is added only when ``forward_tracing`` is set. That keeps
    it out of subprocesses running project code (git, lint, tests) and limits it
    to the agent run that emits the traces.

    Args:
        environment: The resolved session environment. When omitted only the OS
            allowlist layer is used.
        project_id: Optional project id used for OS env opt-in tokens.
        target_path: The working directory; sets ``PWD`` when given.
        forward_tracing: Whether to add the platform ``LANGSMITH_API_KEY`` for a
            subprocess that emits traces.

    Returns:
        dict[str, str]: The merged environment.
    """
    merged_env = filter_os_env(project_id=project_id)

    if environment is not None:
        merged_env.update(environment.subprocess_env)
        if forward_tracing:
            merged_env.update(environment.tracing_env)

    if target_path is not None:
        merged_env["PWD"] = str(target_path)

    return merged_env


async def pipe_stdin_input(stdin: asyncio.StreamWriter, text: str) -> None:
    """Write text to a subprocess stdin stream and close it.

    The child may exit before reading stdin, raising BrokenPipeError or
    ConnectionResetError; those are expected and ignored so run_command's
    gather flow still reaches process.wait. The writer is always closed.

    Args:
        stdin: The process stdin stream writer.
        text: The text to pipe to the process.
    """
    try:
        stdin.write(data=text.encode())
        await stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        stdin.close()
    await stdin.wait_closed()


def _parse_proc_stat(pid: int, stat: str) -> tuple[int, int, int] | None:
    """Return ``(pid, ppid, pgid)`` parsed from a ``/proc/<pid>/stat`` payload.

    Args:
        pid: The process id the payload belongs to.
        stat: The raw ``stat`` contents.

    Returns:
        tuple[int, int, int] | None: The record, or None when the payload cannot
            be parsed.
    """
    fields = stat[stat.rfind(")") + 1 :].split()
    try:
        return pid, int(fields[1]), int(fields[2])
    except (IndexError, ValueError):
        return None


def _parse_proc_stat_identity(stat: str) -> str | None:
    """Return the immutable ``starttime`` field from a ``/proc/<pid>/stat`` payload."""
    fields = stat[stat.rfind(")") + 1 :].split()
    try:
        return str(int(fields[19]))
    except (IndexError, ValueError):
        return None


def _read_proc_process_table(proc_root: Path, identities: dict[int, str] | None = None) -> list[tuple[int, int, int]]:
    """Return ``(pid, ppid, pgid)`` for every process exposed under ``/proc``.

    Entries are read newest pid first: freshly started children hold higher
    pids than their parents, so reading in descending order records a child's
    parent link before that parent can exit and reparent it. A scan of a busy
    host takes long enough that the ascending order lost descendants spawned
    near the end of the scan.

    When ``identities`` is given, each record's start-time identity is written
    into it from the same ``stat`` payload that produced the record, so a
    descendant's identity is bound to the snapshot that discovered it rather
    than to a later re-read.

    Args:
        proc_root: The proc filesystem root to read.
        identities: Optional mapping filled with ``{pid: starttime}``.

    Returns:
        list[tuple[int, int, int]]: One ``(pid, ppid, pgid)`` record per process.
    """
    records: list[tuple[int, int, int]] = []
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return records
    pids = sorted((int(entry.name) for entry in entries if entry.name.isdigit()), reverse=True)
    for pid in pids:
        try:
            stat = (proc_root / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        record = _parse_proc_stat(pid=pid, stat=stat)
        if record is not None:
            records.append(record)
            if identities is not None:
                identity = _parse_proc_stat_identity(stat=stat)
                if identity is not None:
                    identities[record[0]] = identity
    return records


def _read_ps_process_table(identities: dict[int, str] | None = None) -> list[tuple[int, int, int]]:
    """Return ``(pid, ppid, pgid)`` for every process reported by ``ps``."""
    executable = shutil.which("ps")
    if executable is None:
        return []
    columns = "pid=,ppid=,pgid=" if identities is None else "pid=,ppid=,pgid=,lstart="
    try:
        completed = subprocess.run(
            [executable, "-A", "-o", columns],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return []
    records: list[tuple[int, int, int]] = []
    for line in completed.stdout.splitlines():
        if identities is None:
            fields = line.split()
            if len(fields) != 3:
                continue
        else:
            fields = line.split(None, 3)
            if len(fields) < 3:
                continue
        try:
            pid = int(fields[0])
            record = (pid, int(fields[1]), int(fields[2]))
        except ValueError:
            continue
        records.append(record)
        if identities is not None and len(fields) == 4:
            identity = fields[3].strip()
            if identity:
                identities[pid] = identity
    return records


def read_process_table(identities: dict[int, str] | None = None) -> list[tuple[int, int, int]]:
    """Return ``(pid, ppid, pgid)`` for every process this user can see.

    ``/proc`` is read when it exists and ``ps`` is used otherwise, so the same
    cleanup runs inside a Linux container and on macOS.

    Args:
        identities: Optional mapping filled with ``{pid: starttime}`` from the
            same snapshot, on platforms that expose it.

    Returns:
        list[tuple[int, int, int]]: One record per visible process.
    """
    proc_root = Path("/proc")
    if proc_root.is_dir():
        return _read_proc_process_table(proc_root=proc_root, identities=identities)
    return _read_ps_process_table(identities=identities)


def collect_descendant_processes(root_pid: int, identities: dict[int, str] | None = None) -> tuple[set[int], set[int]]:
    """Return the pids and process-group ids of every descendant of ``root_pid``.

    The walk has to run before ``root_pid`` is signalled: a killed parent
    reparents its children, and the ancestry that identifies their process
    groups is lost from that moment on.

    Args:
        root_pid: The process whose descendants are collected.
        identities: Optional mapping filled with each descendant's start-time
            identity as read from the discovery snapshot.

    Returns:
        tuple[set[int], set[int]]: The descendant pids and their group ids.
    """
    if not isinstance(root_pid, int) or root_pid <= 0:
        return set(), set()
    snapshot_identities: dict[int, str] | None = {} if identities is not None else None
    children: dict[int, list[int]] = {}
    groups: dict[int, int] = {}
    for pid, ppid, pgid in read_process_table(identities=snapshot_identities):
        children.setdefault(ppid, []).append(pid)
        groups[pid] = pgid
    pids: set[int] = set()
    pending = list(children.get(root_pid, []))
    while pending:
        pid = pending.pop()
        if pid in pids:
            continue
        pids.add(pid)
        pending.extend(children.get(pid, []))
    if identities is not None and snapshot_identities is not None:
        for pid in pids:
            identity = snapshot_identities.get(pid)
            if identity is not None:
                identities[pid] = identity
    return pids, {groups[pid] for pid in pids if pid in groups}


def _signal_process_group(pgid: int, sig: int) -> None:
    """Send ``sig`` to a process group, ignoring a group that is already gone."""
    if not hasattr(os, "killpg"):
        return
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        return


def _pid_is_alive(pid: int) -> bool:
    """Return whether a process id is currently held by a process."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _process_group_exists(pgid: int) -> bool:
    """Return whether a process group still holds a member."""
    if not hasattr(os, "killpg"):
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _root_process_group(process: asyncio.subprocess.Process) -> int | None:
    """Return the process group the root process leads.

    The root is started in its own session, so its group id is its pid. The
    kernel is asked directly: a full process-table scan here delayed the
    first descendant snapshot long enough to lose short-lived descendants.

    Args:
        process: The subprocess to look up.

    Returns:
        int | None: The group id, or None when the root has no usable pid.
    """
    pid = process.pid
    if not isinstance(pid, int) or pid <= 0:
        return None
    if hasattr(os, "getpgid"):
        try:
            return os.getpgid(pid)
        except OSError:
            return pid
    return pid


def _root_group_is_signalable(process: asyncio.subprocess.Process, root_pgid: int | None) -> bool:
    """Return whether the root's process group can still be signalled.

    The group outlives the root: a child that keeps the pipes open holds it
    after the root exited. The group id is the root's pid, so the group is
    only ours while the pid was not recycled by another process.

    Args:
        process: The root subprocess.
        root_pgid: The group the root led.

    Returns:
        bool: True when the group can be signalled without hitting an
            unrelated one.
    """
    if root_pgid is None:
        return False
    if process.returncode is None:
        return True
    if root_pgid != process.pid:
        return False
    return not _pid_is_alive(pid=process.pid)


def live_process_groups(pids: set[int], pgids: set[int]) -> set[int]:
    """Return the captured groups that still hold one of the captured pids.

    Args:
        pids: The pids captured for a process tree.
        pgids: The group ids captured for the same tree.

    Returns:
        set[int]: The captured group ids that are still populated.
    """
    if not pids or not pgids:
        return set()
    return {pgid for pid, _ppid, pgid in read_process_table() if pid in pids} & pgids


def signal_process_groups(pids: set[int], pgids: set[int], sig: int) -> None:
    """Send ``sig`` to every captured group that still holds a captured pid.

    The table is read again so a group id recycled by an unrelated process
    after the capture is never signalled: a group is only touched while one of
    the pids captured for it is still alive.

    Args:
        pids: The pids captured for a process tree.
        pgids: The group ids captured for the same tree.
        sig: The signal to deliver.
    """
    for pgid in live_process_groups(pids=pids, pgids=pgids):
        _signal_process_group(pgid=pgid, sig=sig)


def _signal_root_process(process: asyncio.subprocess.Process, sig: int, root_pgid: int | None) -> None:
    """Signal the direct subprocess and the process group it leads.

    The group outlives the root: a child that keeps the pipes open holds it
    after the root exited, so the group is signalled even then. Only the
    direct ``terminate`` and ``kill`` calls depend on the root still running.

    Args:
        process: The root subprocess.
        sig: The signal to deliver.
        root_pgid: The group the root led.
    """
    if root_pgid is not None and _root_group_is_signalable(process=process, root_pgid=root_pgid):
        _signal_process_group(pgid=root_pgid, sig=sig)
    if process.returncode is not None:
        return
    try:
        if sig == signal.SIGKILL:
            process.kill()
        else:
            process.terminate()
    except ProcessLookupError:
        return


def _stop_root_process(process: asyncio.subprocess.Process) -> None:
    """Stop the root process so it cannot start further children.

    A root that ignored SIGTERM keeps running for the whole grace period and
    can start a child in that time. A stopped process cannot fork, so the
    snapshot taken after the stop still sees every child it started.
    """
    try:
        process.send_signal(signal.SIGSTOP)
    except (ProcessLookupError, OSError):
        return


@dataclass
class _ProcessHandle:
    """Stable reference to a captured process across PID reuse."""

    pid: int
    identity: str | None = None
    pidfd: int | None = None


def _read_proc_stat_identity(proc_root: Path, pid: int) -> str | None:
    """Return the immutable ``starttime`` field from ``/proc/<pid>/stat``."""
    try:
        stat = (proc_root / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return _parse_proc_stat_identity(stat=stat)


def _read_process_identity(pid: int) -> str | None:
    """Return a start-time token that distinguishes ``pid`` from a later reuse."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    proc_root = Path("/proc")
    if proc_root.is_dir():
        return _read_proc_stat_identity(proc_root=proc_root, pid=pid)
    executable = shutil.which("ps")
    if executable is None:
        return None
    try:
        completed = subprocess.run(
            [executable, "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    identity = completed.stdout.strip()
    return identity or None


def _capture_process_handle(pid: int, expected_identity: str | None = None) -> _ProcessHandle | None:
    """Capture a stable reference to ``pid``, pinning a Linux ``pidfd`` when available.

    ``expected_identity`` binds the handle to the identity the discovery
    snapshot recorded for ``pid``: when the pid was recycled between the scan
    and this call, the new identity does not match and no handle is captured,
    so an unrelated replacement process is never signalled.
    """
    identity = _read_process_identity(pid=pid)
    if identity is None:
        return None
    if expected_identity is not None and identity != expected_identity:
        return None
    pidfd_open = getattr(os, "pidfd_open", None)
    if callable(pidfd_open):
        try:
            pidfd = pidfd_open(pid, 0)
        except OSError:
            pidfd = None
        else:
            if not isinstance(pidfd, int):
                return _ProcessHandle(pid=pid, identity=identity, pidfd=None)
            if _read_process_identity(pid=pid) != identity:
                try:
                    os.close(pidfd)
                except OSError:
                    pass
                return None
            return _ProcessHandle(pid=pid, identity=identity, pidfd=pidfd)
    return _ProcessHandle(pid=pid, identity=identity, pidfd=None)


def _capture_process_handles(pids: set[int], identities: dict[int, str] | None = None) -> dict[int, _ProcessHandle]:
    """Capture stable process handles for every live ``pid`` in ``pids``.

    ``identities`` carries the start-time identities read during discovery; a
    pid whose current identity no longer matches is skipped.
    """
    handles: dict[int, _ProcessHandle] = {}
    for pid in pids:
        expected_identity = identities.get(pid) if identities is not None else None
        handle = _capture_process_handle(pid=pid, expected_identity=expected_identity)
        if handle is not None:
            handles[pid] = handle
    return handles


def _close_process_handle(handle: _ProcessHandle) -> None:
    """Close the kernel ``pidfd`` held by ``handle``, if any."""
    if handle.pidfd is None:
        return
    try:
        os.close(handle.pidfd)
    except OSError:
        return


def _close_process_handles(handles: dict[int, _ProcessHandle]) -> None:
    """Close every ``pidfd`` in ``handles`` and clear the mapping."""
    for handle in handles.values():
        _close_process_handle(handle=handle)
    handles.clear()


def _handle_is_valid(handle: _ProcessHandle) -> bool:
    """Return whether ``handle`` still refers to the captured live process."""
    pidfd_send_signal = getattr(signal, "pidfd_send_signal", None)
    if handle.pidfd is not None and callable(pidfd_send_signal):
        try:
            pidfd_send_signal(handle.pidfd, 0)
        except ProcessLookupError:
            return False
        except (PermissionError, OSError):
            return handle.identity is not None and _read_process_identity(pid=handle.pid) == handle.identity
        return True
    return handle.identity is not None and _read_process_identity(pid=handle.pid) == handle.identity


def _stop_captured_process(handle: _ProcessHandle) -> bool:
    """Send ``SIGSTOP`` to ``handle`` only when it still refers to the captured process."""
    pidfd_send_signal = getattr(signal, "pidfd_send_signal", None)
    if handle.pidfd is not None and callable(pidfd_send_signal):
        try:
            pidfd_send_signal(handle.pidfd, signal.SIGSTOP)
        except ProcessLookupError:
            return False
        except (PermissionError, OSError):
            return handle.identity is not None and _read_process_identity(pid=handle.pid) == handle.identity
        return True
    if handle.identity is None or _read_process_identity(pid=handle.pid) != handle.identity:
        return False
    try:
        os.kill(handle.pid, signal.SIGSTOP)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True
    return True


def _kill_captured_process(handle: _ProcessHandle) -> None:
    """Send ``SIGKILL`` directly to ``handle`` only when it still refers to the captured process.

    A descendant that changed its process group during the grace period is no
    longer reachable through its captured group, so the escalation signals the
    captured pid itself in addition to the groups.
    """
    pidfd_send_signal = getattr(signal, "pidfd_send_signal", None)
    if handle.pidfd is not None and callable(pidfd_send_signal):
        try:
            pidfd_send_signal(handle.pidfd, signal.SIGKILL)
        except ProcessLookupError:
            return
        except (PermissionError, OSError):
            return
        return
    if handle.identity is None or _read_process_identity(pid=handle.pid) != handle.identity:
        return
    try:
        os.kill(handle.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        return


def _quiesce_process_tree(
    pids: set[int],
    pgids: set[int],
    root_pid: int,
    handles: dict[int, _ProcessHandle] | None = None,
) -> tuple[set[int], set[int]]:
    """Stop the tree below the root so that it cannot grow any further.

    A stopped process cannot fork, so a tree whose every member is stopped
    cannot start a new child. Only processes whose captured identity still
    matches (via a Linux ``pidfd`` when available, or start-time identity
    otherwise) are signalled, so a descendant PID recycled during the grace
    period is never stopped.

    Args:
        pids: The pids known to belong to the tree.
        pgids: The process-group ids known to belong to the tree.
        root_pid: The pid of the root process.
        handles: Optional pre-captured handles keyed by pid; newly discovered
            descendants are added to it so the caller can close their fds.

    Returns:
        tuple[set[int], set[int]]: The verified pids and the group ids of the
            stopped tree, including the ones the scan found.
    """
    owns_handles = handles is None
    active_handles: dict[int, _ProcessHandle] = {} if handles is None else handles
    known = set(pids) & set(active_handles)
    groups = set(pgids)
    try:
        if not active_handles and pids:
            fresh_pids, fresh_pgids = collect_descendant_processes(root_pid=root_pid)
            groups |= fresh_pgids
            for pid in pids & fresh_pids:
                captured = _capture_process_handle(pid=pid)
                if captured is not None:
                    active_handles[pid] = captured
                    known.add(pid)
        for _ in range(TERMINATION_QUIESCE_ROUNDS):
            verified: set[int] = set()
            for pid in known:
                handle = active_handles.get(pid)
                if handle is not None and _stop_captured_process(handle=handle):
                    verified.add(pid)
            known = verified
            fresh_pids, fresh_pgids = collect_descendant_processes(root_pid=root_pid)
            groups |= fresh_pgids
            new_pids: set[int] = set()
            for pid in fresh_pids - known:
                handle = active_handles.get(pid)
                if handle is None or not _handle_is_valid(handle=handle):
                    if handle is not None:
                        # Drop the retired handle before closing it: leaving a
                        # closed pidfd in the map would let the final close close
                        # an unrelated descriptor once the number is reused.
                        del active_handles[pid]
                        _close_process_handle(handle=handle)
                    handle = _capture_process_handle(pid=pid)
                    if handle is None:
                        continue
                    active_handles[pid] = handle
                known.add(pid)
                new_pids.add(pid)
            if not new_pids:
                break
            for pid in new_pids:
                handle = active_handles.get(pid)
                if handle is not None:
                    _stop_captured_process(handle=handle)
        return known, groups
    finally:
        if owns_handles:
            _close_process_handles(handles=active_handles)


@dataclass
class _CallDescendantTracker:
    """Per-call state tracking descendants discovered while a subprocess runs."""

    process: asyncio.subprocess.Process
    root_pid: int
    root_identity: str | None
    root_pgid: int | None
    identities: dict[int, str]
    pgids: set[int]


def _reset_tracking_if_forked() -> None:
    """Clear inherited worker tracking state when running in a forked child."""
    global _TRACKED_OWNER_PID, _REAPER_TASK, _REAPER_LOOP, _REAPER_WAKE_EVENT
    current_pid = os.getpid()
    if _TRACKED_OWNER_PID != current_pid:
        _TRACKED_DESCENDANTS.clear()
        _TRACKED_PGIDS.clear()
        _ACTIVE_ROOT_PIDS.clear()
        _REAPER_TASK = None
        _REAPER_LOOP = None
        _REAPER_WAKE_EVENT = None
        _TRACKED_OWNER_PID = current_pid


def _enable_child_subreaper() -> bool:
    """Make this process the reaper of orphaned descendants on Linux.

    Without a subreaper, an orphaned child is reparented to PID 1. A long-lived
    worker whose PID 1 does not reap orphans accumulates them as zombies.
    ``PR_SET_CHILD_SUBREAPER`` is cleared across ``fork``, so the active pid is
    recorded and re-applied in forked work horses before they spawn children.

    Returns:
        bool: True when this process is configured as a child subreaper.
    """
    global _SUBREAPER_PID
    _reset_tracking_if_forked()
    if sys.platform != "linux":
        return False
    current_pid = os.getpid()
    if _SUBREAPER_PID == current_pid:
        return True
    try:
        prctl = ctypes.CDLL(None, use_errno=True).prctl
    except (OSError, AttributeError):
        return False
    prctl.argtypes = (
        ctypes.c_int,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
    )
    prctl.restype = ctypes.c_int
    try:
        result = prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
    except (OSError, ValueError, ctypes.ArgumentError):
        return False
    if type(result) is not int or result != 0:
        return False
    _SUBREAPER_PID = current_pid
    return True


def _waitpid_nohang(pid: int) -> int:
    """Poll ``pid`` with ``WNOHANG`` without ever issuing an unrestricted wait."""
    reaped_pid, _status = os.waitpid(pid, os.WNOHANG)
    return reaped_pid


_enable_child_subreaper()


def _start_call_descendant_tracker(process: asyncio.subprocess.Process) -> _CallDescendantTracker | None:
    """Create a descendant tracker for ``process`` when its pid is trackable."""
    root_pid = process.pid
    if not isinstance(root_pid, int) or root_pid <= 0:
        return None
    root_identity = _read_process_identity(pid=root_pid)
    root_pgid = _root_process_group(process=process)
    pgids = {root_pgid} if root_pgid is not None else set()
    return _CallDescendantTracker(
        process=process,
        root_pid=root_pid,
        root_identity=root_identity,
        root_pgid=root_pgid,
        identities={},
        pgids=pgids,
    )


def _read_proc_child_pids(pid: int) -> list[int] | None:
    """Return ``pid``'s direct children from ``/proc``, or None when unavailable.

    Every thread is read: a child forked by a worker thread is listed under
    that thread's ``children`` file, not the leader's. Each file costs one
    read, unlike a full process-table scan, so the watcher can poll a running
    tree without delaying a snapshot.

    Args:
        pid: The process whose children are read.

    Returns:
        list[int] | None: The child pids, or None when ``/proc`` does not expose them.
    """
    task_dir = Path(f"/proc/{pid}/task")
    try:
        thread_ids = [entry.name for entry in task_dir.iterdir() if entry.name.isdigit()]
    except OSError:
        return None
    if not thread_ids:
        return None
    child_pids: list[int] = []
    for thread_id in thread_ids:
        try:
            payload = (task_dir / thread_id / "children").read_text(encoding="utf-8", errors="replace")
            child_pids.extend(int(token) for token in payload.split())
        except (OSError, ValueError):
            continue
    return child_pids


def _walk_call_descendants(tracker: _CallDescendantTracker) -> None:
    """Record descendants reachable from ``tracker`` through ``/proc`` children entries.

    This is the watcher's cheap poll: a short-lived parent can exit long before
    a full process-table scan finishes, but each children file answers in one
    read, so the running tree is followed at a fine interval. Without ``/proc``
    there are no children files, so the process-table snapshot runs instead.
    """
    if not Path("/proc").is_dir():
        _snapshot_call_descendants(tracker=tracker)
        return
    pending: list[int] = []
    if tracker.process.returncode is None:
        observed_root_identity = _read_process_identity(pid=tracker.root_pid)
        if tracker.root_identity is None or observed_root_identity in (None, tracker.root_identity):
            pending.extend(_read_proc_child_pids(pid=tracker.root_pid) or [])
    for pid, recorded_identity in list(tracker.identities.items()):
        if _read_process_identity(pid=pid) == recorded_identity:
            pending.extend(_read_proc_child_pids(pid=pid) or [])

    current_self_pid = os.getpid()
    visited: set[int] = set()
    while pending:
        pid = pending.pop()
        if pid in visited or pid <= 0 or pid in (tracker.root_pid, current_self_pid) or pid in _ACTIVE_ROOT_PIDS:
            continue
        visited.add(pid)
        identity = _read_process_identity(pid=pid)
        recorded = tracker.identities.get(pid)
        if identity is None or (recorded is not None and recorded != identity):
            continue
        tracker.identities[pid] = identity
        pending.extend(_read_proc_child_pids(pid=pid) or [])


def _snapshot_call_descendants(tracker: _CallDescendantTracker) -> None:
    """Record newly discovered descendants of ``tracker.process`` with their identities."""
    snapshot_identities: dict[int, str] = {}
    records = read_process_table(identities=snapshot_identities)
    children: dict[int, list[int]] = {}
    groups: dict[int, int] = {}
    for pid, ppid, pgid in records:
        children.setdefault(ppid, []).append(pid)
        groups[pid] = pgid

    pending: list[int] = []
    if tracker.process.returncode is None:
        observed_root_identity = snapshot_identities.get(tracker.root_pid)
        if tracker.root_identity is None or observed_root_identity in (None, tracker.root_identity):
            pending.extend(children.get(tracker.root_pid, []))

    verified_pids = {
        pid
        for pid, recorded_identity in tracker.identities.items()
        if snapshot_identities.get(pid) == recorded_identity
    }
    for verified_pid in verified_pids:
        pending.extend(children.get(verified_pid, []))

    live_pgids = {groups[pid] for pid in verified_pids if pid in groups} & tracker.pgids
    if tracker.root_pgid is not None and _root_group_is_signalable(
        process=tracker.process, root_pgid=tracker.root_pgid
    ):
        live_pgids.add(tracker.root_pgid)
    for pid, _ppid, pgid in records:
        if pgid in live_pgids and pid != tracker.root_pid:
            pending.append(pid)

    current_self_pid = os.getpid()
    visited: set[int] = set()
    while pending:
        pid = pending.pop()
        if pid in visited or pid <= 0 or pid in (tracker.root_pid, current_self_pid) or pid in _ACTIVE_ROOT_PIDS:
            continue
        visited.add(pid)
        recorded = tracker.identities.get(pid)
        observed = snapshot_identities.get(pid)
        if recorded is not None:
            if observed is not None and observed != recorded:
                continue
        else:
            identity = observed if observed is not None else _read_process_identity(pid=pid)
            if identity is None:
                continue
            tracker.identities[pid] = identity
        pending.extend(children.get(pid, []))
        if pid in groups:
            tracker.pgids.add(groups[pid])


async def _watch_call_descendants(tracker: _CallDescendantTracker) -> None:
    """Periodically poll descendants of ``tracker.process`` while it runs.

    The ancestry walk runs every poll so a short-lived intermediate process is
    followed at a fine interval. The full snapshot still runs periodically:
    only a process-table scan can find a process that reparented into a
    recorded detached group between polls.
    """
    interval = DESCENDANT_DISCOVERY_INITIAL_INTERVAL
    next_snapshot = time.monotonic() + DESCENDANT_SNAPSHOT_INTERVAL
    while tracker.process.returncode is None:
        await asyncio.sleep(interval)
        if tracker.process.returncode is not None:
            return
        _walk_call_descendants(tracker=tracker)
        if time.monotonic() >= next_snapshot:
            _snapshot_call_descendants(tracker=tracker)
            next_snapshot = time.monotonic() + DESCENDANT_SNAPSHOT_INTERVAL
        interval = TERMINATION_POLL_INTERVAL


def _sweep_tracked_descendants() -> bool:
    """Expand and reap tracked descendants whose recorded identities still match.

    Each tracked PID is checked against its recorded start-time identity before
    ``os.waitpid(pid, os.WNOHANG)`` is called, and unrestricted ``waitpid`` is
    never used, so exit statuses owned by RQ work horses or ``asyncio`` child
    watchers are never consumed.

    Returns:
        bool: True when tracked descendants remain alive or unreaped.
    """
    _reset_tracking_if_forked()
    if not _TRACKED_DESCENDANTS:
        _TRACKED_PGIDS.clear()
        return False

    current_self_pid = os.getpid()
    snapshot_identities: dict[int, str] = {}
    records = read_process_table(identities=snapshot_identities)
    children: dict[int, list[int]] = {}
    groups: dict[int, int] = {}
    for pid, ppid, pgid in records:
        children.setdefault(ppid, []).append(pid)
        groups[pid] = pgid

    verified_seeds = {
        pid
        for pid, recorded_identity in _TRACKED_DESCENDANTS.items()
        if snapshot_identities.get(pid) == recorded_identity
    }
    live_pgids = {groups[pid] for pid in verified_seeds if pid in groups} & _TRACKED_PGIDS
    pending: list[int] = []
    for seed_pid in verified_seeds:
        pending.extend(children.get(seed_pid, []))
    for pid, _ppid, pgid in records:
        if pgid in live_pgids:
            pending.append(pid)

    visited: set[int] = set()
    while pending:
        pid = pending.pop()
        if pid in visited or pid <= 0 or pid == current_self_pid or pid in _ACTIVE_ROOT_PIDS:
            continue
        visited.add(pid)
        recorded = _TRACKED_DESCENDANTS.get(pid)
        observed = snapshot_identities.get(pid)
        if recorded is not None:
            if observed is not None and observed != recorded:
                continue
        else:
            identity = observed if observed is not None else _read_process_identity(pid=pid)
            if identity is None:
                continue
            _TRACKED_DESCENDANTS[pid] = identity
        pending.extend(children.get(pid, []))
        if pid in groups:
            _TRACKED_PGIDS.add(groups[pid])

    for pid, recorded_identity in list(_TRACKED_DESCENDANTS.items()):
        if pid <= 0 or pid == current_self_pid or pid in _ACTIVE_ROOT_PIDS:
            _TRACKED_DESCENDANTS.pop(pid, None)
            continue
        observed = snapshot_identities.get(pid)
        if observed is not None and observed != recorded_identity:
            _TRACKED_DESCENDANTS.pop(pid, None)
            continue
        if _read_process_identity(pid=pid) != recorded_identity:
            _TRACKED_DESCENDANTS.pop(pid, None)
            continue
        try:
            reaped_pid = _waitpid_nohang(pid=pid)
        except ChildProcessError:
            if _read_process_identity(pid=pid) != recorded_identity:
                _TRACKED_DESCENDANTS.pop(pid, None)
            continue
        except OSError:
            continue
        if reaped_pid == pid:
            _TRACKED_DESCENDANTS.pop(pid, None)

    _TRACKED_PGIDS.intersection_update({groups[pid] for pid in _TRACKED_DESCENDANTS if pid in groups})
    return bool(_TRACKED_DESCENDANTS)


async def _reap_tracked_descendants_loop(wake_event: asyncio.Event) -> None:
    """Sweep ``_TRACKED_DESCENDANTS`` on the running loop until none remain."""
    interval = TERMINATION_POLL_INTERVAL
    try:
        while _TRACKED_DESCENDANTS:
            wake_event.clear()
            previous_count = len(_TRACKED_DESCENDANTS)
            if not _sweep_tracked_descendants():
                return
            if len(_TRACKED_DESCENDANTS) < previous_count:
                interval = TERMINATION_POLL_INTERVAL
            try:
                await asyncio.wait_for(wake_event.wait(), timeout=interval)
            except TimeoutError:
                interval = min(interval * 2, DESCENDANT_REAP_MAX_INTERVAL)
            else:
                interval = TERMINATION_POLL_INTERVAL
    except asyncio.CancelledError:
        _sweep_tracked_descendants()
        raise


def _ensure_descendant_reaper_task() -> None:
    """Ensure a background task is sweeping ``_TRACKED_DESCENDANTS`` on this loop."""
    global _REAPER_TASK, _REAPER_LOOP, _REAPER_WAKE_EVENT
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if (
        _REAPER_TASK is not None
        and not _REAPER_TASK.done()
        and _REAPER_LOOP is running_loop
        and _REAPER_WAKE_EVENT is not None
    ):
        _REAPER_WAKE_EVENT.set()
        return
    wake_event = asyncio.Event()
    _REAPER_LOOP = running_loop
    _REAPER_WAKE_EVENT = wake_event
    _REAPER_TASK = running_loop.create_task(_reap_tracked_descendants_loop(wake_event=wake_event))


def _register_tracked_descendants(identities: dict[int, str], pgids: set[int]) -> None:
    """Register discovered descendants for worker-side identity-checked reaping."""
    _reset_tracking_if_forked()
    if _TRACKED_DESCENDANTS:
        _sweep_tracked_descendants()
    current_self_pid = os.getpid()
    added_any = False
    for pid, identity in identities.items():
        if not identity or pid <= 0 or pid == current_self_pid or pid in _ACTIVE_ROOT_PIDS:
            continue
        existing = _TRACKED_DESCENDANTS.get(pid)
        if existing is None or existing != identity:
            _TRACKED_DESCENDANTS[pid] = identity
            added_any = True
    if added_any:
        _TRACKED_PGIDS.update(pgids)
    if _sweep_tracked_descendants():
        _ensure_descendant_reaper_task()


def _complete_call_descendant_tracking(tracker: _CallDescendantTracker | None) -> None:
    """Snapshot final descendants of a completed call and schedule reaping."""
    if tracker is None:
        return
    _snapshot_call_descendants(tracker=tracker)
    _register_tracked_descendants(identities=tracker.identities, pgids=tracker.pgids)


async def _reap_descendants(pids: set[int], pgids: set[int]) -> None:
    """Reap killed descendants that reparented to this subreaper.

    A descendant is only reapable while it is this process's child, which is
    the case once its own parent has died and it reparented to the subreaper.
    Pids are taken from the captured handles and from the process table for the
    captured groups, so a child whose root exited before the scan ran is still
    reaped. Pids that never become ours are left alone after the bounded wait.

    Args:
        pids: The captured descendant pids to reap.
        pgids: The captured process groups to reap.
    """
    reap_pids = set(pids)
    if pgids:
        reap_pids |= {pid for pid, _ppid, pgid in read_process_table() if pgid in pgids}
    if not reap_pids:
        return
    remaining = set(reap_pids)
    deadline = time.monotonic() + TERMINATION_REAP_TIMEOUT
    while remaining and time.monotonic() < deadline:
        reaped_any = False
        for pid in list(remaining):
            try:
                reaped_pid, _status = os.waitpid(pid, os.WNOHANG)
            except (ChildProcessError, OSError):
                continue
            if reaped_pid == pid:
                remaining.discard(pid)
                reaped_any = True
        if not remaining:
            break
        if not reaped_any:
            await asyncio.sleep(TERMINATION_POLL_INTERVAL)


def reap_descendant_processes(pids: set[int], pgids: set[int], timeout: float = TERMINATION_REAP_TIMEOUT) -> None:
    """Reap killed descendants that reparented to this child subreaper.

    Blocking variant of :func:`_reap_descendants`, for the worker's hard-stop
    path which cannot await. Only pids in the captured set or the captured
    groups are waited on, so unrelated children are left to their owner.

    Args:
        pids: The captured descendant pids to reap.
        pgids: The captured process groups to reap.
        timeout: Seconds to keep retrying before giving up.
    """
    reap_pids = set(pids)
    if pgids:
        reap_pids |= {pid for pid, _ppid, pgid in read_process_table() if pgid in pgids}
    deadline = time.monotonic() + timeout
    while reap_pids and time.monotonic() < deadline:
        reaped_any = False
        for pid in list(reap_pids):
            try:
                reaped_pid, _status = os.waitpid(pid, os.WNOHANG)
            except (ChildProcessError, OSError):
                continue
            if reaped_pid == pid:
                reap_pids.discard(pid)
                reaped_any = True
        if reap_pids and not reaped_any:
            time.sleep(TERMINATION_POLL_INTERVAL)


async def terminate_process_tree(
    process: asyncio.subprocess.Process,
    grace_period: float | None = None,
) -> None:
    """Stop a subprocess and every process it started, then confirm they exited.

    The direct process is asked to stop first, so a tool that cleans up its own
    children on exit can run that cleanup: OpenCode kills the groups of the
    shell commands it started detached from an exit hook, and that hook is
    skipped when the process is killed outright. The descendant tree is
    captured before any signal is sent, because a killed parent reparents its
    children and the ancestry that identifies their groups is lost. The root's
    own group is signalled as well, and it outlives the root: a child that
    keeps the pipes open holds the group after the root exited, and the group
    is only signalled while its id was not recycled by another process.

    A root that ignored SIGTERM can start children while the grace period
    runs, so the root is stopped before the escalation and the tree below it
    is stopped with it: a stopped process cannot fork, so the fresh scan
    taken after the stop sees every child the tree started. The fresh scan only
    runs while the root is alive, and the initial snapshot is discarded once the
    root has been reaped, because a reaped root's pid can already belong to
    another process. The captured groups are killed and re-checked until they
    are gone; captured pids that changed group in the grace period are signalled
    directly as well.

    The cleanup bounds what it can reach: a child that was reparented before
    the first snapshot and left the root's group is not found, and the
    confirmation gives up when its timeout expires, so a process that survives
    the signals can outlive the call.

    A cancellation that arrives while the cleanup waits does not skip the kill
    step: it is remembered, the cleanup still runs to the end, and it is
    re-raised once every captured process is stopped.

    Args:
        process: The running subprocess to terminate.
        grace_period: Seconds to wait for a graceful exit before killing;
            defaults to ``TERMINATION_GRACE_PERIOD``.

    Raises:
        asyncio.CancelledError: When the caller was cancelled during the cleanup.
    """
    grace = TERMINATION_GRACE_PERIOD if grace_period is None else grace_period
    cancelled = False
    subreaper_enabled = _enable_child_subreaper()
    root_pgid = _root_process_group(process=process)
    discovered_identities: dict[int, str] = {}
    scanned_pids, scanned_pgids = collect_descendant_processes(root_pid=process.pid, identities=discovered_identities)
    if process.returncode is None:
        descendant_pids, descendant_pgids = scanned_pids, scanned_pgids
    else:
        # A reaped root's pid can already belong to another process, so a scan
        # keyed on it would capture that process's children. The scan still runs
        # (its callers observe one snapshot) but its result is discarded.
        descendant_pids, descendant_pgids = set(), set()
        discovered_identities.clear()
    handles = _capture_process_handles(pids=descendant_pids, identities=discovered_identities)
    try:
        _signal_root_process(process=process, sig=signal.SIGTERM, root_pgid=root_pgid)
        try:
            async with asyncio.timeout(grace):
                await process.wait()
        except TimeoutError:
            pass
        except asyncio.CancelledError:
            cancelled = True

        _stop_root_process(process=process)
        if process.returncode is None:
            # The root cannot fork while it is stopped, and neither can the
            # descendants it already started: the whole tree is quiesced before
            # the final scan, so a child created during the grace period is found
            # and stopped too. The scan only runs while the root is alive, because
            # a reaped root's pid can already belong to another process.
            descendant_pids, descendant_pgids = _quiesce_process_tree(
                pids=descendant_pids, pgids=descendant_pgids, root_pid=process.pid, handles=handles
            )
        else:
            descendant_pids = {
                pid for pid in descendant_pids if pid in handles and _handle_is_valid(handle=handles[pid])
            }

        _signal_root_process(process=process, sig=signal.SIGKILL, root_pgid=root_pgid)
        signal_process_groups(pids=descendant_pids, pgids=descendant_pgids, sig=signal.SIGKILL)
        for pid in descendant_pids:
            handle = handles.get(pid)
            if handle is not None:
                _kill_captured_process(handle=handle)
        deadline = time.monotonic() + TERMINATION_CONFIRM_TIMEOUT
        while time.monotonic() < deadline:
            descendant_pids = {
                pid for pid in descendant_pids if pid in handles and _handle_is_valid(handle=handles[pid])
            }
            for pid in descendant_pids:
                handle = handles.get(pid)
                if handle is not None:
                    _kill_captured_process(handle=handle)
            groups = live_process_groups(pids=descendant_pids, pgids=descendant_pgids)
            if (
                root_pgid is not None
                and _root_group_is_signalable(process=process, root_pgid=root_pgid)
                and _process_group_exists(pgid=root_pgid)
            ):
                groups.add(root_pgid)
            if not groups:
                break
            for pgid in groups:
                _signal_process_group(pgid=pgid, sig=signal.SIGKILL)
            try:
                await asyncio.sleep(TERMINATION_POLL_INTERVAL)
            except asyncio.CancelledError:
                cancelled = True

        try:
            async with asyncio.timeout(TERMINATION_CONFIRM_TIMEOUT):
                await process.wait()
        except TimeoutError:
            pass
        except asyncio.CancelledError:
            cancelled = True

        if subreaper_enabled:
            reap_groups = set(descendant_pgids)
            if root_pgid is not None and _root_group_is_signalable(process=process, root_pgid=root_pgid):
                reap_groups.add(root_pgid)
            await _reap_descendants(pids=set(handles), pgids=reap_groups)
    finally:
        _close_process_handles(handles=handles)

    if cancelled:
        raise asyncio.CancelledError


def _close_process_pipes(process: asyncio.subprocess.Process) -> None:
    """Close the pipe transports of ``process`` so their descriptors are released."""
    if isinstance(process.stdin, asyncio.StreamWriter):
        process.stdin.close()
    transport = getattr(process, "_transport", None)
    if isinstance(transport, asyncio.SubprocessTransport):
        for fd in (0, 1, 2):
            pipe_transport = transport.get_pipe_transport(fd=fd)
            if pipe_transport is not None:
                pipe_transport.close()
        transport.close()
    for stream in (process.stdout, process.stderr):
        stream_transport = getattr(stream, "_transport", None)
        if isinstance(stream_transport, asyncio.BaseTransport):
            stream_transport.close()


async def _drain_stream_tasks(streams: list[asyncio.Task[Any]], process: asyncio.subprocess.Process) -> None:
    """Bound the drain of ``streams``, cancelling pending tasks and closing pipes."""
    try:
        async with asyncio.timeout(delay=TERMINATION_CONFIRM_TIMEOUT):
            await asyncio.gather(*streams, return_exceptions=True)
    except TimeoutError:
        for stream_task in streams:
            if not stream_task.done():
                stream_task.cancel()
        _close_process_pipes(process=process)
        await asyncio.gather(*streams, return_exceptions=True)
        return
    except asyncio.CancelledError:
        for stream_task in streams:
            if not stream_task.done():
                stream_task.cancel()
        _close_process_pipes(process=process)
        await asyncio.gather(*streams, return_exceptions=True)
        raise
    _close_process_pipes(process=process)


async def run_command(
    command: list,
    target_path: Path,
    disable_stdio: bool = False,
    environment: SessionEnvironment | None = None,
    input_text: str | None = None,
    timeout: int | None = SUBPROCESS_TIMEOUT,
    project_id: str | None = None,
    forward_tracing: bool = False,
) -> tuple[int, str, str]:
    """Run a command as a subprocess and capture its output.

    Streams stdout and stderr while the process runs, optionally suppressing
    live output, and returns the exit code and captured streams. Streams are
    consumed in fixed-size chunks rather than line by line, so a command that
    emits an oversized line (a large JSON payload, for instance) is read in
    full instead of aborting on a reader limit. A line that buffers past
    ``SUBPROCESS_LINE_LIMIT`` kills and reaps the process instead, so a child
    that writes without ever emitting a newline cannot exhaust memory. When
    ``input_text`` is given it is piped to the process on stdin, which lets
    callers deliver large payloads (e.g. prompts) without command-line length
    limits. The captured streams reproduce the child's output verbatim: the
    reader yields newline-terminated lines, so the lines are concatenated
    without an added separator and no blank line appears between them.

    Args:
        command: The command to run as a list of arguments.
        target_path: The working directory for the process.
        disable_stdio: Whether to suppress live output to stdout.
        environment: The resolved session environment; its subprocess layers
            (user-shared, project and derived tracing vars) are forwarded.
        input_text: Optional text to pipe to the process on stdin.
        timeout: Timeout in seconds; on expiry the process tree is stopped and
            exit code -1 is returned.
        project_id: Optional project id whose OS opt-ins are merged into the
            subprocess environment.
        forward_tracing: Whether to add the platform ``LANGSMITH_API_KEY`` for a
            subprocess that emits traces.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr.
    """
    merged_env = build_subprocess_env(
        environment=environment,
        project_id=project_id,
        target_path=target_path,
        forward_tracing=forward_tracing,
    )
    process_kwargs: dict[str, Any] = {
        "cwd": target_path,
        "env": merged_env,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "limit": SUBPROCESS_READ_LIMIT,
    }
    if hasattr(os, "setsid"):
        process_kwargs["start_new_session"] = True
    if input_text is not None:
        process_kwargs["stdin"] = asyncio.subprocess.PIPE
    subreaper_enabled = _enable_child_subreaper()
    process = await asyncio.create_subprocess_exec(*command, **process_kwargs)
    root_pid = process.pid if isinstance(process.pid, int) and process.pid > 0 else None
    if root_pid is not None:
        _ACTIVE_ROOT_PIDS.add(root_pid)
    try:
        if not process.stdout or not process.stderr:
            await terminate_process_tree(process=process)
            raise AttributeError("stdout/stderr is None")

        result, error = [], []
        streams: list[asyncio.Task] = []
        tracker = _start_call_descendant_tracker(process=process) if subreaper_enabled else None
        try:
            async with asyncio.timeout(timeout):
                streams = [
                    asyncio.ensure_future(live_stream(process.stdout, result=result, disable_stdio=disable_stdio)),
                    asyncio.ensure_future(live_stream(process.stderr, result=error, disable_stdio=disable_stdio)),
                ]
                if input_text is not None:
                    if process.stdin is None:
                        await terminate_process_tree(process=process)
                        raise AttributeError("stdin is None")
                    streams.append(asyncio.ensure_future(pipe_stdin_input(stdin=process.stdin, text=input_text)))
                watcher_task = (
                    asyncio.ensure_future(_watch_call_descendants(tracker=tracker)) if tracker is not None else None
                )
                try:
                    await asyncio.gather(*streams)
                finally:
                    if watcher_task is not None:
                        watcher_task.cancel()
                        await asyncio.gather(watcher_task, return_exceptions=True)

                if tracker is not None:
                    _snapshot_call_descendants(tracker=tracker)
                exit_code = await process.wait()
                _complete_call_descendant_tracking(tracker=tracker)
        except TimeoutError:
            await terminate_process_tree(process=process)
            exit_code = -1
            error.append("Command timed out\n")
        except StreamLineLimitError as e:
            await terminate_process_tree(process=process)
            await _drain_stream_tasks(streams=streams, process=process)
            exit_code = -1
            error.append(f"{e}\n")
        except asyncio.CancelledError:
            await terminate_process_tree(process=process)
            raise
    finally:
        if root_pid is not None:
            _ACTIVE_ROOT_PIDS.discard(root_pid)

    return exit_code, "".join(result) if result else "", "".join(error) if error else ""


async def run_command_to_file(
    command: list,
    target_path: Path,
    disable_stdio: bool = False,
    environment: SessionEnvironment | None = None,
    timeout: int | None = SUBPROCESS_TIMEOUT,
    project_id: str | None = None,
) -> tuple[int, str, str]:
    """Run a command with stdout redirected to a temp file, then read it back.

    Necessary for subprocesses (e.g. ``opencode export``) that truncate output
    to the OS pipe buffer (64KB) when stdout is a PIPE instead of a regular
    file or TTY. Behaves like ``run_command`` but redirects stdout to a temp
    file, reads it back after the process exits, and deletes the file.

    Args:
        command: The command to run as a list of arguments.
        target_path: The working directory for the process.
        disable_stdio: Whether to suppress live stderr output.
        environment: The resolved session environment; its subprocess layers
            (user-shared, project and derived tracing vars) are forwarded.
        timeout: Timeout in seconds; on expiry the process is killed.
        project_id: Optional project id whose OS opt-ins are merged into the
            subprocess environment.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr.
    """
    merged_env = build_subprocess_env(
        environment=environment,
        project_id=project_id,
        target_path=target_path,
    )

    tmp = tempfile.NamedTemporaryFile(mode="w+b", delete=False)
    tmp.close()
    tmp_path = Path(tmp.name)
    try:
        with tmp_path.open("w+b") as stdout_file:
            process_kwargs: dict[str, Any] = {
                "cwd": target_path,
                "env": merged_env,
                "stdout": stdout_file,
                "stderr": asyncio.subprocess.PIPE,
                "limit": SUBPROCESS_READ_LIMIT,
            }
            if hasattr(os, "setsid"):
                process_kwargs["start_new_session"] = True
            subreaper_enabled = _enable_child_subreaper()
            process = await asyncio.create_subprocess_exec(*command, **process_kwargs)
            root_pid = process.pid if isinstance(process.pid, int) and process.pid > 0 else None
            if root_pid is not None:
                _ACTIVE_ROOT_PIDS.add(root_pid)
            try:
                if not process.stderr:
                    await terminate_process_tree(process=process)
                    raise AttributeError("stderr is None")

                error: list[str] = []
                tracker = _start_call_descendant_tracker(process=process) if subreaper_enabled else None
                try:
                    async with asyncio.timeout(timeout):
                        watcher_task = (
                            asyncio.ensure_future(_watch_call_descendants(tracker=tracker))
                            if tracker is not None
                            else None
                        )
                        try:
                            await live_stream(process.stderr, result=error, disable_stdio=disable_stdio)
                        finally:
                            if watcher_task is not None:
                                watcher_task.cancel()
                                await asyncio.gather(watcher_task, return_exceptions=True)
                        if tracker is not None:
                            _snapshot_call_descendants(tracker=tracker)
                        exit_code = await process.wait()
                        _complete_call_descendant_tracking(tracker=tracker)
                except TimeoutError:
                    await terminate_process_tree(process=process)
                    exit_code = -1
                    error.append("Command timed out\n")
                except StreamLineLimitError as e:
                    await terminate_process_tree(process=process)
                    exit_code = -1
                    error.append(f"{e}\n")
                except asyncio.CancelledError:
                    await terminate_process_tree(process=process)
                    raise
            finally:
                if root_pid is not None:
                    _ACTIVE_ROOT_PIDS.discard(root_pid)

        stdout_data = tmp_path.read_bytes().decode(errors="replace")
    finally:
        tmp_path.unlink(missing_ok=True)

    return exit_code, stdout_data, "".join(error) if error else ""
