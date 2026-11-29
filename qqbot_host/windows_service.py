"""Minimal Windows SCM lifecycle boundary for the future QQBOT Host.

This module does not open CSD, provision keys, launch Workers, or create IPC.
"""
from __future__ import annotations

import ctypes
import math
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
INFINITE = 0xFFFFFFFF
STOP_WAIT_HINT_MS = 20_000
SERVICE_SPECIFIC_FAILURE = 1
_SERVICE_NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,128}\Z")

class WindowsServiceError(RuntimeError):
    """Raised when SCM setup or service lifecycle reporting fails."""

class StopSignal(Protocol):
    def set(self) -> None: ...
    def wait(self, timeout: float | None = None) -> bool: ...
    def close(self) -> None: ...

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

class _NativeStopSignal:
    def __init__(self, api: "_WindowsScmApi", handle: int) -> None:
        if not handle:
            raise WindowsServiceError("CreateEventW returned a null handle")
        self._api, self._handle = api, handle

    def set(self) -> None:
        if not self._handle or not self._api.set_event(self._handle):
            raise self._api.last_error("SetEvent failed")

    def wait(self, timeout: float | None = None) -> bool:
        if not self._handle:
            raise WindowsServiceError("stop event is already closed")
        if timeout is None:
            timeout_ms = INFINITE
        else:
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout < 0:
                raise ValueError("timeout must be a non-negative number or None")
            if isinstance(timeout, float) and not math.isfinite(timeout):
                raise ValueError("timeout must be finite")
            timeout_ms = (
                INFINITE - 1
                if timeout >= (INFINITE - 1) / 1000
                else int(timeout * 1000)
            )
        result = self._api.wait_for_single_object(self._handle, timeout_ms)
        if result == 0:
            return True
        if result == 0x102:
            return False
        if result == 0xFFFFFFFF:
            raise self._api.last_error("WaitForSingleObject failed")
        raise WindowsServiceError(f"unexpected wait status: 0x{result:08X}")

    def close(self) -> None:
        if self._handle:
            handle = self._handle
            if not self._api.close_handle(handle):
                raise self._api.last_error("CloseHandle failed for stop event")
            self._handle = None

class _WindowsScmApi:
    """Thin native API wrapper, isolated behind a fakeable boundary."""

    def __init__(self) -> None:
        if os.name != "nt":
            raise OSError("Windows Service Control Manager is available only on Windows")
        advapi = ctypes.WinDLL("Advapi32", use_last_error=True)
        kernel = ctypes.WinDLL("Kernel32", use_last_error=True)
        self._start = advapi.StartServiceCtrlDispatcherW
        self._start.argtypes = [ctypes.POINTER(_SERVICE_TABLE_ENTRY)]
        self._start.restype = BOOL
        self._register = advapi.RegisterServiceCtrlHandlerExW
        self._register.argtypes = [LPWSTR, _HANDLER_CALLBACK, LPVOID]
        self._register.restype = HANDLE
        self._set_status = advapi.SetServiceStatus
        self._set_status.argtypes = [HANDLE, ctypes.POINTER(_SERVICE_STATUS)]
        self._set_status.restype = BOOL
        self._create_event = kernel.CreateEventW
        self._create_event.argtypes = [LPVOID, BOOL, BOOL, LPWSTR]
        self._create_event.restype = HANDLE
        self._set_event = kernel.SetEvent
        self._set_event.argtypes = [HANDLE]
        self._set_event.restype = BOOL
        self._wait = kernel.WaitForSingleObject
        self._wait.argtypes = [HANDLE, DWORD]
        self._wait.restype = DWORD
        self._close = kernel.CloseHandle
        self._close.argtypes = [HANDLE]
        self._close.restype = BOOL

    @staticmethod
    def last_error(message: str) -> OSError:
        return ctypes.WinError(ctypes.get_last_error(), message)

    def create_stop_signal(self) -> _NativeStopSignal:
        handle = self._create_event(None, True, False, None)
        if not handle:
            raise self.last_error("CreateEventW failed")
        return _NativeStopSignal(self, handle)

    def set_event(self, handle: int) -> bool:
        return bool(self._set_event(handle))

    def wait_for_single_object(self, handle: int, timeout_ms: int) -> int:
        return int(self._wait(handle, timeout_ms))

    def close_handle(self, handle: int) -> bool:
        return bool(self._close(handle))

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
        try:
            if control == SERVICE_CONTROL_INTERROGATE:
                with lock:
                    if status_handle is not None and not api.set_service_status(status_handle, status):
                        return ERROR_GEN_FAILURE
                return NO_ERROR
            if control not in (SERVICE_CONTROL_STOP, SERVICE_CONTROL_SHUTDOWN):
                return ERROR_CALL_NOT_IMPLEMENTED
            with lock:
                if state == SERVICE_STOP_PENDING or stop_requested:
                    return NO_ERROR
                if state != SERVICE_RUNNING:
                    return ERROR_SERVICE_CANNOT_ACCEPT_CTRL
                # The body may wake immediately; the lock ensures STOP_PENDING
                # is published before its final STOPPED status can be reported.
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
                signal.close()
            except BaseException as exc:
                callback_errors.append(exc)
            try:
                if status_handle is not None:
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

    try:
        if not api.start_dispatcher(table):
            raise api.last_error("StartServiceCtrlDispatcherW failed")
    except BaseException as primary_error:
        # Preserve the dispatcher failure if cleanup also fails; chain the
        # cleanup error as its cause instead of masking the original failure.
        try:
            signal.close()
        except BaseException as cleanup_error:
            raise primary_error from cleanup_error
        raise
    else:
        # Idempotent for the native signal; also covers SCM never calling main.
        try:
            signal.close()
        except BaseException:
            if not callback_errors:
                raise

    if callback_errors:
        raise WindowsServiceError("Windows service lifecycle failed") from callback_errors[0]
    return 0
