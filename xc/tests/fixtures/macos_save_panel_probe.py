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



def post_keys(method,pid,app,api,combo):
    from Quartz import (
        CGEventCreateKeyboardEvent, CGEventSetFlags, CGEventSetType, CGEventPostToPid, CGEventSourceCreate,
        kCGEventSourceStateCombinedSessionState,kCGEventFlagMaskCommand,kCGEventFlagMaskShift,
        kCGEventFlagsChanged,
    )
    cmd,shift=kCGEventFlagMaskCommand,kCGEventFlagMaskShift
    keys=([(55,0,True,cmd),(56,0,True,cmd|shift),(5,ord("G"),True,cmd|shift),
           (5,ord("G"),False,cmd|shift),(56,0,False,cmd),(55,0,False,0)] if combo else
          [(36,13,True,0),(36,13,False,0)])
    ax_post=api.ax.AXUIElementPostKeyboardEvent
    ax_post.argtypes=[C.c_void_p,C.c_uint16,C.c_uint16,C.c_bool]
    ax_post.restype=C.c_int32
    src=CGEventSourceCreate(kCGEventSourceStateCombinedSessionState)
    for code,char,down,flags in keys:
        if method=="ax_application":
            result=ax_post(app,char,code,down)
            print("AX_EVENT",code,down,result,flush=True)
        else:
            event=CGEventCreateKeyboardEvent(src,code,down)
            if code in (55,56): CGEventSetType(event,kCGEventFlagsChanged)
            CGEventSetFlags(event,flags)
            CGEventPostToPid(pid,event)
        time.sleep(0.03)


if __name__ == "__main__":
    from app.desktop_automation.macos_save_panel import _set_value, _unique
    for method in ("cg_explicit","ax_application"):
        with tempfile.TemporaryDirectory() as location:
            initial=Path(location)
            folder=initial/"private-native-validation"
            folder.mkdir()
            marker=initial/"ready"
            app_script=Path(__file__).with_name("macos_save_panel_window.py")
            child=subprocess.Popen([sys.executable,str(app_script),str(initial),str(marker)])
            try:
                for _ in range(150):
                    if marker.exists(): break
                    if child.poll() is not None:raise RuntimeError("fixture exited")
                    time.sleep(.1)
                pid=int(marker.read_text());time.sleep(1)
                with macos_ax.session() as api:
                    owner,original=api.foreground()
                    assert owner==pid and api.text(original,"AXIdentifier")=="save-panel"
                    app=api.own(api.ax.AXUIElementCreateApplication(pid))
                    post_keys(method,pid,app,api,True)
                    time.sleep(1)
                    front=api.attr(app,"AXFocusedWindow")
                    is_sheet=api.text(front,"AXIdentifier")=="GoToWindow"
                    print("TARGETED_GOTO",method,is_sheet,flush=True)
                    if not is_sheet:continue
                    assert api.equal(_unique(api,original,"AXSheet","GoToWindow"),front)
                    field=_unique(api,front,"AXTextField","PathTextField")
                    assert api.equal(field,api.attr(app,"AXFocusedUIElement"))
                    _set_value(api,field,str(folder))
                    time.sleep(.6)
                    print("TARGETED_PATH_MATCH",method,api.text(field,"AXValue")==str(folder),flush=True)
                    if api.text(field,"AXValue")!=str(folder):continue
                    assert api.equal(api.attr(app,"AXFocusedWindow"),front)
                    post_keys(method,pid,app,api,False)
                    time.sleep(1)
                    returned=api.equal(api.attr(app,"AXFocusedWindow"),original)
                    selected=None
                    if returned:
                        group=_unique(api,original,"AXSplitGroup",None)
                        where=_unique(api,group,"AXPopUpButton","where popup")
                        selected=api.text(where,"AXValue")==folder.name
                    print("TARGETED_FOLDER_SELECTED",method,returned,selected,flush=True)
            finally:
                child.terminate()
                child.wait(timeout=10)
