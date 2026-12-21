import sys
from data import load_tasks

repos = sys.argv[1:] or ["psf/requests", "sympy/sympy"]
for i, t in enumerate(load_tasks()):
    if t["repo"] in repos and len(t["problem_statement"]) < 1500:
        print(i, t["instance_id"], len(t["problem_statement"]))