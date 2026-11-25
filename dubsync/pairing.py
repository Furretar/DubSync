"""Work out which dub file(s) hold each reference episode when the numbering differs
(Conan: PsyPlex S/E numbering vs Taiwanese 1..1045 vs Mainland 1..1143, merged
two-part files, gaps). Uses audio fingerprint signatures, not file names.

Score = matching landmark hashes at a consistent offset, after dropping hashes that
appear in many files (OP/ED music, eyecatches), so only episode-specific sound counts."""
import concurrent.futures as cf
import os
import re

import numpy as np

from . import fpindex


# ---------------------------------------------------------------- naming

def psyplex_entries(root):
    """Reference files with season/episode numbers -> absolute numbers in order.
    'S08E10-E11' covers two episodes; S00 holds the movies."""
    eps, movies = [], []
    for r, _, fs in os.walk(root):
        for f in fs:
            if not f.lower().endswith((".mkv", ".mp4", ".avi")):
                continue
            m = re.search(r"S(\d+)E(\d+)(?:-E(\d+))?", f)
            if not m:
                continue
            s, e1 = int(m.group(1)), int(m.group(2))
            e2 = int(m.group(3)) if m.group(3) else e1
            p = os.path.join(r, f)
            if s == 0:
                mv = re.search(r"Movie (\d+)", f)
                if mv:
                    movies.append({"movie": int(mv.group(1)), "path": p})
                continue
            eps.append({"season": s, "e1": e1, "e2": e2, "path": p})
    eps.sort(key=lambda x: (x["season"], x["e1"]))
    n = 0
    for x in eps:
        k = x["e2"] - x["e1"] + 1
        x["abs"] = list(range(n + 1, n + k + 1))
        n += k
    movies.sort(key=lambda x: x["movie"])
    return eps, movies


def numbered(root, pattern, exts=(".mkv", ".mp4")):
    """{number: path} for files whose name matches pattern (group 1 = number)."""
    out = {}
    for f in os.listdir(root):
        if f.lower().endswith(exts):
            m = re.search(pattern, f)
            if m:
                out.setdefault(int(m.group(1)), os.path.join(root, f))
    return dict(sorted(out.items()))


# ---------------------------------------------------------------- signatures

def signatures(paths, cache_dir, workers=4, progress=None):
    """{path: (hashes, times, duration)} computed in parallel and cached on disk."""
    out = {}
    with cf.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(fpindex.load_or_make, p, cache_dir): p for p in paths}
        for k, f in enumerate(cf.as_completed(futs), 1):
            p = futs[f]
            try:
                out[p] = f.result()
            except Exception as e:  # unreadable file: skip, reported by caller
                out[p] = None
                if progress:
                    progress(f"signature failed: {os.path.basename(p)}: {e}")
            if progress and k % 50 == 0:
                progress(f"signatures {k}/{len(paths)}")
    return out


def common_hashes(sigs, frac=0.03, min_files=8):
    """Hashes present in many files (shared music): ignored when scoring."""
    from collections import Counter
    c = Counter()
    for s in sigs:
        if s is not None:
            c.update(np.unique(s[0]).tolist())
    lim = max(min_files, int(frac * len([s for s in sigs if s is not None])))
    return np.array(sorted(h for h, k in c.items() if k >= lim), dtype=np.int64)


def strip(sig, common):
    h, t = sig[0], sig[1]
    keep = ~np.isin(h, common)
    return h[keep], t[keep], sig[2]


# ---------------------------------------------------------------- matching

def match_sequence(refs, dubs, sigs, common=None, window=(-8, 30), min_score=0.2, rel=0.35, log=None):
    """refs: list of (key, path) in broadcast order; dubs: list of (number, path) in order.
    Returns {ref_key: [(dub_number, path, score, offset_s), ...]} (several pieces when the
    reference merges episodes or the dub splits one).

    Walks forward with a pointer into the dub list, so drift in numbering is followed;
    a reference with no good match gets [] (episode missing from the dub)."""
    S = {p: (strip(s, common) if common is not None and len(common) else s) for p, s in sigs.items() if s is not None}
    out = {}
    ptr = 0
    for key, rp in refs:
        if rp not in S:
            out[key] = []
            continue
        lo, hi = max(0, ptr + window[0]), min(len(dubs), ptr + window[1])
        scored = []
        for j in range(lo, hi):
            num, dp = dubs[j]
            if dp not in S:
                continue
            sc, off = fpindex.coverage(S[rp], S[dp])
            scored.append((sc, j, off))
        if not scored:
            out[key] = []
            continue
        scored.sort(reverse=True)
        best, jb, offb = scored[0]
        base = float(np.median([x[0] for x in scored])) if len(scored) > 2 else 0.0
        # shared OP/ED gives every candidate some coverage: the true episode stands
        # well above that floor (measured ~2x on Conan S1)
        expected = jb in (ptr, ptr + 1)          # right where the sequence says: weaker evidence will do
        if best < (0.75 if expected else 1.0) * min_score or best < (1.25 if expected else 1.6) * base:
            out[key] = []
            if log:
                log(f"{key}: no match (best {best:.2f}, floor {base:.2f})")
            continue
        picked = [(jb, best, offb)]
        for sc, j, off in scored[1:]:
            # a merged two-parter: the other half matches a different stretch of the reference
            # ...and sits right next to a piece already taken (a later episode can match a
            # little through the next-episode preview, but it is never adjacent)
            if (sc >= 1.3 * base and sc >= rel * best and any(abs(j - pj) == 1 for pj, _, _ in picked)
                    and all(abs(off - o) > 120 for _, _, o in picked)):
                picked.append((j, sc, off))
        picked.sort(key=lambda x: x[2])          # order pieces by where they sit in the reference
        out[key] = [(dubs[j][0], dubs[j][1], sc, off) for j, sc, off in picked]
        ptr = max(j for j, _, _ in picked) + 1
    return out
