"""DubSync: hardsub extraction and dub syncing."""
import os
import subprocess

if os.name == "nt":
    # The GUI runs under pythonw (no console): without this every ffmpeg/ffprobe call
    # (and those of the worker processes) would open its own console window.
    _popen_init = subprocess.Popen.__init__

    def _no_window(self, *args, creationflags=0, **kw):
        _popen_init(self, *args, creationflags=creationflags | subprocess.CREATE_NO_WINDOW, **kw)

    subprocess.Popen.__init__ = _no_window
