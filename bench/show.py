"""Prints the newest end-to-end result file, one line per command."""
import glob
import json

for r in json.load(open(sorted(glob.glob("bench/results/end-to-end-*.json"))[-1], encoding="utf-8")):
    latency = "-" if r["latency_ms"] is None else round(r["latency_ms"])
    print(f"{r['system']:15} {r['clip'][4:]:10} {'ok   ' if r['correct'] else 'WRONG'} {latency:>5} ms | {r['heard']} | "
          f"{r['received']} | {r.get('steps_ms')} | {r.get('problems') or ''}")
