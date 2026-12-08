"""Standalone Tk Save As target. Tk invokes the native common dialog on Windows."""

import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog

directory, marker, title = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
root = tk.Tk()
root.withdraw()


def mark_ready():
    # Tk's standard file dialog owns its filename entry. A bare Xvfb session has no
    # window manager to grant keyboard focus, so explicitly focus this dedicated target.
    try:
        entry = root.getvar("::tk::dialog::file::__tk_filedialog(ent)")
        if not root.tk.call("winfo", "viewable", entry):
            raise tk.TclError("dialog not mapped")
    except tk.TclError:
        root.after(30, mark_ready)
        return
    if root.tk.call("winfo", "class", entry) == "TEntry":
        root.tk.call(
            "ttk::style",
            "configure",
            "TEntry",
            "-insertcolor",
            "white",
            "-fieldbackground",
            "white",
        )
    else:
        root.tk.call(entry, "configure", "-insertofftime", 0)
    root.tk.call("focus", "-force", entry)
    marker.write_text("ready", encoding="ascii")


if sys.platform != "win32":
    root.after(30, mark_ready)
path = filedialog.asksaveasfilename(
    parent=root, title=title, initialdir=str(directory), defaultextension=".txt"
)
if path:
    destination = Path(path).absolute()
    destination.relative_to(directory / "computer-use")
    if destination.parent.name != "save-as":
        raise ValueError("unexpected output location")
    with destination.open("xb") as stream:
        stream.write(b"native dialog export\n")
root.destroy()
