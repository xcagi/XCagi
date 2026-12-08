"""Dedicated native Save As document for the macOS acceptance runner."""

import os
import sys
from pathlib import Path

from AppKit import NSApplication, NSApplicationActivationPolicyRegular, NSObject, NSSavePanel
from Foundation import NSURL

initial, marker = (Path(item) for item in sys.argv[1:3])
app = NSApplication.sharedApplication()
panel = None


class Delegate(NSObject):
    def applicationDidFinishLaunching_(self, _):
        global panel
        app.activateIgnoringOtherApps_(True)
        panel = NSSavePanel.savePanel()
        panel.setTitle_("XCAGI native export fixture")
        panel.setNameFieldStringValue_("xcagi-probe.txt")
        panel.setDirectoryURL_(NSURL.fileURLWithPath_(str(initial)))
        panel.setCanCreateDirectories_(False)
        panel.setCanSelectHiddenExtension_(True)
        panel.setExtensionHidden_(False)
        marker.write_text(str(os.getpid()), encoding="ascii")
        panel.beginWithCompletionHandler_(self.completed_)
        panel.makeKeyAndOrderFront_(None)

    def completed_(self, code):
        if code == 1:
            destination = Path(panel.URL().path()).absolute()
            destination.relative_to(initial / "computer-use")
            if destination.parent.parent.name != "save-as":
                raise ValueError("unexpected fixture output location")
            with destination.open("xb") as output:
                output.write(b"native dialog export\n")
        app.terminate_(None)


delegate = Delegate.alloc().init()
app.setDelegate_(delegate)
app.setActivationPolicy_(NSApplicationActivationPolicyRegular)
app.run()
