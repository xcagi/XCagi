"""Inspect only the native panel created by this isolated probe; never save a file."""

import ctypes as C
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from AppKit import NSRunningApplication
from Quartz import CGWindowListCopyWindowInfo, kCGWindowListOptionOnScreenOnly, kCGNullWindowID
from app.desktop_automation import macos_ax


def inspect(fixture):
    with macos_ax.session() as api:
        api.ax.AXUIElementCreateApplication.argtypes = [C.c_int32]
        api.ax.AXUIElementCreateApplication.restype = C.c_void_p
        app = api.own(api.ax.AXUIElementCreateApplication(fixture))
        try:
            foreground_pid, foreground = api.foreground()
            print("FOREGROUND", foreground_pid == fixture, foreground_pid, flush=True)
        except Exception as exc:
            print("FOREGROUND_ERROR", str(exc), flush=True)
            foreground = None
        front = api.attr(app, "AXFocusedWindow") or api.attr(app, "AXMainWindow")
        if not front:
            print("NO_FIXTURE_WINDOW", flush=True)
            return
        focused = api.attr(app, "AXFocusedUIElement")
        if focused:
            print("EDIT_FOCUS", *(api.text(focused,k) for k in ("AXRole","AXIdentifier","AXSubrole")),flush=True)
        queue = [(front, 0)]
        for parent,key in ((app,"AXWindows"),(front,"AXSheets")):
            items=api.attr(parent,key)
            if items and api.cf.CFGetTypeID(items)==api.cf.CFArrayGetTypeID():
                for idx in range(min(api.cf.CFArrayGetCount(items),10)):
                    item=api.cf.CFArrayGetValueAtIndex(items,idx)
                    if not api.equal(item,front): queue.append((item,0))
                    print("EXTRA_PANEL",key,api.text(item,"AXRole"),api.text(item,"AXIdentifier"),flush=True)

        count = 0
        while queue and count < 230:
            node, depth = queue.pop(0)
            count += 1
            if depth > 12:
                continue
            owner = api.checked_pid(node)
            bundle = NSRunningApplication.runningApplicationWithProcessIdentifier_(owner)
            bundle = str(bundle.bundleIdentifier() or "") if bundle else ""
            if owner != fixture and bundle not in {"com.apple.appkit.xpc.openAndSavePanelService", "com.apple.appkit.xpc.openAndSavePanelService.arm64"}:
                continue
            role = api.text(node, "AXRole")
            identifier = api.text(node, "AXIdentifier")
            title = api.text(node, "AXTitle")
            desc = api.text(node, "AXDescription")
            value = api.text(node, "AXValue")
            fields = [depth,owner,role,api.text(node,"AXSubrole"),identifier]
            if role in ("AXButton","AXPopUpButton","AXStaticText","AXTextField","AXComboBox","AXSheet","AXWindow","AXGroup"):
                fields += [title[:100],desc[:100],value[:120], bool(api.attr(node,"AXURL")), bool(api.attr(node,"AXDocument"))]
            print("NATIVE_PANEL",json.dumps(fields),flush=True)
            try:
                queue.extend((child,depth+1) for child in api.children(node,100))
            except ValueError:
                print("CHILDREN_BOUNDED", role,flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as location:
        initial = Path(location)
        marker = initial / "ready"
        child=subprocess.Popen([sys.executable,str(Path(__file__).with_name("macos_save_panel_window.py")),str(initial),str(marker)])
        try:
            for _ in range(150):
                if marker.exists(): break
                if child.poll() is not None: raise RuntimeError("private fixture exited")
                time.sleep(.1)
            fixture=int(marker.read_text())
            time.sleep(2)
            print("FIXTURE",fixture,flush=True)
            for row in CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly, kCGNullWindowID):
                pid=int(row.get("kCGWindowOwnerPID",0))
                owner=str(row.get("kCGWindowOwnerName",""))
                if pid==fixture or "Open and Save" in owner or "openAndSavePanel" in owner:
                    print("WINDOWSERVER",pid,owner,row.get("kCGWindowNumber"),row.get("kCGWindowLayer"),flush=True)
            inspect(fixture)
            from Quartz import (
                CGEventCreateKeyboardEvent, CGEventSetFlags, CGEventPostToPid,
                kCGEventFlagMaskCommand, kCGEventFlagMaskShift,
            )
            with macos_ax.session() as api:
                actual, panel = api.foreground()
                assert actual == fixture and api.text(panel, "AXIdentifier") == "save-panel"
                for pressed in (True,False):
                    event=CGEventCreateKeyboardEvent(None,5,pressed)
                    CGEventSetFlags(event,kCGEventFlagMaskCommand | kCGEventFlagMaskShift)
                    CGEventPostToPid(fixture,event)
            time.sleep(1)
            print("GO_TO_FOLDER_STRUCTURE",flush=True)
            inspect(fixture)
            with macos_ax.session() as api:
                actual,panel=api.foreground()
                assert fixture==actual and api.text(panel,"AXIdentifier")=="save-panel"
                app=api.own(api.ax.AXUIElementCreateApplication(fixture))
                focused=api.attr(app,"AXFocusedUIElement")
                if not focused or api.text(focused,"AXIdentifier")=="saveAsNameTextField":
                    import pyautogui
                    pyautogui.hotkey("command","shift","g")
            time.sleep(1)
            print("KEYBOARD_GOTO_STRUCTURE",flush=True)
            inspect(fixture)

        finally:
            child.terminate()
            child.wait(timeout=10)
