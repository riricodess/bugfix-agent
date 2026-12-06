import json
import os
import re
import subprocess
import sys
from data import load_tasks
from agent import fix_loop

# old projects need old versions of their helper libraries
EXTRA_PINS = {
    "pallets/flask": ["werkzeug<2.1", "jinja2<3.1", "itsdangerous<2.1", "click<8.1"],
}

def run(args, cwd=None, timeout=1800):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)


def as_list(value):
    return json.loads(value) if isinstance(value, str) else list(value)


def venv_python(path):
    sub, exe = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    return os.path.abspath(os.path.join(path, ".venv", sub, exe))


def build_test_args(task):
    """Which tests must pass after the fix."""
    ids = as_list(task["FAIL_TO_PASS"])
    if all("::" in t for t in ids):
        return ids
    # some projects (e.g. sympy) list bare test names: run the test files and filter by name
    files = re.findall(r"^diff --git a/(\S+) b/", task["test_patch"], re.M)
    files = [f for f in files if f.endswith(".py")]
    return files + ["-k", " or ".join(ids)]


def setup_task(task):
    """Download the project at the buggy version and prepare it."""
    path = os.path.join("workspace", task["instance_id"])
    os.makedirs("workspace", exist_ok=True)

    if not os.path.exists(path):
        print("Downloading the project (can take a few minutes)...")
        r = run(["git", "clone", f"https://github.com/{task['repo']}.git", path])
        if r.returncode:
            raise RuntimeError("clone failed: " + r.stderr[-300:])

    print("Going back to the buggy version...")
    run(["git", "checkout", "-f", task["base_commit"]], cwd=path)
    run(["git", "reset", "--hard"], cwd=path)

    # add the tests that check whether the bug is fixed
    patch_file = os.path.abspath(os.path.join("workspace", task["instance_id"] + ".test.patch"))
    with open(patch_file, "w", encoding="utf-8", newline="\n") as f:
        f.write(task["test_patch"])
    run(["git", "apply", patch_file], cwd=path)

    py = venv_python(path)
    if not os.path.exists(py):
        print("Creating a private Python environment and installing the project...")
        run([sys.executable, "-m", "venv", os.path.join(path, ".venv")])
        run([py, "-m", "pip", "install", "-q", "pytest"], cwd=path)
        r = run([py, "-m", "pip", "install", "-q", "-e", "."], cwd=path)
        if r.returncode:
            raise RuntimeError("install failed: " + r.stderr[-300:])
    pins = EXTRA_PINS.get(task["repo"])
    if pins:
        print("Installing compatible versions of helper libraries...")
        r = run([py, "-m", "pip", "install", "-q"] + pins, cwd=path)
        if r.returncode:
            raise RuntimeError("pinning failed: " + r.stderr[-300:])
    return path, py


def run_one(task):
    path, py = setup_task(task)
    print("Running the agent...")
    result = fix_loop(task["problem_statement"], path, python_exe=py, test_args=build_test_args(task))
    result["repo_path"] = path
    return result


if __name__ == "__main__":
    tasks = load_tasks()
    task = tasks[int(sys.argv[1])]
    print("Task:", task["instance_id"])
    res = run_one(task)
    print("Solved:", res["solved"], "| attempts:", res["attempts"])
    if not res["solved"]:
        print("Last error:", res["error"])