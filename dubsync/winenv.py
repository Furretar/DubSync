"""Windows: make pip-installed CUDA libraries (cuBLAS/cuDNN) visible to CTranslate2."""
import glob
import os
import sys


def setup_cuda_dlls():
    if os.name != "nt":
        return
    for d in glob.glob(os.path.join(sys.prefix, "Lib", "site-packages", "nvidia", "*", "bin")):
        try:
            os.add_dll_directory(d)
        except OSError:
            pass
        os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
