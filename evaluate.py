import csv
import os
import re
import time
import agent
from agent import fix_loop, QuotaExhausted
from data import load_tasks
from run_task import prepare_repo, setup_docker, make_checked_runner, build_test_args
import traceback

DEFAULT_TASKS = [147, 148, 149, 223, 230, 233, 244, 257, 267]
CHOSEN = ([int(x) for x in os.environ["TASKS"].split(",")]
          if os.environ.get("TASKS") else DEFAULT_TASKS)
PAUSE_BETWEEN_TASKS = 20     # seconds
MAX_CALLS = int(os.environ.get("MAX_CALLS", "100000"))   # stop before a task that would not fit

RESULTS = os.environ.get("RESULTS_FILE", "results.csv")
PATCH_DIR = os.path.join("patches", re.sub(r"[^A-Za-z0-9_.-]", "_", agent.MODEL))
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
    print("Model:", agent.MODEL, "| results file:", RESULTS, "| tasks:", CHOSEN)
    tasks = load_tasks()
    os.makedirs(PATCH_DIR, exist_ok=True)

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
            if agent.stats["llm_calls"] + 6 > MAX_CALLS:
                print(f"Stopping before {tid}: the call budget is nearly used "
                      f"({agent.stats['llm_calls']} of {MAX_CALLS}).")
                break
            print(f"\n===== {tid} (task {i}) =====")
            start, calls_before = time.time(), agent.stats["llm_calls"]
            try:
                status, attempts, right_file, note, patch = evaluate_task(task)
            except QuotaExhausted as e:
                print("\nAI QUOTA ERROR. Stopping. Full message from Google:\n", e)
                print("\nRun the same command again later; finished tasks are skipped.")
                break
            except Exception as e:
                traceback.print_exc()
                where = traceback.extract_tb(e.__traceback__)[-1]
                status, attempts, right_file, patch = "SETUP_ERROR", 0, "", ""
                note = clean(f"{e} [{os.path.basename(where.filename)}:{where.lineno}]")

            with open(os.path.join(PATCH_DIR, tid + ".txt"), "w", encoding="utf-8") as pf:
                pf.write(patch)

            row = [tid, status, attempts, round(time.time() - start),
                   agent.stats["llm_calls"] - calls_before, right_file, note]
            writer.writerow(row)
            f.flush()                      # saved after EVERY task
            print("RESULT:", row)
            time.sleep(PAUSE_BETWEEN_TASKS)


if __name__ == "__main__":
    main()