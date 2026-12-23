"""python -m bench.live   Fastest, slowest and average time of your own voice commands."""
import argparse
import json

from bench.common import ROOT, percentile


def main():
    parser = argparse.ArgumentParser(prog="python -m bench.live", description=__doc__)
    parser.add_argument("--since", default="", metavar="TIME", help='only later commands, e.g. "2026-12-23 09:46"')
    args = parser.parse_args()
    log = ROOT / "bench/results/live.jsonl"
    if not log.exists():
        raise SystemExit("No commands logged yet. Run python -m agent first.")
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows = [r for r in rows if r["at"] >= args.since and not r.get("dry_run")]
    timed = sorted((r for r in rows if r["acted"] is not None), key=lambda r: r["acted"])
    if not timed:
        raise SystemExit("No commands with an action to time.")
    times = [r["acted"] for r in timed]
    print(f"{len(rows)} commands heard, {len(timed)} led to an action. End of speech to first action:\n")
    print(f"  Fastest  {times[0]:>5} ms   {timed[0]['command']}")
    print(f"  Slowest  {times[-1]:>5} ms   {timed[-1]['command']}")
    print(f"  Average  {sum(times) / len(times):>5.0f} ms")
    print(f"  Median   {percentile(times, 50):>5.0f} ms")
    print(f"  Under 1 second: {sum(t < 1000 for t in times)} of {len(times)}")


if __name__ == "__main__":
    main()
