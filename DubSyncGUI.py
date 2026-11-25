"""Starts the DubSync window. Double-click this file, or run: python DubSyncGUI.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

if __name__ == "__main__":       # needed on Windows: parallel workers re-import this file
    from dubsync.gui2 import main
    sys.exit(main())
