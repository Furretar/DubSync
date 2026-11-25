import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dubsync.align import align  # noqa: E402
import synth  # noqa: E402


def run(ratio, seed):
    ref, dub, truth = synth.build(ratio=ratio, seed=seed)
    t0 = time.time()
    m = align(ref, dub)
    dt = time.time() - t0
    td = np.arange(0, len(dub) / 8000, 0.25)
    tt = truth(td)
    est = m.dub_to_ref(td)
    both = ~np.isnan(tt) & ~np.isnan(est)
    err = np.abs(est[both] - tt[both])
    missing = (~np.isnan(tt) & np.isnan(est)).mean()
    spurious = (np.isnan(tt) & ~np.isnan(est)).mean()
    print(f"ratio={ratio:.5f} seed={seed} speed={m.speed:.6f} mode={m.pitch_mode} "
          f"segs={len(m.segments)} err_med={np.median(err)*1000:.1f}ms "
          f"err_p99={np.percentile(err, 99)*1000:.1f}ms max={err.max()*1000:.0f}ms "
          f">50ms={np.mean(err > 0.05)*100:.2f}% missing={missing*100:.1f}% "
          f"spurious={spurious*100:.1f}% ({dt:.1f}s)")
    for s in m.segments:
        print(f"   dub {s.dub_start:8.2f}-{s.dub_end:8.2f}  ref {s.ref_start:8.2f}-{s.ref_end:8.2f}")
    return err


if __name__ == "__main__":
    for ratio, seed in [(1.0, 1), (25 / 23.976, 2), (1001 / 1000, 3), (23.976 / 25, 4)]:
        run(ratio, seed)
