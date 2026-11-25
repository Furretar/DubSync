"""Compare our JP-referenced mapping with the user's hand-synced Mandarin track."""
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dubsync.audio import decode, pick_stream  # noqa: E402
from dubsync.align import align  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
C = os.path.join(ROOT, "work", "cache")


def run(ep):
    man_f = os.path.join(ROOT, "media", "manual", f"ep{ep:03d}.mka")
    dub_f = os.path.join(ROOT, "media", "dub", f"ep{ep:03d}.m4a")
    jp = decode(man_f, stream=pick_stream(man_f, ["jpn"]), cache_dir=C)
    man = decode(man_f, stream=0, cache_dir=C)
    dub = decode(dub_f, cache_dir=C)
    t = time.time()
    m = align(jp, dub)
    took = time.time() - t
    g = align(man, dub)
    print(f"ep{ep:03d}  ours: speed {m.speed:.6f} {len(m.segments)} segs ({took:.0f}s)   manual: speed {g.speed:.6f}")
    for s in m.segments:
        print(f"   ours dub {s.dub_start:8.2f}-{s.dub_end:8.2f} -> ref {s.ref_start:8.2f}-{s.ref_end:8.2f}  off {s.offset:+.4f}  votes {s.votes:6d}  gcc {s.gcc_windows} win, spread {s.gcc_spread_ms:.1f}ms")
    for s in g.segments:
        print(f"   man  dub {s.dub_start:8.2f}-{s.dub_end:8.2f} -> ref {s.ref_start:8.2f}-{s.ref_end:8.2f}  off {s.offset:+.4f}")
    td = np.arange(0, len(dub) / 8000, 0.1)
    a, b = m.dub_to_ref(td), g.dub_to_ref(td)
    ok = ~np.isnan(a) & ~np.isnan(b)
    e = a[ok] - b[ok]
    print(f"   ours-manual: median {np.median(e)*1e3:+.1f}ms  p5..p95 {np.percentile(e,5)*1e3:+.1f}..{np.percentile(e,95)*1e3:+.1f}ms  "
          f"|e|>50ms {np.mean(np.abs(e)>.05)*100:.2f}%   coverage ours {np.mean(~np.isnan(a))*100:.1f}% manual {np.mean(~np.isnan(b))*100:.1f}%")


if __name__ == "__main__":
    for ep in map(int, sys.argv[1:] or ["1"]):
        run(ep)
