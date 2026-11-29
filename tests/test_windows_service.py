from __future__ import annotations

import threading
import unittest
from unittest.mock import patch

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
    WindowsServiceError,
    run_windows_service,
)


class FakeApi:
    def __init__(self):
        self.signal = threading.Event()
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
            raise OSError("stop signal creation failed")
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
            status.dwCurrentState,
            status.dwControlsAccepted,
            status.dwWin32ExitCode,
            status.dwServiceSpecificExitCode,
            status.dwCheckPoint,
            status.dwWaitHint,
        ))
        return True

    def start_dispatcher(self, table):
        self.dispatch_called = True
        if self.call_service_main:
            table[0].lpServiceProc(0, None)
        return self.dispatch_result

    def last_error(self, message):
        return OSError(message)


class WindowsServiceLifecycleTests(unittest.TestCase):
    def test_normal_start_stop_reports_ordered_status(self):
        api = FakeApi()

        def body(signal, mark_running):
            mark_running()
            self.assertEqual(api.handler(SERVICE_CONTROL_STOP, 0, None, None), 0)
            self.assertTrue(signal.wait(0))

        self.assertEqual(run_windows_service("QQBOTHost", body, api=api), 0)
        self.assertEqual(
            [item[0] for item in api.statuses],
            [
                SERVICE_START_PENDING,
                SERVICE_RUNNING,
                SERVICE_STOP_PENDING,
                SERVICE_STOPPED,
            ],
        )
        self.assertTrue(api.signal.is_set())
        self.assertTrue(api.dispatch_called)

    def test_stop_before_running_and_unknown_control_are_rejected(self):
        api = FakeApi()

        def body(signal, mark_running):
            self.assertEqual(
                api.handler(SERVICE_CONTROL_STOP, 0, None, None),
                ERROR_SERVICE_CANNOT_ACCEPT_CTRL,
            )
            self.assertEqual(
                api.handler(0x77, 0, None, None),
                ERROR_CALL_NOT_IMPLEMENTED,
            )
            mark_running()
            api.handler(SERVICE_CONTROL_STOP, 0, None, None)
            self.assertTrue(signal.wait(0))

        run_windows_service("QQBOTHost", body, api=api)

    def test_return_before_running_fails_closed(self):
        api = FakeApi()
        with self.assertRaises(WindowsServiceError):
            run_windows_service(
                "QQBOTHost", lambda signal, mark_running: None, api=api
            )
        self.assertEqual(api.statuses[-1][0], SERVICE_STOPPED)
        self.assertNotEqual(api.statuses[-1][2], 0)

    def test_running_body_cannot_return_without_stop_request(self):
        api = FakeApi()

        def body(signal, mark_running):
            mark_running()

        with self.assertRaises(WindowsServiceError):
            run_windows_service("QQBOTHost", body, api=api)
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
            self.assertEqual(
                api.handler(SERVICE_CONTROL_INTERROGATE, 0, None, None), 0
            )
            self.assertEqual(len(api.statuses), before + 1)
            api.handler(SERVICE_CONTROL_STOP, 0, None, None)

        run_windows_service("QQBOTHost", body, api=api)

    def test_stop_signal_creation_failure_prevents_dispatch(self):
        api = FakeApi()
        api.fail_create_signal = True
        with self.assertRaisesRegex(OSError, "stop signal creation failed"):
            run_windows_service(
                "QQBOTHost", lambda signal, mark_running: None, api=api
            )
        self.assertFalse(api.dispatch_called)

    def test_handler_registration_failure_is_reported(self):
        api = FakeApi()
        api.fail_register = True
        with self.assertRaises(WindowsServiceError):
            run_windows_service(
                "QQBOTHost", lambda signal, mark_running: None, api=api
            )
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

    def test_stop_pending_publish_failure_reports_service_failure(self):
        api = FakeApi()
        api.fail_status_calls = {3}

        def body(signal, mark_running):
            mark_running()
            self.assertEqual(
                api.handler(SERVICE_CONTROL_STOP, 0, None, None),
                ERROR_GEN_FAILURE,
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
            self.assertTrue(signal.is_set())

        run_windows_service("QQBOTHost", body, api=api)
        self.assertEqual(
            sum(1 for item in api.statuses if item[0] == SERVICE_STOP_PENDING),
            1,
        )

    def test_threading_event_wakes_waiter_from_control_callback(self):
        api = FakeApi()

        def body(signal, mark_running):
            mark_running()
            woke = []
            waiter = threading.Thread(
                target=lambda: woke.append(signal.wait(2))
            )
            waiter.start()
            self.assertEqual(
                api.handler(SERVICE_CONTROL_STOP, 0, None, None), 0
            )
            waiter.join(2)
            self.assertFalse(waiter.is_alive())
            self.assertEqual(woke, [True])

        run_windows_service("QQBOTHost", body, api=api)

    def test_woken_body_waits_for_stop_callback_state_publication(self):
        api = FakeApi()
        body_returned = threading.Event()
        main_lock_attempted = threading.Event()
        callback_threads = []
        real_rlock = threading.RLock
        main_thread_id = threading.get_ident()

        class TrackingLock:
            def __init__(self):
                self._inner = real_rlock()

            def __enter__(self):
                if (
                    threading.get_ident() == main_thread_id
                    and body_returned.is_set()
                ):
                    main_lock_attempted.set()
                self._inner.acquire()
                return self

            def __exit__(self, exc_type, exc, traceback):
                self._inner.release()

        class PausingSignal:
            def set(self):
                api.signal.set()
                if not body_returned.wait(2):
                    raise AssertionError("service body was not woken")
                if not main_lock_attempted.wait(2):
                    raise AssertionError("service main did not reach lifecycle lock")

            def wait(self, timeout=None):
                return api.signal.wait(timeout)

        api.create_stop_signal = lambda: PausingSignal()

        def body(signal, mark_running):
            mark_running()
            callback = threading.Thread(
                target=lambda: api.handler(SERVICE_CONTROL_STOP, 0, None, None)
            )
            callback_threads.append(callback)
            callback.start()
            self.assertTrue(signal.wait(2))
            body_returned.set()

        with patch("qqbot_host.windows_service.threading.RLock", TrackingLock):
            self.assertEqual(run_windows_service("QQBOTHost", body, api=api), 0)

        callback_threads[0].join(2)
        self.assertFalse(callback_threads[0].is_alive())
        self.assertEqual(
            [item[0] for item in api.statuses],
            [
                SERVICE_START_PENDING,
                SERVICE_RUNNING,
                SERVICE_STOP_PENDING,
                SERVICE_STOPPED,
            ],
        )

    def test_stop_pending_callback_failure_is_recorded_before_stopped_status(self):
        api = FakeApi()
        api.fail_status_calls = {3}
        callback_error_entered = threading.Event()
        release_callback_error = threading.Event()
        body_returned = threading.Event()
        main_lock_attempted = threading.Event()
        callback_threads = []
        release_threads = []
        release_observed = []
        real_rlock = threading.RLock
        main_thread_id = threading.get_ident()

        class TrackingLock:
            def __init__(self):
                self._inner = real_rlock()

            def __enter__(self):
                if (
                    threading.get_ident() == main_thread_id
                    and body_returned.is_set()
                ):
                    main_lock_attempted.set()
                self._inner.acquire()
                return self

            def __exit__(self, exc_type, exc, traceback):
                self._inner.release()

        def paused_last_error(message):
            if message == "SetServiceStatus failed":
                callback_error_entered.set()
                if not release_callback_error.wait(2):
                    raise AssertionError("callback error release timed out")
            return OSError(message)

        api.last_error = paused_last_error

        def body(signal, mark_running):
            mark_running()
            callback = threading.Thread(
                target=lambda: api.handler(SERVICE_CONTROL_STOP, 0, None, None)
            )
            callback_threads.append(callback)
            callback.start()
            self.assertTrue(signal.wait(2))
            self.assertTrue(callback_error_entered.wait(2))

            def release_error():
                release_observed.append(main_lock_attempted.wait(2))
                release_callback_error.set()

            releaser = threading.Thread(target=release_error)
            release_threads.append(releaser)
            releaser.start()
            # Return while the STOP callback is still handling its failed
            # STOP_PENDING report. The main thread must reach the shared lock
            # before the callback is allowed to record and release the error.
            body_returned.set()

        with patch("qqbot_host.windows_service.threading.RLock", TrackingLock):
            with self.assertRaises(WindowsServiceError):
                run_windows_service("QQBOTHost", body, api=api)

        for thread in callback_threads + release_threads:
            thread.join(2)
            self.assertFalse(thread.is_alive())
        self.assertEqual(release_observed, [True])
        self.assertEqual(
            [item[0] for item in api.statuses],
            [SERVICE_START_PENDING, SERVICE_RUNNING, SERVICE_STOPPED],
        )
        self.assertNotEqual(api.statuses[-1][2], 0)
        self.assertNotEqual(api.statuses[-1][3], 0)

    def test_dispatcher_failure_is_propagated(self):
        api = FakeApi()
        api.dispatch_result = False
        api.call_service_main = False
        with self.assertRaisesRegex(OSError, "StartServiceCtrlDispatcherW failed"):
            run_windows_service(
                "QQBOTHost", lambda signal, mark_running: None, api=api
            )

    def test_invalid_inputs_are_rejected_before_dispatch(self):
        api = FakeApi()
        with self.assertRaises(ValueError):
            run_windows_service(
                "bad service name", lambda signal, mark_running: None, api=api
            )
        with self.assertRaises(TypeError):
            run_windows_service("QQBOTHost", None, api=api)
        self.assertFalse(api.dispatch_called)


if __name__ == "__main__":
    unittest.main()
