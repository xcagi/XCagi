"""Private AppKit target for the opt-in AX acceptance test."""

import os
import sys
from pathlib import Path

from AppKit import (
    NSApplication,
    NSApplicationActivationPolicyRegular,
    NSApplicationPresentationHideDock,
    NSApplicationPresentationHideMenuBar,
    NSBackingStoreBuffered,
    NSButton,
    NSObject,
    NSScreen,
    NSWindow,
    NSWindowAnimationBehaviorNone,
    NSWindowStyleMaskTitled,
)

effect, ready = map(Path, sys.argv[1:])
launched = False


def mark_ready():
    if launched and app.isActive() and window.isKeyWindow() and not ready.exists():
        # As in the WPF acceptance fixture, start the isolated session with
        # the pointer inside our own window before binding an observation.
        from Quartz import CGDisplayBounds, CGMainDisplayID, CGWarpMouseCursorPosition

        frame = window.frame()
        display = CGDisplayBounds(CGMainDisplayID())
        CGWarpMouseCursorPosition(
            (
                frame.origin.x + frame.size.width / 2,
                display.size.height - frame.origin.y - frame.size.height / 2,
            )
        )
        pending = ready.with_suffix(".tmp")
        pending.write_text(str(os.getpid()), encoding="ascii")
        pending.replace(ready)


class Receiver(NSObject):
    def applicationDidFinishLaunching_(self, _notification):
        # A bare Python process becomes an AppKit application at launch. An
        # activation request made before this notification can leave TextEdit key.
        global launched
        # The product binds the full primary display. A real full-screen
        # fixture avoids changing menu clocks, capture indicators and unrelated
        # windows between the approval snapshot and input.
        app.setPresentationOptions_(
            NSApplicationPresentationHideDock | NSApplicationPresentationHideMenuBar
        )
        window.setFrame_display_(NSScreen.mainScreen().frame(), True)
        launched = True
        app.activateIgnoringOtherApps_(True)
        window.makeKeyAndOrderFront_(None)
        window.orderFrontRegardless()
        mark_ready()

    def windowDidBecomeKey_(self, _notification):
        mark_ready()

    def applicationDidBecomeActive_(self, _notification):
        if launched:
            window.makeKeyAndOrderFront_(None)
            mark_ready()

    def record_(self, _sender):
        with effect.open("a", encoding="utf-8") as output:
            output.write("pressed\n")


app = NSApplication.sharedApplication()
app.setActivationPolicy_(NSApplicationActivationPolicyRegular)
window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
    ((80, 80), (360, 150)), NSWindowStyleMaskTitled, NSBackingStoreBuffered, False
)
window.setTitle_("XCAGI AX acceptance")
button = NSButton.alloc().initWithFrame_(((50, 45), (240, 48)))
button.setTitle_("Record test click")
button.setAccessibilityIdentifier_("RecordTestClick")
receiver = Receiver.alloc().init()
button.setTarget_(receiver)
button.setAction_("record:")
window.contentView().addSubview_(button)
window.setOpaque_(True)
window.setAnimationBehavior_(NSWindowAnimationBehaviorNone)
window.setDelegate_(receiver)
app.setDelegate_(receiver)
app.run()
