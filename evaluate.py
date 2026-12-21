import csv
import os
import re
import time
import agent
from agent import fix_loop
from data import load_tasks
from run_task import prepare_repo, setup_docker, make_checked_runner, build_test_args

CHOSEN = [147, 148, 149]     # task numbers from tasks.txt (add more later)
PAUSE_BETWEEN_TASKS = 5      # seconds, to be gentle with the free AI limits

RESULTS = "results.csv"
COLUMNS = ["task", "status", "attempts", "seconds", "llm_calls", "right_file_found", "note"]


def clean(text):
    return re.sub(r"\s+", " ", str(text))[:250]


def evaluate_task(task):
    """Returns (status, attempts, right_file_found, note, patch)."""
    path = prepare_repo(task)
    setup_docker(path, task)
    runner = make_checked_runner(task, path)
    test_args = build_test_args(task)

    # gate: without a fix the tests must FAIL, otherwise this task cannot be scored fairly
    passed, output = runner(path, test_args)
    if passed or not re.search(r"\d+ failed", output):
        return "ENV_INVALID", 0, "", clean(output[-300:]), ""

    res = fix_loop(task["problem_statement"], path, test_args=test_args, runner=runner)

    gold_files = re.findall(r"^diff --git a/(\S+)", task["patch"], re.M)
    chosen = [os.path.relpath(p, path).replace("\\", "/") for p in res["files"]]
    right_file = any(g in chosen for g in gold_files)

    status = "SOLVED" if res["solved"] else "UNSOLVED"
    return status, res["attempts"], right_file, clean(res["error"][-200:]), res["patch"]


def main():
    tasks = load_tasks()
    os.makedirs("patches", exist_ok=True)

    finished = set()           # tasks that were really attempted; invalid ones may be retried
    if os.path.exists(RESULTS):
        with open(RESULTS, newline="", encoding="utf-8") as f:
            finished = {row["task"] for row in csv.DictReader(f)
                        if row["status"] in ("SOLVED", "UNSOLVED")}

    new_file = not os.path.exists(RESULTS)
    with open(RESULTS, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if new_file:
            writer.writerow(COLUMNS)

        for i in CHOSEN:
            task = tasks[i]
            tid = task["instance_id"]
            if tid in finished:
                print("Skipping (already done):", tid)
                continue

            print(f"\n===== {tid} (task {i}) =====")
            start, calls_before = time.time(), agent.stats["llm_calls"]
            try:
                status, attempts, right_file, note, patch = evaluate_task(task)
            except Exception as e:
                status, attempts, right_file, note, patch = "SETUP_ERROR", 0, "", clean(e), ""

            with open(os.path.join("patches", tid + ".txt"), "w", encoding="utf-8") as pf:
                pf.write(patch)

            row = [tid, status, attempts, round(time.time() - start),
                   agent.stats["llm_calls"] - calls_before, right_file, note]
            writer.writerow(row)
            f.flush()                      # saved after EVERY task
            print("RESULT:", row)
            time.sleep(PAUSE_BETWEEN_TASKS)


if __name__ == "__main__":
    main()