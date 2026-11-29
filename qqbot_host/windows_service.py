"""Minimal Windows SCM lifecycle boundary for the future QQBOT Host.

This module does not open CSD, provision keys, launch Workers, or create IPC.
"""
from __future__ import annotations

import ctypes
import os
import re
import threading
from typing import Callable, Protocol

DWORD = ctypes.c_uint32
BOOL = ctypes.c_int32
HANDLE = ctypes.c_void_p
LPVOID = ctypes.c_void_p
LPWSTR = ctypes.c_wchar_p
_CALLBACK = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)

SERVICE_WIN32_OWN_PROCESS = 0x10
SERVICE_STOPPED = 1
SERVICE_START_PENDING = 2
SERVICE_STOP_PENDING = 3
SERVICE_RUNNING = 4
SERVICE_ACCEPT_STOP = 1
SERVICE_ACCEPT_SHUTDOWN = 4
SERVICE_CONTROL_STOP = 1
SERVICE_CONTROL_INTERROGATE = 4
SERVICE_CONTROL_SHUTDOWN = 5
NO_ERROR = 0
ERROR_CALL_NOT_IMPLEMENTED = 120
ERROR_SERVICE_CANNOT_ACCEPT_CTRL = 1061
ERROR_SERVICE_SPECIFIC_ERROR = 1066
ERROR_GEN_FAILURE = 31
STOP_WAIT_HINT_MS = 20_000
SERVICE_SPECIFIC_FAILURE = 1
_SERVICE_NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,128}\Z")

class WindowsServiceError(RuntimeError):
    """Raised when SCM setup or service lifecycle reporting fails."""

class StopSignal(Protocol):
    """In-process thread-safe stop notification shared with the SCM callback."""
    def set(self) -> None: ...
    def wait(self, timeout: float | None = None) -> bool: ...

class _SERVICE_STATUS(ctypes.Structure):
    _fields_ = [
        ("dwServiceType", DWORD), ("dwCurrentState", DWORD),
        ("dwControlsAccepted", DWORD), ("dwWin32ExitCode", DWORD),
        ("dwServiceSpecificExitCode", DWORD), ("dwCheckPoint", DWORD),
        ("dwWaitHint", DWORD),
    ]

_HANDLER_CALLBACK = _CALLBACK(DWORD, DWORD, DWORD, LPVOID, LPVOID)
_SERVICE_MAIN_CALLBACK = _CALLBACK(None, DWORD, ctypes.POINTER(LPWSTR))

class _SERVICE_TABLE_ENTRY(ctypes.Structure):
    _fields_ = [("lpServiceName", LPWSTR), ("lpServiceProc", _SERVICE_MAIN_CALLBACK)]

class _WindowsScmApi:
    """Thin native API wrapper, isolated behind a fakeable boundary."""

    def __init__(self) -> None:
        if os.name != "nt":
            raise OSError("Windows Service Control Manager is available only on Windows")
        advapi = ctypes.WinDLL("Advapi32", use_last_error=True)
        self._start = advapi.StartServiceCtrlDispatcherW
        self._start.argtypes = [ctypes.POINTER(_SERVICE_TABLE_ENTRY)]
        self._start.restype = BOOL
        self._register = advapi.RegisterServiceCtrlHandlerExW
        self._register.argtypes = [LPWSTR, _HANDLER_CALLBACK, LPVOID]
        self._register.restype = HANDLE
        self._set_status = advapi.SetServiceStatus
        self._set_status.argtypes = [HANDLE, ctypes.POINTER(_SERVICE_STATUS)]
        self._set_status.restype = BOOL

    @staticmethod
    def last_error(message: str) -> OSError:
        return ctypes.WinError(ctypes.get_last_error(), message)

    def create_stop_signal(self) -> StopSignal:
        # The SCM callback and service body execute in this Python process.
        # A threading.Event avoids a native handle and its failure/cleanup paths.
        return threading.Event()

    def register_handler(self, name: str, callback: _HANDLER_CALLBACK) -> int:
        handle = self._register(name, callback, None)
        if not handle:
            raise self.last_error("RegisterServiceCtrlHandlerExW failed")
        return handle

    def set_service_status(self, handle: int, status: _SERVICE_STATUS) -> bool:
        return bool(self._set_status(handle, ctypes.byref(status)))

    def start_dispatcher(self, table: ctypes.Array) -> bool:
        return bool(self._start(table))


def run_windows_service(
    service_name: str,
    service_body: Callable[[StopSignal, Callable[[], None]], None],
    *,
    api: object | None = None,
) -> int:
    """Run one own-process service.

    service_body initializes all required resources, calls mark_running only
    when ready, then waits on StopSignal and closes acquired resources before
    returning. api is an internal fake-API test seam; production omits it.
    """
    if not isinstance(service_name, str) or not _SERVICE_NAME_RE.fullmatch(service_name):
        raise ValueError("service_name must be a valid 1-128 character SCM identifier")
    if not callable(service_body):
        raise TypeError("service_body must be callable")
    if api is None:
        api = _WindowsScmApi()

    signal = api.create_stop_signal()
    status_handle = None
    status = _SERVICE_STATUS()
    status.dwServiceType = SERVICE_WIN32_OWN_PROCESS
    # SCM has already placed the service in START_PENDING before ServiceMain.
    # Keep the interrogation snapshot valid even if our first status publish fails.
    status.dwCurrentState = SERVICE_START_PENDING
    lock = threading.RLock()
    state = SERVICE_START_PENDING
    running_marked = False
    stop_requested = False
    callback_errors: list[BaseException] = []

    def publish(new_state: int, *, controls: int = 0, win32_exit: int = 0,
                service_exit: int = 0, checkpoint: int = 0, wait_hint: int = 0) -> None:
        nonlocal state
        if status_handle is None:
            raise WindowsServiceError("service status handle is not registered")
        with lock:
            candidate = _SERVICE_STATUS()
            candidate.dwServiceType = SERVICE_WIN32_OWN_PROCESS
            candidate.dwCurrentState = new_state
            candidate.dwControlsAccepted = controls
            candidate.dwWin32ExitCode = win32_exit
            candidate.dwServiceSpecificExitCode = service_exit
            candidate.dwCheckPoint = checkpoint
            candidate.dwWaitHint = wait_hint
            if not api.set_service_status(status_handle, candidate):
                raise api.last_error("SetServiceStatus failed")
            # Publish our in-memory state only after SCM accepted the update.
            status.dwServiceType = candidate.dwServiceType
            status.dwCurrentState = candidate.dwCurrentState
            status.dwControlsAccepted = candidate.dwControlsAccepted
            status.dwWin32ExitCode = candidate.dwWin32ExitCode
            status.dwServiceSpecificExitCode = candidate.dwServiceSpecificExitCode
            status.dwCheckPoint = candidate.dwCheckPoint
            status.dwWaitHint = candidate.dwWaitHint
            state = new_state

    def mark_running() -> None:
        nonlocal running_marked
        with lock:
            if running_marked or state != SERVICE_START_PENDING or stop_requested:
                raise WindowsServiceError("invalid transition to SERVICE_RUNNING")
            publish(SERVICE_RUNNING, controls=SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN)
            running_marked = True

    def handler(control: int, event_type: int, event_data: int, context: int) -> int:
        nonlocal stop_requested
        del event_type, event_data, context
        # Keep callback error recording under the lifecycle lock as well. A
        # woken service body must not publish STOPPED before a failed
        # STOP_PENDING update has been recorded.
        with lock:
            try:
                if control == SERVICE_CONTROL_INTERROGATE:
                    if status_handle is not None and not api.set_service_status(status_handle, status):
                        return ERROR_GEN_FAILURE
                    return NO_ERROR
                if control not in (SERVICE_CONTROL_STOP, SERVICE_CONTROL_SHUTDOWN):
                    return ERROR_CALL_NOT_IMPLEMENTED
                if state == SERVICE_STOP_PENDING or stop_requested:
                    return NO_ERROR
                if state != SERVICE_RUNNING:
                    return ERROR_SERVICE_CANNOT_ACCEPT_CTRL
                # The body may wake immediately; the lock ensures it cannot
                # inspect lifecycle flags or publish STOPPED until this
                # callback has completed the STOP_PENDING transition.
                signal.set()
                stop_requested = True
                publish(SERVICE_STOP_PENDING, checkpoint=1, wait_hint=STOP_WAIT_HINT_MS)
                return NO_ERROR
            except BaseException as exc:
                callback_errors.append(exc)
                return ERROR_GEN_FAILURE

    handler_callback = _HANDLER_CALLBACK(handler)

    def service_main(argc: int, argv: object) -> None:
        del argc, argv
        nonlocal status_handle
        try:
            status_handle = api.register_handler(service_name, handler_callback)
            publish(SERVICE_START_PENDING, checkpoint=1, wait_hint=STOP_WAIT_HINT_MS)
            service_body(signal, mark_running)
            # The STOP callback sets the signal before it finishes publishing
            # stop_requested and SERVICE_STOP_PENDING. Reacquire the same lock
            # before inspecting lifecycle flags so a woken body cannot observe
            # the intermediate state and report a false unexpected exit.
            with lock:
                if not running_marked:
                    raise WindowsServiceError("service_body returned before marking the service RUNNING")
                if not stop_requested:
                    raise WindowsServiceError(
                        "service_body returned without a STOP or SHUTDOWN request"
                    )
        except BaseException as exc:
            callback_errors.append(exc)
        finally:
            try:
                if status_handle is not None:
                    # Read callback failures and publish the terminal state
                    # atomically with respect to SCM callback execution.
                    with lock:
                        failed = bool(callback_errors)
                        publish(
                            SERVICE_STOPPED,
                            win32_exit=ERROR_SERVICE_SPECIFIC_ERROR if failed else NO_ERROR,
                            service_exit=SERVICE_SPECIFIC_FAILURE if failed else 0,
                        )
            except BaseException as exc:
                callback_errors.append(exc)

    service_main_callback = _SERVICE_MAIN_CALLBACK(service_main)
    table = (_SERVICE_TABLE_ENTRY * 2)()
    table[0].lpServiceName = service_name
    table[0].lpServiceProc = service_main_callback
    table[1].lpServiceName = None
    table[1].lpServiceProc = _SERVICE_MAIN_CALLBACK()

    if not api.start_dispatcher(table):
        raise api.last_error("StartServiceCtrlDispatcherW failed")

    if callback_errors:
        raise WindowsServiceError("Windows service lifecycle failed") from callback_errors[0]
    return 0
