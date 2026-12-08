"""Bounded, one-shot capture of the complete primary display on supported macOS."""

from __future__ import annotations

import importlib
import io
from concurrent.futures import Future
from typing import Any

from PIL import Image


def _capture_image(capture: Any, rect: Any, *, timeout: float = 5) -> Any:
    result: Future[Any] = Future()

    def completed(image: Any, error: Any) -> None:
        # A late native completion must not retain the image after a timed-out request.
        if result.set_running_or_notify_cancel():
            if error is not None or image is None:
                result.set_exception(OSError("ScreenCaptureKit capture failed"))
            else:
                result.set_result(image)

    capture(rect, completed)
    try:
        return result.result(timeout=timeout)
    except TimeoutError:
        result.cancel()
        raise


def primary_image() -> Image.Image | None:
    """Return None only when this OS or installation lacks the one-shot API."""
    try:
        kit = importlib.import_module("ScreenCaptureKit")
    except ImportError:
        return None
    manager = getattr(kit, "SCScreenshotManager", None)
    capture = getattr(manager, "captureImageInRect_completionHandler_", None)
    if capture is None:
        return None

    quartz = importlib.import_module("Quartz")
    foundation = importlib.import_module("Foundation")
    rect = quartz.CGDisplayBounds(quartz.CGMainDisplayID())
    image = _capture_image(capture, rect)
    width, height = quartz.CGImageGetWidth(image), quartz.CGImageGetHeight(image)
    if not (1 <= width <= 32768 and 1 <= height <= 32768 and width * height <= 40_000_000):
        raise ValueError("invalid primary display capture size")
    data = foundation.NSMutableData.data()
    destination = quartz.CGImageDestinationCreateWithData(data, "public.png", 1, None)
    if destination is None:
        raise OSError("ScreenCaptureKit image encoder unavailable")
    quartz.CGImageDestinationAddImage(destination, image, None)
    if not quartz.CGImageDestinationFinalize(destination):
        raise OSError("ScreenCaptureKit image encoding failed")
    with Image.open(io.BytesIO(bytes(data))) as png:
        return png.convert("RGB")
