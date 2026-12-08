"""One-shot native screenshot experiment; this stand-alone fixture starts no capture stream."""

import io
import threading

import pytest


def native_primary_screenshot():
    import Quartz
    from Foundation import NSMutableData
    from PIL import Image
    from ScreenCaptureKit import SCScreenshotManager

    if not Quartz.CGPreflightScreenCaptureAccess():
        raise PermissionError("Screen Recording is not granted")
    result = []
    completed = threading.Event()

    def captured(image, error):
        result.append((image, error))
        completed.set()

    rect = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
    SCScreenshotManager.captureImageInRect_completionHandler_(rect, captured)
    if not completed.wait(8):
        raise RuntimeError("one-shot ScreenCaptureKit callback timed out")
    image, error = result[0]
    if error is not None or image is None:
        raise RuntimeError(f"one-shot ScreenCaptureKit capture failed: {error.domain() if error else None} {error.code() if error else None}")
    data = NSMutableData.data()
    dest = Quartz.CGImageDestinationCreateWithData(data, "public.png", 1, None)
    Quartz.CGImageDestinationAddImage(dest, image, None)
    if not Quartz.CGImageDestinationFinalize(dest):
        raise RuntimeError("could not encode native capture")
    with Image.open(io.BytesIO(bytes(data))) as png:
        return png.convert("RGB")


@pytest.fixture
def start_private_capture(monkeypatch):
    import pyautogui

    monkeypatch.setattr(pyautogui, "screenshot", native_primary_screenshot)
    def check(_fixture_pid):
        image = native_primary_screenshot()
        assert image.width > 0 and image.height > 0

    return check
