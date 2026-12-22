import csv
import os
import sys
from data import load_tasks

sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # so symbols print on Windows

num = int(sys.argv[1])
task = load_tasks()[num]
tid = task["instance_id"]
print(f"TASK {num} = {tid}\n")

print("--- WHAT THE BUG REPORT SAYS (first 700 characters) ---")
print(task["problem_statement"][:700])

print("\n--- LAST TEST ERROR (from results.csv) ---")
with open("results.csv", newline="", encoding="utf-8") as f:
    for r in csv.DictReader(f):
        if r["task"] == tid:
            last = r
print(last["note"])

print("\n--- THE AI'S LAST PROPOSED FIX ---")
for root, dirs, files in os.walk("patches"):
    if tid + ".txt" in files:
        path = os.path.join(root, tid + ".txt")
        print("(file:", path + ")")
        print(open(path, encoding="utf-8", errors="replace").read()[:3000])