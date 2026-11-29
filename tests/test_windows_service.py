from __future__ import annotations

import threading
import unittest

from qqbot_host.windows_service import (
    ERROR_CALL_NOT_IMPLEMENTED,
    ERROR_GEN_FAILURE,
    ERROR_SERVICE_CANNOT_ACCEPT_CTRL,
    SERVICE_CONTROL_INTERROGATE,
    SERVICE_CONTROL_STOP,
    SERVICE_RUNNING,
    SERVICE_START_PENDING,
    SERVICE_STOPPED,
    SERVICE_STOP_PENDING,
    INFINITE,
    _NativeStopSignal,
    WindowsServiceError,
    run_windows_service,
)

class FakeSignal:
    def __init__(self, *, close_error=None):
        self.event = threading.Event()
        self.closed = False
        self.set_calls = 0
        self.close_error = close_error
        self.set_error = None
    def set(self):
        self.set_calls += 1
        if self.set_error is not None:
            raise self.set_error
        self.event.set()
    def wait(self, timeout=None):
        return self.event.wait(timeout)
    def close(self):
        if self.close_error is not None:
            raise self.close_error
        self.closed = True

class FakeApi:
    def __init__(self):
        self.signal = FakeSignal()
        self.handler = None
        self.statuses = []
        self.dispatch_called = False
        self.status_handle = object()
        self.fail_create_signal = False
        self.fail_register = False
        self.fail_status_calls = set()
        self.status_call_count = 0
        self.dispatch_result = True
        self.call_service_main = True
    def create_stop_signal(self):
        if self.fail_create_signal:
            raise OSError("CreateEventW failed")
        return self.signal
    def register_handler(self, service_name, callback):
        if self.fail_register:
            raise OSError("RegisterServiceCtrlHandlerExW failed")
        self.handler = callback
        return self.status_handle
    def set_service_status(self, handle, status):
        self.status_call_count += 1
        if self.status_call_count in self.fail_status_calls:
            return False
        self.statuses.append((
            status.dwCurrentState, status.dwControlsAccepted,
            status.dwWin32ExitCode, status.dwServiceSpecificExitCode,
            status.dwCheckPoint, status.dwWaitHint,
        ))
        return True
    def start_dispatcher(self, table):
        self.dispatch_called = True
        if self.call_service_main:
            table[0].lpServiceProc(0, None)
        return self.dispatch_result
    def last_error(self, message):
        return OSError(message)

class FakeWaitApi:
    def __init__(self):
        self.timeout_ms = None
        self.closed = []
    def wait_for_single_object(self, handle, timeout_ms):
        self.timeout_ms = timeout_ms
        return 0x102
    def close_handle(self, handle):
        self.closed.append(handle)
        return True
    def last_error(self, message):
        return OSError(message)


class WindowsServiceWaitTimeoutTests(unittest.TestCase):
    def test_large_integer_timeout_is_clamped_without_float_overflow(self):
        api = FakeWaitApi()
        signal = _NativeStopSignal(api, 123)
        self.assertFalse(signal.wait(10 ** 1000))
        self.assertEqual(api.timeout_ms, INFINITE - 1)

    def test_close_failure_keeps_handle_for_a_retry(self):
        class RetryCloseApi(FakeWaitApi):
            def __init__(self):
                super().__init__()
                self.attempts = 0
            def close_handle(self, handle):
                self.attempts += 1
                self.closed.append(handle)
                return self.attempts > 1
        api = RetryCloseApi()
        signal = _NativeStopSignal(api, 123)
        with self.assertRaises(OSError):
            signal.close()
        signal.close()
        self.assertEqual(api.closed, [123, 123])
        self.assertEqual(api.attempts, 2)

    def test_non_finite_float_timeouts_are_rejected(self):
        api = FakeWaitApi()
        signal = _NativeStopSignal(api, 123)
        for timeout in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    signal.wait(timeout)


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

    def test_service_failure_is_not_masked_by_signal_close_failure(self):
        api = FakeApi()
        api.signal.close_error = OSError("CloseHandle failed")
        def body(signal, mark_running):
            mark_running()
            raise RuntimeError("service body failed")
        with self.assertRaises(WindowsServiceError) as caught:
            run_windows_service("QQBOTHost", body, api=api)
        self.assertEqual(str(caught.exception.__cause__), "service body failed")
        self.assertEqual(api.statuses[-1][0], SERVICE_STOPPED)
        self.assertNotEqual(api.statuses[-1][2], 0)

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

    def test_create_event_failure_prevents_dispatch(self):
        api = FakeApi()
        api.fail_create_signal = True
        with self.assertRaisesRegex(OSError, "CreateEventW failed"):
            run_windows_service("QQBOTHost", lambda signal, mark_running: None, api=api)
        self.assertFalse(api.dispatch_called)

    def test_handler_registration_failure_closes_event(self):
        api = FakeApi()
        api.fail_register = True
        with self.assertRaises(WindowsServiceError):
            run_windows_service("QQBOTHost", lambda signal, mark_running: None, api=api)
        self.assertTrue(api.signal.closed)
        self.assertEqual(api.statuses, [])

    def test_failed_running_status_does_not_replace_last_confirmed_status(self):
        api = FakeApi()
        api.fail_status_calls = {2}
        def body(signal, mark_running):
            with self.assertRaises(OSError):
                mark_running()
            self.assertEqual(
                api.handler(SERVICE_CONTROL_INTERROGATE, 0, None, None), 0
            )
            self.assertEqual(api.statuses[-1][0], SERVICE_START_PENDING)
            self.assertEqual(
                api.handler(SERVICE_CONTROL_STOP, 0, None, None),
                ERROR_SERVICE_CANNOT_ACCEPT_CTRL,
            )
        with self.assertRaises(WindowsServiceError):
            run_windows_service("QQBOTHost", body, api=api)
        self.assertEqual(api.statuses[-1][0], SERVICE_STOPPED)
        self.assertNotEqual(api.statuses[-1][2], 0)

    def test_dispatcher_failure_is_not_masked_by_close_failure(self):
        api = FakeApi()
        api.dispatch_result = False
        api.call_service_main = False
        api.signal.close_error = OSError("CloseHandle failed")
        with self.assertRaisesRegex(OSError, "StartServiceCtrlDispatcherW failed") as caught:
            run_windows_service("QQBOTHost", lambda signal, mark_running: None, api=api)
        self.assertIsInstance(caught.exception.__cause__, OSError)
        self.assertIn("CloseHandle failed", str(caught.exception.__cause__))

    def test_stop_signal_failure_returns_control_error_and_fails_closed(self):
        api = FakeApi()
        api.signal.set_error = OSError("SetEvent failed")
        def body(signal, mark_running):
            mark_running()
            self.assertEqual(
                api.handler(SERVICE_CONTROL_STOP, 0, None, None), ERROR_GEN_FAILURE
            )
        with self.assertRaises(WindowsServiceError):
            run_windows_service("QQBOTHost", body, api=api)
        self.assertEqual(api.statuses[-1][0], SERVICE_STOPPED)
        self.assertNotEqual(api.statuses[-1][2], 0)

    def test_stop_pending_publish_failure_reports_service_failure(self):
        api = FakeApi()
        api.fail_status_calls = {3}
        def body(signal, mark_running):
            mark_running()
            self.assertEqual(
                api.handler(SERVICE_CONTROL_STOP, 0, None, None), ERROR_GEN_FAILURE
            )
            self.assertTrue(signal.wait(0))
        with self.assertRaises(WindowsServiceError):
            run_windows_service("QQBOTHost", body, api=api)
        self.assertEqual(
            [item[0] for item in api.statuses],
            [SERVICE_START_PENDING, SERVICE_RUNNING, SERVICE_STOPPED],
        )
        self.assertNotEqual(api.statuses[-1][2], 0)

    def test_repeated_stop_is_idempotent(self):
        api = FakeApi()
        def body(signal, mark_running):
            mark_running()
            self.assertEqual(api.handler(SERVICE_CONTROL_STOP, 0, None, None), 0)
            self.assertEqual(api.handler(SERVICE_CONTROL_STOP, 0, None, None), 0)
            self.assertEqual(signal.set_calls, 1)
        run_windows_service("QQBOTHost", body, api=api)
        self.assertEqual(
            sum(1 for item in api.statuses if item[0] == SERVICE_STOP_PENDING), 1
        )

    def test_invalid_inputs_are_rejected_before_dispatch(self):
        api = FakeApi()
        with self.assertRaises(ValueError):
            run_windows_service("bad service name", lambda signal, mark_running: None, api=api)
        with self.assertRaises(TypeError):
            run_windows_service("QQBOTHost", None, api=api)
        self.assertFalse(api.dispatch_called)

if __name__ == "__main__":
    unittest.main()
