"""Run syncs and burned-in subtitle extractions in several processes at once (for the
GUI; the batch tools do the same with their own workers). No Qt here: worker processes
import only this module and what it needs.

Each job is processed exactly as on its own, so output does not depend on the number
of workers. Progress messages come back through a queue as ("progress", row, text)."""
import concurrent.futures as cf
import ctypes
import os
import subprocess
import sys

PER_JOB_GB = 3.5     # peak commit of one episode's sync (render + Whisper), measured 3.2 GB
RESERVE_GB = 3.0     # left for the rest of the system


def free_memory_gb():
    """Memory that can still be committed (Windows: page file + RAM headroom)."""
    if os.name == "nt":
        class MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MS(); m.dwLength = ctypes.sizeof(m)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return min(m.ullAvailPageFile, m.ullAvailPhys + m.ullAvailPageFile // 2) / 2 ** 30
    try:
        return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2 ** 30
    except (ValueError, OSError, AttributeError):
        return 8.0


def auto_workers(per_job_gb=PER_JOB_GB):
    """As many jobs as both the CPU (a job keeps ~4 threads busy) and memory allow."""
    cpu = os.cpu_count() or 4
    by_mem = int((free_memory_gb() - RESERVE_GB) // per_job_gb)
    return max(1, min(max(1, cpu // 4), by_mem))


def sync_job(row, job, q):
    """One sync in a worker process; returns (row, report)."""
    from dubsync import multi
    rep = multi.process(job, progress=lambda s, m: q.put(("progress", row, f"{s}: {m}")))
    return row, rep


def extract_job(row, path, srt, engine, app_dir, q):
    """Burned-in subtitles of one dub file -> srt, in a worker process."""
    q.put(("progress", row, f"extracting subtitles from {os.path.basename(path)}"))
    os.makedirs(os.path.dirname(srt), exist_ok=True)
    if engine == "VideoSubFinder":
        subprocess.run([sys.executable, os.path.join(app_dir, "tools", "vsf_baseline.py"), path, srt],
                       capture_output=True)
    else:
        from dubsync import hsocr
        hsocr.process(path, srt, log=lambda m: q.put(("progress", row, m)))
    return row, srt
