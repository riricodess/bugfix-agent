import csv
import os
import sys
from collections import Counter

REAL = ("SOLVED", "UNSOLVED")

for fname in (sys.argv[1:] or ["results.csv"]):
    if not os.path.exists(fname):
        print("Missing:", fname)
        continue
    with open(fname, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    best = {}                         # one row per task; a real result beats a setup failure
    for r in rows:
        old = best.get(r["task"])
        if old is None or r["status"] in REAL or old["status"] not in REAL:
            best[r["task"]] = r

    real = [r for r in best.values() if r["status"] in REAL]
    solved = [r for r in real if r["status"] == "SOLVED"]
    status = Counter(r["status"] for r in best.values())

    print(f"\n=== {fname} ===")
    print("Tasks attempted:", len(best), "| status counts:", dict(status))
    if real:
        print(f"Runnable tasks: {len(real)} | solved: {len(solved)} "
              f"({100 * len(solved) / len(real):.0f}% of runnable)")
        print("Solved on attempt:", dict(Counter(r["attempts"] for r in solved)))
        found = sum(r["right_file_found"] == "True" for r in real)
        print(f"Right file found: {found} of {len(real)}")
        print("Average AI calls per task:", round(sum(int(r["llm_calls"]) for r in real) / len(real), 1))
        print("Average seconds per task:", round(sum(int(r["seconds"]) for r in real) / len(real)))
        unsolved = [r for r in real if r["status"] == "UNSOLVED"]
        wrong_file = [r for r in unsolved if r["right_file_found"] != "True"]
        print("Unsolved, wrong file found:", len(wrong_file))
        print("Unsolved, right file (wrong or partial fix, classify by hand):",
              len(unsolved) - len(wrong_file))
    print("\nCouldn't be set up (not agent failures):")
    for r in best.values():
        if r["status"] not in REAL:
            print(" ", r["task"], r["status"], r["note"][:100])