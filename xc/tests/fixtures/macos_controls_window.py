"""Private AppKit target for the opt-in AX acceptance test."""

import sys
from pathlib import Path

from AppKit import (
    NSApplication,
    NSApplicationActivationPolicyRegular,
    NSBackingStoreBuffered,
    NSButton,
    NSObject,
    NSWindow,
    NSWindowStyleMaskTitled,
)

effect = Path(sys.argv[1])


class Receiver(NSObject):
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
window.center()
window.makeKeyAndOrderFront_(None)
app.activateIgnoringOtherApps_(True)
app.run()
