import csv
from data import load_tasks

index = {t["instance_id"]: i for i, t in enumerate(load_tasks())}
REAL = ("SOLVED", "UNSOLVED")

with open("results.csv", newline="", encoding="utf-8") as f:
    rows = list(csv.DictReader(f))

best = {}
for r in rows:
    old = best.get(r["task"])
    if old is None or r["status"] in REAL or old["status"] not in REAL:
        best[r["task"]] = r

out = []
for tid, r in best.items():
    if r["status"] == "UNSOLVED":
        out.append([index[tid], tid, r["right_file_found"], r["attempts"], r["note"], ""])
        print(index[tid], tid, "right_file=" + r["right_file_found"], "|", r["note"][:90])

with open("failures_to_classify.csv", "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["task_number", "task", "right_file_found", "attempts", "last_error", "category"])
    w.writerows(out)
print("\nSaved failures_to_classify.csv. Fill in the 'category' column.")