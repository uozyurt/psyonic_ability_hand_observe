"""Use Linux's antialiased Tk when a Conda Tk lacks font rendering support."""

import ctypes
import os
from pathlib import Path
import sys


def prefer_system_tk():
    if (
        not sys.platform.startswith("linux")
        or not (Path(sys.base_prefix) / "conda-meta").is_dir()
    ):
        return
    library = Path("/usr/lib/x86_64-linux-gnu")
    scripts = Path("/usr/share/tcltk")
    required = [
        library / "libtcl8.6.so",
        library / "libtk8.6.so",
        scripts / "tcl8.6/init.tcl",
        scripts / "tk8.6/tk.tcl",
    ]
    if not all(path.exists() for path in required):
        return
    # Load before _tkinter so its ABI-compatible 8.6 dependencies resolve to the
    # system build with Xft, rather than Conda's bitmap-only build. No files or
    # interpreter installation are modified.
    ctypes.CDLL(str(required[0]), mode=ctypes.RTLD_GLOBAL)
    ctypes.CDLL(str(required[1]), mode=ctypes.RTLD_GLOBAL)
    os.environ["TCL_LIBRARY"] = str(scripts / "tcl8.6")
    os.environ["TK_LIBRARY"] = str(scripts / "tk8.6")
