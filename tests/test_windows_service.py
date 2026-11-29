from __future__ import annotations

import threading
import unittest

from qqbot_host.windows_service import (
    ERROR_CALL_NOT_IMPLEMENTED,
    ERROR_SERVICE_CANNOT_ACCEPT_CTRL,
    SERVICE_CONTROL_INTERROGATE,
    SERVICE_CONTROL_STOP,
    SERVICE_RUNNING,
    SERVICE_START_PENDING,
    SERVICE_STOPPED,
    SERVICE_STOP_PENDING,
    WindowsServiceError,
    run_windows_service,
)

class FakeSignal:
    def __init__(self):
        self.event = threading.Event()
        self.closed = False
    def set(self):
        self.event.set()
    def wait(self, timeout=None):
        return self.event.wait(timeout)
    def close(self):
        self.closed = True

class FakeApi:
    def __init__(self):
        self.signal = FakeSignal()
        self.handler = None
        self.statuses = []
        self.dispatch_called = False
        self.status_handle = object()
    def create_stop_signal(self):
        return self.signal
    def register_handler(self, service_name, callback):
        self.handler = callback
        return self.status_handle
    def set_service_status(self, handle, status):
        self.statuses.append((
            status.dwCurrentState, status.dwControlsAccepted,
            status.dwWin32ExitCode, status.dwServiceSpecificExitCode,
            status.dwCheckPoint, status.dwWaitHint,
        ))
        return True
    def start_dispatcher(self, table):
        self.dispatch_called = True
        table[0].lpServiceProc(0, None)
        return True
    def last_error(self, message):
        return OSError(message)

class WindowsServiceLifecycleTests(unittest.TestCase):
    def test_normal_start_stop_reports_ordered_status_and_closes_signal(self):
        api = FakeApi()
        def body(signal, mark_running):
            mark_running()
            self.assertEqual(api.handler(SERVICE_CONTROL_STOP, 0, None, None), 0)
            self.assertTrue(signal.wait(0))
        self.assertEqual(run_windows_service("QQBOTHost", body, api=api), 0)
        self.assertEqual(
            [item[0] for item in api.statuses],
            [SERVICE_START_PENDING, SERVICE_RUNNING, SERVICE_STOP_PENDING, SERVICE_STOPPED],
        )
        self.assertTrue(api.signal.closed)
        self.assertTrue(api.dispatch_called)

    def test_stop_before_running_and_unknown_control_are_rejected(self):
        api = FakeApi()
        def body(signal, mark_running):
            self.assertEqual(api.handler(SERVICE_CONTROL_STOP, 0, None, None), ERROR_SERVICE_CANNOT_ACCEPT_CTRL)
            self.assertEqual(api.handler(0x77, 0, None, None), ERROR_CALL_NOT_IMPLEMENTED)
            mark_running()
            api.handler(SERVICE_CONTROL_STOP, 0, None, None)
            signal.wait(0)
        run_windows_service("QQBOTHost", body, api=api)

    def test_return_before_running_fails_closed(self):
        api = FakeApi()
        with self.assertRaises(WindowsServiceError):
            run_windows_service("QQBOTHost", lambda signal, mark_running: None, api=api)
        self.assertEqual(api.statuses[-1][0], SERVICE_STOPPED)
        self.assertNotEqual(api.statuses[-1][2], 0)
        self.assertTrue(api.signal.closed)

    def test_running_body_cannot_return_without_stop_request(self):
        api = FakeApi()
        def body(signal, mark_running):
            mark_running()
        with self.assertRaises(WindowsServiceError):
            run_windows_service("QQBOTHost", body, api=api)
        self.assertEqual(api.statuses[-1][0], SERVICE_STOPPED)
        self.assertNotEqual(api.statuses[-1][2], 0)
        self.assertTrue(api.signal.closed)

    def test_service_body_exception_reports_service_specific_failure(self):
        api = FakeApi()
        def body(signal, mark_running):
            mark_running()
            raise RuntimeError("simulated failure")
        with self.assertRaises(WindowsServiceError):
            run_windows_service("QQBOTHost", body, api=api)
        self.assertEqual(api.statuses[-1][0], SERVICE_STOPPED)
        self.assertNotEqual(api.statuses[-1][2], 0)
        self.assertNotEqual(api.statuses[-1][3], 0)

    def test_interrogate_republishes_current_status(self):
        api = FakeApi()
        def body(signal, mark_running):
            mark_running()
            before = len(api.statuses)
            self.assertEqual(api.handler(SERVICE_CONTROL_INTERROGATE, 0, None, None), 0)
            self.assertEqual(len(api.statuses), before + 1)
            api.handler(SERVICE_CONTROL_STOP, 0, None, None)
        run_windows_service("QQBOTHost", body, api=api)

    def test_invalid_inputs_are_rejected_before_dispatch(self):
        api = FakeApi()
        with self.assertRaises(ValueError):
            run_windows_service("bad service name", lambda signal, mark_running: None, api=api)
        with self.assertRaises(TypeError):
            run_windows_service("QQBOTHost", None, api=api)
        self.assertFalse(api.dispatch_called)

if __name__ == "__main__":
    unittest.main()
