"""The single-shot native API can complete after its caller's deadline."""

from threading import Thread
from types import SimpleNamespace

import pytest

from app.desktop_automation import macos_capture


def test_callback_on_another_thread_returns_the_requested_capture():
    received = []
    expected = object()

    def capture(rect, complete):
        received.append(rect)
        worker = Thread(target=complete, args=(expected, None))
        worker.start()
        worker.join()

    assert macos_capture._capture_image(capture, (0, 0, 120, 80)) is expected
    assert received == [(0, 0, 120, 80)]


def test_failed_native_callback_propagates_without_fallback():
    def capture(_rect, complete):
        complete(None, object())

    with pytest.raises(OSError, match="ScreenCaptureKit capture failed"):
        macos_capture._capture_image(capture, (0, 0, 120, 80))


def test_late_callback_drops_frame_after_timeout():
    import gc
    import weakref

    class Frame:
        pass

    callbacks = []
    with pytest.raises(TimeoutError):
        macos_capture._capture_image(
            lambda _rect, complete: callbacks.append(complete), (), timeout=0
        )
    frame = Frame()
    ref = weakref.ref(frame)
    callbacks[0](frame, None)
    del frame
    gc.collect()
    assert ref() is None


def test_older_framework_without_rect_selector_uses_existing_adapter(monkeypatch):
    def framework(name):
        assert name == "ScreenCaptureKit"
        return SimpleNamespace(SCScreenshotManager=object)

    monkeypatch.setattr(macos_capture.importlib, "import_module", framework)
    assert macos_capture.primary_image() is None
