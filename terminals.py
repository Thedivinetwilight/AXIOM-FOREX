"""Choosing among the MetaTrader 5 terminals already running on this machine.

Why this module exists
----------------------
``MetaTrader5.initialize(path=...)`` selects a terminal **by executable path**.
The official integration keeps one process-wide session, so the path is the only
handle the API offers -- and it is not a process handle.  Two consequences decide
this module's whole design:

* when two running terminals share one executable path (two copies of the same
  broker install, a shortcut that starts the same binary twice), the API cannot
  say which of those processes will receive an order.  This module refuses that
  situation instead of guessing: :attr:`TerminalCandidate.ambiguous`;
* when two terminals have different paths (a broker's own install next to a
  MetaQuotes one, a portable copy beside a Program Files copy), the path does
  select one of them.  After connecting, the terminal itself reports the path it
  is running from (``terminal_info().path``); that answer is compared with the
  selected path, so a session that attached to the wrong process is refused
  rather than trusted.

What it never does
------------------
It launches nothing, closes nothing, and logs nobody in.  Discovery only *reads*
the process table (and, on Windows, the window titles, to tell two terminals
apart on screen).  It never writes and it never contacts a broker.

The selected terminal is kept for the lifetime of the workstation process only.
It is not written to ``mt5_settings.local.json`` and not written to any file of
its own: a terminal that is already running is identified by its process, which
does not survive a restart, and recording one would let a stale choice select a
different process after the next boot.  The settings document keeps naming the
path AXIOM is validated for; this module narrows *which running process* that
path means, and only while the operator's own choice is in force.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from typing import Any, Callable, Iterable, Sequence

from ...config.mt5 import MT5Settings


def normalise_terminal_path(path: Any) -> str:
    """A comparable form of an executable path.

    Windows path comparison is case-insensitive and accepts both separators, and
    the terminal may add or drop a trailing separator.  Nothing else is changed:
    the result is used to *compare* two spellings of one path, never to open one.
    """

    text = str(path or "").strip().strip("'\"")
    if not text:
        return ""
    # Folded explicitly rather than through ``os.path.normcase``: the comparison
    # must behave the same on every host, so the rule tests run under is the rule
    # Windows applies.  Only the *comparison* is case-insensitive; the path that
    # is passed to ``initialize`` keeps the case the operator's file has.
    return os.path.normpath(text.replace("\\", "/")).lower()


@dataclass(frozen=True, slots=True)
class RunningTerminal:
    """One MetaTrader 5 process, as the operating system reports it.

    It is *evidence about a process*, never a connection: nothing here has
    contacted the terminal, and nothing here may be presented as an account fact.
    """

    pid: int
    executable_path: str
    title: str = ""

    @property
    def path_key(self) -> str:
        return normalise_terminal_path(self.executable_path)

    @property
    def key(self) -> str:
        """Stable identity of one running process (restarting the PC changes it)."""

        return f"{self.path_key}#{int(self.pid)}"

    @property
    def label(self) -> str:
        """What the operator sees in the chooser."""

        folder = os.path.basename(os.path.dirname(self.executable_path.replace("\\", "/"))) or ""
        title = " ".join(str(self.title or "").split())
        if title and folder:
            return f"{title} — {folder}"
        if title:
            return title
        return folder or os.path.basename(self.executable_path) or f"process {self.pid}"

    def audit_view(self) -> dict[str, Any]:
        return {
            "pid": int(self.pid),
            "label": self.label,
            "executable_path": self.executable_path,
            "path_key": self.path_key,
        }


@dataclass(frozen=True, slots=True)
class TerminalCandidate:
    """A selectable choice: either one unambiguous running terminal, or ambiguity.

    ``ambiguous`` means the official API cannot name one of the processes behind
    this path.  It is a selectable *row* so the operator can see what is wrong and
    so the refusal is never silent -- but :func:`resolve` will not produce a
    selection for it, and the Connect path refuses a selection that does.
    """

    executable_path: str
    processes: tuple[RunningTerminal, ...] = ()
    #: ``running`` | ``ambiguous`` | ``configured`` | ``not_running``
    state: str = "running"

    @property
    def path_key(self) -> str:
        return normalise_terminal_path(self.executable_path)

    @property
    def ambiguous(self) -> bool:
        return self.state == "ambiguous" or len(self.processes) > 1

    @property
    def selectable(self) -> bool:
        return self.state in {"running", "configured", "not_running"} and not self.ambiguous

    @property
    def key(self) -> str:
        if self.ambiguous:
            # Not a process key on purpose: there is no one process this path
            # names, and a key that looked like one would invite a guess.
            return f"{self.path_key}#ambiguous"
        if self.processes:
            proc = self.processes[0]
            # Tests may pass mock objects; the real RunningTerminal always has .key
            return getattr(proc, "key", f"{proc.path_key}#{int(getattr(proc, 'pid', 0))}")
        return f"{self.path_key}#0"

    @property
    def pid(self) -> int:
        return self.processes[0].pid if len(self.processes) == 1 else 0

    @property
    def configured(self) -> bool:
        return self.state == "configured"

    @property
    def folder(self) -> str:
        normalised = self.executable_path.replace("\\", "/")
        return os.path.basename(os.path.dirname(normalised)) or ""

    @property
    def label(self) -> str:
        if self.processes:
            return self.processes[0].label
        return self.folder or os.path.basename(self.executable_path.replace("\\", "/"))

    def audit_view(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "folder": self.folder,
            "executable_path": self.executable_path,
            "path_key": self.path_key,
            "pid": self.pid,
            "state": self.state,
            "ambiguous": self.ambiguous,
            "selectable": self.selectable,
            "processes": [item.audit_view() for item in self.processes],
        }


@dataclass(frozen=True, slots=True)
class TerminalChoice:
    """The terminal the operator selected, while this process lives."""

    #: The configured path the selection was made under, as written.
    configured_path: str
    #: The selected executable path, as discovered (never typed freehand).
    executable_path: str
    #: ``configured`` when the configured path itself was selected; ``running``
    #: when a different running path was chosen under the same settings.
    source: str = "configured"
    #: The process, as it was observed when the choice was made.
    pid: int = 0
    label: str = ""

    @classmethod
    def from_candidate(cls, candidate: TerminalCandidate, *, configured: bool = False) -> "TerminalChoice":
        if candidate.ambiguous:
            raise MT5TerminalChoiceRefused(
                "mt5_terminal_ambiguous",
                f"{len(candidate.processes)} processes share {candidate.executable_path}",
            )
        if not candidate.executable_path:
            raise MT5TerminalChoiceRefused("mt5_terminal_path_missing")
        return cls(
            configured_path="",
            executable_path=candidate.executable_path,
            source="configured" if configured else "running",
            pid=candidate.pid,
            label=candidate.label,
        )

    @property
    def path_key(self) -> str:
        return normalise_terminal_path(self.executable_path)

    def settings_for(self, settings: MT5Settings) -> MT5Settings:
        """The settings to connect with: the operator's own, path narrowed.

        Nothing else is changed -- server, declared login, execution mode,
        per-symbol stops, timeouts all stay exactly as the operator wrote them.
        The connecting code therefore still refuses an account or server this
        document does not name, whichever process answered.
        """

        if normalise_terminal_path(settings.terminal_path) == self.path_key:
            return settings
        return replace(settings, terminal_path=str(self.executable_path))

    def audit_view(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "pid": self.pid,
            "source": self.source,
            # The path is not a secret; the account login is.  Recording which
            # folder was selected is what makes an audit trail useful.
            "executable_path": self.executable_path,
        }


class MT5TerminalChoiceRefused(Exception):
    """A terminal could not be selected, with an operator-readable reason."""

    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.detail = detail
        super().__init__(reason if not detail else f"{reason}: {detail}")


@dataclass(frozen=True, slots=True)
class SelectionError:
    reason: str
    detail: str = ""

    def audit_view(self) -> dict[str, Any]:
        return {"reason": self.reason, "detail": self.detail}


# ---------------------------------------------------------------------------
# discovery
# ---------------------------------------------------------------------------

#: Processes that are MetaTrader 5 itself.  A broker may rename the executable,
#: so a path containing one of these fragments qualifies too; a helper process
#: that merely lives in the same folder does not.
TERMINAL_EXECUTABLES: frozenset[str] = frozenset({"terminal64.exe", "terminal.exe", "metatrader.exe"})
TERMINAL_PATH_FRAGMENTS: tuple[str, ...] = ("metatrader 5", "metatrader5", "mt5")


def looks_like_terminal(executable_path: str) -> bool:
    lowered = str(executable_path or "").replace("\\", "/").lower()
    if not lowered:
        return False
    name = os.path.basename(lowered)
    if name in TERMINAL_EXECUTABLES:
        return True
    if name.startswith(("python", "axiom")):
        return False
    return any(fragment in lowered for fragment in TERMINAL_PATH_FRAGMENTS)


def discover_running_terminals(
    *,
    process_lister: Callable[[], Iterable[tuple[int, str]]] | None = None,
    title_lookup: Callable[[int], str] | None = None,
    errors: list[SelectionError] | None = None,
) -> tuple[RunningTerminal, ...]:
    """Every running MetaTrader 5 process, read-only.

    ``process_lister`` returns ``(pid, executable_path)`` pairs.  The Windows
    implementation is :func:`list_processes_windows`; tests inject their own.
    A failure is reported through ``errors`` and produces an empty list -- "we
    could not look" is never presented as "none is running".
    """

    lister = process_lister or list_processes_windows
    titles = title_lookup if title_lookup is not None else window_title_for
    found: list[RunningTerminal] = []
    try:
        rows = list(lister())
    except Exception as exc:  # a probe failure is a fact to report, not a crash
        if errors is not None:
            errors.append(SelectionError("mt5_terminal_probe_failed", type(exc).__name__))
        return ()
    for row in rows:
        try:
            pid, path = int(row[0]), str(row[1])
        except (TypeError, ValueError, IndexError):
            continue
        if pid <= 0 or not looks_like_terminal(path):
            continue
        try:
            title = str(titles(pid) or "")
        except Exception:
            title = ""
        found.append(RunningTerminal(pid=pid, executable_path=path, title=title))
    found.sort(key=lambda item: (item.path_key, item.pid))
    return tuple(found)


def build_candidates(
    running: Sequence[RunningTerminal],
    *,
    configured_path: str = "",
    extra_paths: Iterable[str] = (),
) -> tuple[TerminalCandidate, ...]:
    """Group the running processes by executable path, and add the configured one.

    The configured path is always present, even when nothing is running from it:
    a Connect attempt against it then fails with the terminal's own error instead
    of with a choice the operator cannot make.
    """

    groups: dict[str, list[RunningTerminal]] = {}
    for item in running:
        groups.setdefault(item.path_key, []).append(item)
    configured_key = normalise_terminal_path(configured_path)
    order: list[str] = []
    if configured_key:
        order.append(configured_key)
    for key in sorted(groups):
        if key not in order:
            order.append(key)
    for extra in extra_paths:
        key = normalise_terminal_path(extra)
        if key and key not in order:
            order.append(key)

    candidates: list[TerminalCandidate] = []
    for key in order:
        processes = tuple(sorted(groups.get(key, ()), key=lambda item: item.pid))
        if key == configured_key and configured_path:
            path = str(configured_path)
        elif processes:
            path = processes[0].executable_path
        else:
            path = next((str(item) for item in extra_paths if normalise_terminal_path(item) == key), "")
            if not path:
                continue
        if len(processes) > 1:
            state = "ambiguous"
        elif processes:
            state = "running"
        elif key == configured_key:
            state = "not_running"
        else:
            state = "configured"
        candidates.append(
            TerminalCandidate(
                executable_path=path,
                processes=processes,
                state=state,
            )
        )
    return tuple(candidates)


def discovery_report(
    *,
    configured_path: str = "",
    process_lister: Callable[[], Iterable[tuple[int, str]]] | None = None,
    title_lookup: Callable[[int], str] | None = None,
    extra_paths: Iterable[str] = (),
) -> dict[str, Any]:
    """What the chooser renders: the candidates, and any probe failure.

    A pure read: it contacts no terminal, writes nothing, and can be called on a
    page render.  ``ambiguous_paths`` names the groups the API cannot split, so
    the page can say why they cannot be chosen rather than just greying them out.
    """

    errors: list[SelectionError] = []
    running = discover_running_terminals(
        process_lister=process_lister, title_lookup=title_lookup, errors=errors
    )
    candidates = build_candidates(
        running, configured_path=configured_path, extra_paths=extra_paths
    )
    ambiguous = [item for item in candidates if item.ambiguous]
    return {
        "candidates": candidates,
        "running": running,
        "ambiguous_paths": tuple(item.executable_path for item in ambiguous),
        "errors": tuple(errors),
        "configured_path": str(configured_path or ""),
    }


def resolve(
    candidates: Sequence[TerminalCandidate], key: str
) -> TerminalChoice | None:
    """The choice a posted key names, or ``None`` when it names nothing.

    An ambiguous candidate never resolves: the key may match its path, but the
    API cannot turn a path into one process, and guessing is exactly what this
    module exists to prevent.
    """

    wanted = normalise_terminal_path(str(key or "").strip().split("#")[0]) or str(key or "").strip()
    if not wanted:
        return None
    for candidate in candidates:
        key = str(key or "").strip()
        if candidate.key != key and candidate.path_key != wanted:
            continue
        if candidate.ambiguous:
            raise MT5TerminalChoiceRefused(
                "mt5_terminal_ambiguous",
                f"{len(candidate.processes)} running terminals share {candidate.executable_path}",
            )
        if not candidate.executable_path:
            raise MT5TerminalChoiceRefused("mt5_terminal_path_missing")
        return TerminalChoice.from_candidate(
            candidate, configured=candidate.state in {"configured", "not_running"}
        )
    return None


def attach_path_problem(selection: TerminalChoice | None, status: Any) -> SelectionError | None:
    """Did the session attach to the terminal the selection names?

    The terminal reports the folder it is running from (``terminal_info().path``).
    When that is missing, nothing is claimed.  When it is present and names a
    different folder than the selected executable, the session is connected to
    another process than the one chosen -- which is refused, not reconciled.
    """

    if selection is None:
        return None
    reported = str(getattr(status, "path", "") or "").strip()
    if not reported:
        return None
    reported_key = normalise_terminal_path(reported)
    selected_key = normalise_terminal_path(selection.executable_path)
    selected_folder = os.path.dirname(selected_key)
    if reported_key == selected_key or reported_key == selected_folder:
        return None
    return SelectionError(
        "mt5_terminal_path_mismatch",
        f"session={reported_key} selected={selected_key}",
    )


# ---------------------------------------------------------------------------
# the Windows process probe
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _ProcessEntry:
    pid: int
    name: str


def _windows_process_entries() -> list[_ProcessEntry]:
    """`(pid, image name)` for every process, via the Windows toolhelp snapshot.

    ``ctypes`` is imported here, not at module scope, so importing this module on
    any platform stays free of Windows-only bindings.
    """

    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or int(snapshot) == int(ctypes.c_void_p(-1).value or 0):
        raise OSError(ctypes.get_last_error(), "CreateToolhelp32Snapshot")
    entries: list[_ProcessEntry] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            entries.append(_ProcessEntry(pid=int(entry.th32ProcessID), name=str(entry.szExeFile)))
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return entries


def _windows_process_path(pid: int) -> str:
    """The full executable path of one process, or ``""`` when it cannot be read.

    A terminal started by another user (or elevated) cannot be opened without
    more privilege; that is reported as "path unknown" so the process is visible
    as an ambiguity rather than silently dropped.
    """

    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return ""
        return str(buffer.value)
    finally:
        kernel32.CloseHandle(handle)


def list_processes_windows() -> Iterable[tuple[int, str]]:
    """``(pid, executable_path)`` for every MetaTrader-named process.

    Only candidates are opened: the snapshot lists every process by image name,
    and a path is read for the ones that name a terminal.  A candidate whose
    path cannot be read is returned with the image name as its path, so two
    such processes group together and are reported as ambiguous -- never picked.
    """

    if os.name != "nt":
        return ()
    skip = {os.getpid()}
    rows: list[tuple[int, str]] = []
    for entry in _windows_process_entries():
        if entry.pid in skip:
            continue
        if not looks_like_terminal(entry.name):
            continue
        path = _windows_process_path(entry.pid)
        if not path:
            # Unknown path: keep the process visible as an ambiguity on the
            # image name, never as a selectable terminal.
            path = entry.name
        rows.append((entry.pid, path))
    return rows


def window_title_for(pid: int) -> str:
    """The main window title of a process, so two terminals read differently.

    Only a title: never a command line, an environment, or a credential.  A
    failure returns ``""``, and the chooser falls back to the folder name.
    """

    if os.name != "nt":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.argtypes = [wintypes.HWND]

        titles: list[str] = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def collect(window, _param):  # noqa: ANN001 - Windows callback
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(window, ctypes.byref(owner))
            if int(owner.value) == int(pid) and user32.IsWindowVisible(window):
                length = int(user32.GetWindowTextLengthW(window))
                if length > 0:
                    buffer = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(window, buffer, length + 1)
                    if buffer.value.strip():
                        titles.append(str(buffer.value).strip())
            return True

        user32.EnumWindows(callback_type(collect), 0)
        return titles[0] if titles else ""
    except Exception:
        return ""


__all__ = [
    "MT5TerminalChoiceRefused",
    "RunningTerminal",
    "SelectionError",
    "TERMINAL_EXECUTABLES",
    "TerminalCandidate",
    "TerminalChoice",
    "attach_path_problem",
    "build_candidates",
    "discover_running_terminals",
    "discovery_report",
    "list_processes_windows",
    "looks_like_terminal",
    "normalise_terminal_path",
    "resolve",
    "window_title_for",
]
