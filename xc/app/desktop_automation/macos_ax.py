"""Public macOS Accessibility and Core Foundation bindings for one foreground scan."""

import ctypes as C
from contextlib import ExitStack, contextmanager
from functools import lru_cache

P = C.c_void_p
OUT = C.POINTER(P)
_INDEX = C.c_long
_ERROR = C.c_int32
_ABSENT = {-25205, -25212}  # kAXErrorAttributeUnsupported, kAXErrorNoValue
_UTF8 = 0x08000100


@lru_cache(maxsize=1)
def _frameworks():
    root = "/System/Library/Frameworks"
    ax = C.CDLL(f"{root}/ApplicationServices.framework/ApplicationServices")
    cf = C.CDLL(f"{root}/CoreFoundation.framework/CoreFoundation")
    # An undeclared ctypes return type would truncate native pointers.
    for lib, name, result, args in (
        (ax, "AXIsProcessTrusted", C.c_bool, []),
        (ax, "AXUIElementCreateApplication", P, [C.c_int32]),
        (ax, "AXUIElementCreateSystemWide", P, []),
        (
            ax,
            "AXUIElementCopyElementAtPosition",
            _ERROR,
            [P, C.c_float, C.c_float, OUT],
        ),
        (ax, "AXUIElementGetTypeID", C.c_ulong, []),
        (ax, "AXUIElementGetPid", _ERROR, [P, C.POINTER(C.c_int32)]),
        (ax, "AXUIElementSetMessagingTimeout", _ERROR, [P, C.c_float]),
        (ax, "AXUIElementCopyAttributeValue", _ERROR, [P, P, OUT]),
        (ax, "AXUIElementGetAttributeValueCount", _ERROR, [P, P, C.POINTER(_INDEX)]),
        (ax, "AXUIElementCopyAttributeValues", _ERROR, [P, P, _INDEX, _INDEX, OUT]),
        (ax, "AXUIElementPerformAction", _ERROR, [P, P]),
        (ax, "AXValueGetTypeID", C.c_ulong, []),
        (ax, "AXValueGetValue", C.c_bool, [P, C.c_uint32, P]),
        (cf, "CFRelease", None, [P]),
        (cf, "CFEqual", C.c_bool, [P, P]),
        (cf, "CFGetTypeID", C.c_ulong, [P]),
        (cf, "CFStringGetTypeID", C.c_ulong, []),
        (cf, "CFStringCreateWithCString", P, [P, C.c_char_p, C.c_uint32]),
        (cf, "CFStringGetCString", C.c_bool, [P, P, _INDEX, C.c_uint32]),
        (cf, "CFBooleanGetTypeID", C.c_ulong, []),
        (cf, "CFBooleanGetValue", C.c_bool, [P]),
        (cf, "CFArrayGetTypeID", C.c_ulong, []),
        (cf, "CFArrayGetCount", _INDEX, [P]),
        (cf, "CFArrayGetValueAtIndex", P, [P, _INDEX]),
    ):
        function = getattr(lib, name)
        function.argtypes, function.restype = args, result
    return ax, cf


class AXSession:
    def __init__(self, stack):
        self.ax, self.cf = _frameworks()
        self.stack = stack
        self.keys = {}

    def own(self, pointer):
        if not pointer:
            raise ValueError("missing Core Foundation object")
        self.stack.callback(self.cf.CFRelease, pointer)
        return pointer

    def key(self, name):
        if name not in self.keys:
            self.keys[name] = self.own(
                self.cf.CFStringCreateWithCString(None, name.encode("ascii"), _UTF8)
            )
        return self.keys[name]

    def attr(self, node, name):
        value = P()
        code = self.ax.AXUIElementCopyAttributeValue(node, self.key(name), C.byref(value))
        if code in _ABSENT:
            return None
        if code:
            raise ValueError("AX attribute unreadable")
        return self.own(value.value)

    def text(self, node, name):
        value = self.attr(node, name)
        if not value or self.cf.CFGetTypeID(value) != self.cf.CFStringGetTypeID():
            return ""
        buffer = C.create_string_buffer(1025)
        if not self.cf.CFStringGetCString(value, buffer, len(buffer), _UTF8):
            return ""
        # Reject truncated strings such as AX identifiers containing embedded NULs.
        compare = self.own(self.cf.CFStringCreateWithCString(None, buffer.value, _UTF8))
        return buffer.value.decode("utf-8") if self.cf.CFEqual(value, compare) else ""

    def enabled(self, node):
        value = self.attr(node, "AXEnabled")
        if value and self.cf.CFGetTypeID(value) == self.cf.CFBooleanGetTypeID():
            return bool(self.cf.CFBooleanGetValue(value))
        return None

    def pair(self, node, name, kind):
        value = self.attr(node, name)
        pair = (C.c_double * 2)()  # CGPoint and CGSize are two CGFloats on 64-bit macOS.
        if (
            value
            and self.cf.CFGetTypeID(value) == self.ax.AXValueGetTypeID()
            and self.ax.AXValueGetValue(value, kind, C.byref(pair))
        ):
            return tuple(pair)
        return None

    def checked_pid(self, node):
        if not node or self.cf.CFGetTypeID(node) != self.ax.AXUIElementGetTypeID():
            raise ValueError("invalid AX element")
        pid = C.c_int32()
        if self.ax.AXUIElementGetPid(node, C.byref(pid)):
            raise ValueError("AX element owner unavailable")
        if self.ax.AXUIElementSetMessagingTimeout(node, 0.2):
            raise ValueError("AX messaging timeout unavailable")
        return pid.value

    def children(self, node, limit):
        key = self.key("AXChildren")
        count = _INDEX()
        code = self.ax.AXUIElementGetAttributeValueCount(node, key, C.byref(count))
        if code in _ABSENT:
            return []
        if code or not 0 <= count.value <= limit:
            raise ValueError("AX children incomplete")
        if not count.value:
            return []
        array = P()
        if self.ax.AXUIElementCopyAttributeValues(node, key, 0, count.value, C.byref(array)):
            raise ValueError("AX children unreadable")
        result = self.own(array.value)
        if (
            self.cf.CFGetTypeID(result) != self.cf.CFArrayGetTypeID()
            or self.cf.CFArrayGetCount(result) != count.value
        ):
            raise ValueError("AX children changed")
        return [self.cf.CFArrayGetValueAtIndex(result, i) for i in range(count.value)]

    def foreground(self):
        from AppKit import NSWorkspace

        front = NSWorkspace.sharedWorkspace().frontmostApplication()
        if front is None:
            raise ValueError("no foreground application")
        pid = int(front.processIdentifier())
        app = self.own(self.ax.AXUIElementCreateApplication(pid))
        if self.checked_pid(app) != pid:
            raise ValueError("application changed")
        window = self.attr(app, "AXFocusedWindow")
        if (
            not window
            or self.checked_pid(window) != pid
            or self.text(window, "AXRole") != "AXWindow"
        ):
            raise ValueError("no focused window")
        return pid, window

    def equal(self, a, b):
        return bool(a and b and self.cf.CFEqual(a, b))

    def hit(self, node, bounds):
        system = self.own(self.ax.AXUIElementCreateSystemWide())
        x, y, right, bottom = bounds
        element = P()
        if self.ax.AXUIElementCopyElementAtPosition(
            system, (x + right) / 2, (y + bottom) / 2, C.byref(element)
        ):
            return False
        return self.equal(node, self.own(element.value))

    def press(self, node):
        if self.ax.AXUIElementPerformAction(node, self.key("AXPress")):
            raise RuntimeError("AXPress outcome is unknown")


@contextmanager
def session():
    with ExitStack() as stack:
        api = AXSession(stack)
        if not api.ax.AXIsProcessTrusted():
            raise ValueError("accessibility permission required")
        yield api
