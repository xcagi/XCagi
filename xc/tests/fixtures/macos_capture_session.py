"""Keep an authorized private-screen session active while macOS publishes its privacy indicator."""

import ctypes
import subprocess
import time
from pathlib import Path

import pytest


@pytest.fixture
def start_private_capture(tmp_path):
    from Foundation import NSDate, NSRunLoop

    source = Path(__file__).with_name("macos_private_capture.m")
    binary = tmp_path / "private-capture.dylib"
    subprocess.run(
        [
            "/usr/bin/xcrun",
            "clang",
            "-dynamiclib",
            "-fobjc-arc",
            "-fblocks",
            "-framework",
            "Foundation",
            "-framework",
            "CoreGraphics",
            "-framework",
            "CoreMedia",
            "-framework",
            "ScreenCaptureKit",
            str(source),
            "-o",
            str(binary),
        ],
        check=True,
        timeout=45,
    )
    native = ctypes.CDLL(str(binary))
    native.xc_capture_state.argtypes = []
    native.xc_capture_state.restype = ctypes.c_int
    native.xc_start_capture.argtypes = [ctypes.c_int]
    native.xc_start_capture.restype = None
    native.xc_stop_capture.argtypes = []
    native.xc_stop_capture.restype = None

    def wait_phase(pending):
        deadline = time.monotonic() + 12
        while native.xc_capture_state() == pending and time.monotonic() < deadline:
            NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.05))
        return native.xc_capture_state()

    def start(pid):
        native.xc_start_capture(pid)
        phase = wait_phase(1)
        assert phase == 2, f"private ScreenCaptureKit session did not start (status {phase})"

    try:
        yield start
    finally:
        native.xc_stop_capture()
        assert wait_phase(3) == 0, "private ScreenCaptureKit session did not stop"
