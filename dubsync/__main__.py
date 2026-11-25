"""python -m dubsync gui
python -m dubsync batch --ref DIR --dub DIR [--sub DIR] [--video DIR] [--out DIR] [--series NAME]
                        [--episodes 1-61] [--whisper small|off] [--force]
python -m dubsync one --ref FILE --dub FILE [--sub FILE] [--name NAME] ..."""
import argparse
import json
import sys
import time

from .library import pair, ep_label
from .pipeline import Job, process, summary


def _range(s):
    out = set()
    for part in s.split(","):
        if "-" in part:
            a, b = part.split("-")
            out.update(range(int(a), int(b) + 1))
        elif part:
            out.add(int(part))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="dubsync")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gui")
    sub.add_parser("gui1")
    for name in ("batch", "one"):
        p = sub.add_parser(name)
        p.add_argument("--ref", required=True)
        p.add_argument("--dub", required=True)
        p.add_argument("--sub", default="")
        p.add_argument("--video", default="")
        p.add_argument("--out", default="")
        p.add_argument("--whisper", default="small")
        p.add_argument("--gap", default="ref", choices=["ref", "silence"])
        p.add_argument("--no-mux", action="store_true")
        p.add_argument("--force", action="store_true")
        if name == "batch":
            p.add_argument("--series", default="Episode")
            p.add_argument("--episodes", default="")
        else:
            p.add_argument("--name", default="")
    a = ap.parse_args(argv)
    if a.cmd == "gui":
        from .gui2 import main as gui_main
        return gui_main()
    if a.cmd == "gui1":
        from .gui import main as gui_main
        return gui_main()

    def log(stage, msg):
        if not msg.startswith(("speed ", "whisper ")):
            print(time.strftime("%H:%M:%S"), stage, msg, flush=True)

    def make(name, ref, dub, sub_, video):
        return Job(name, ref=ref, dub=dub, sub=sub_, video=video, out_dir=a.out,
                   whisper_model=a.whisper if a.whisper != "off" else "small",
                   use_whisper=a.whisper != "off", gap_fill=a.gap, mux=not a.no_mux)

    if a.cmd == "one":
        import os
        r = process(make(a.name or os.path.splitext(os.path.basename(a.ref))[0], a.ref, a.dub, a.sub, a.video),
                    log, force=a.force)
        print(summary(r))
        return 0
    want = _range(a.episodes) if a.episodes else None
    results = []
    for row in pair(a.ref, a.dub, a.sub, a.video or None):
        if want is not None and int(row["ep"]) not in want:
            continue
        if not (row["ref"] and row["dub"]):
            print(f"skip {ep_label(row['ep'])}: missing {'reference' if not row['ref'] else 'dub'}")
            continue
        name = f"{a.series} - {ep_label(row['ep'])}"
        try:
            r = process(make(name, row["ref"], row["dub"], row["sub"], row["video"]), log, force=a.force)
            print(f"== {name}: {summary(r)}", flush=True)
            results.append({"name": name, "ok": r["ok"], "summary": summary(r)})
        except Exception as ex:
            print(f"== {name}: FAILED {ex}", flush=True)
            results.append({"name": name, "ok": False, "summary": f"failed: {ex}"})
    bad = [r for r in results if not r["ok"]]
    print(f"\n{len(results) - len(bad)}/{len(results)} episodes verified within 50 ms")
    for r in bad:
        print("  check:", r["name"], "-", r["summary"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
