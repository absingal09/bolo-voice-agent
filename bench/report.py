"""Rebuilds the end-to-end tables in BENCHMARKS.md from the raw results in docs/results."""
import json

from bench.common import ROOT, percentile

STEPS = ("paused", "transcript", "infer_start", "first_action", "acted")


def spoiled(row):
    """Early runs didn't always empty the search box between commands, so text was typed into old text."""
    return row["clip"] == "e2e_type" and not row["correct"] and "Hello Worl" in str(row["received"])


def main():
    for kind in ("still", "moving"):
        rows = [r for f in sorted((ROOT / "docs/results").glob(kind + "-*.json")) for r in json.loads(f.read_text(encoding="utf-8"))]
        print(f"\n{kind} buttons, {sum(map(spoiled, rows))} spoiled typing rows left out")
        rows = [r for r in rows if not spoiled(r)]
        for system in dict.fromkeys(r["system"] for r in rows):
            group = [r for r in rows if r["system"] == system]
            times = [r["latency_ms"] for r in group if r["latency_ms"] is not None]
            steps = {s: round(percentile([r["steps_ms"][s] for r in group if r["steps_ms"].get(s) is not None], 50)) for s in STEPS}
            moved = sum(any("it had moved" in a for a in r["actions"]) for r in group)
            print(f"{system:16} n={len(group)} p50={percentile(times, 50):.0f} p95={percentile(times, 95):.0f} max={max(times):.0f} "
                  f"under_1s={sum(t < 1000 for t in times)} right={sum(r['correct'] for r in group)} "
                  f"no_wrong_clicks={sum(r['clean'] for r in group)} followed_a_moved_button={moved}\n{'':17}{steps}")


if __name__ == "__main__":
    main()
