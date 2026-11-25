"""Starts the DubSync window. Double-click this file, or run: python DubSyncGUI.py

Double-clicking a .py file uses Windows' default Python, which usually lacks DubSync's
packages: when a .venv folder sits next to this file, the GUI is started with that
environment instead."""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def _venv_python():
    for name in ("pythonw.exe", "python.exe") if os.name == "nt" else ("python",):
        p = os.path.join(HERE, ".venv", "Scripts" if os.name == "nt" else "bin", name)
        if os.path.exists(p):
            return p
    return None


def _message(text):
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "DubSync", 0x10)
    else:
        print(text, file=sys.stderr)


if __name__ == "__main__":       # needed on Windows: parallel workers re-import this file
    venv = _venv_python()
    in_venv = os.path.normcase(os.path.dirname(sys.executable)) == os.path.normcase(os.path.dirname(venv)) if venv else False
    if venv and not in_venv:
        subprocess.Popen([venv, os.path.abspath(__file__)], cwd=HERE)
        sys.exit(0)
    try:
        from dubsync.gui2 import main
    except ImportError as ex:
        _message(f"DubSync could not start: {ex}\n\nRun \"01 InstallRequirements.bat\" first.")
        sys.exit(1)
    sys.exit(main())
