import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time
from data import load_tasks
from agent import fix_loop

MODE = "docker"                  # "docker" or "venv" (venv = fallback with an older Python)
DOCKER_IMAGE = "python:3.9"
# tasks that need a newer Python than the default image
DOCKER_IMAGES = {
    "pallets__flask-4992": "python:3.11",
}
TASK_PYTHON = ["py", "-3.10"]    # only used when MODE = "venv"
TEST_TIMEOUT = 1500              # seconds per test run (sympy test files are slow)
TIMEOUT_MARK = "TEST RUN TIMED OUT"

# old projects need old versions of their helper libraries (set per task)
EXTRA_PINS = {
    "pallets__flask-4045": ["pytest<7.2", "werkzeug<2.1", "jinja2<3.1", "itsdangerous<2.1", "click<8.1"],
    "pallets__flask-4992": ["werkzeug<2.3", "pytest<8"],
}

# pins applied to every task of a project (per-task pins above are added on top)
REPO_PINS = {
    "sympy/sympy": ["mpmath==1.3.0"],
}


def get_pins(task):
    return REPO_PINS.get(task["repo"], []) + EXTRA_PINS.get(task["instance_id"], [])


def run(args, cwd=None, timeout=1800):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def as_list(value):
    return json.loads(value) if isinstance(value, str) else list(value)


def build_test_args(task):
    """Which tests must pass after the fix."""
    ids = as_list(task["FAIL_TO_PASS"])
    if all("::" in t for t in ids):
        return ids
    # some projects (e.g. sympy) list bare test names: run the test files and filter by name
    files = re.findall(r"^diff --git a/(\S+) b/", task["test_patch"], re.M)
    files = [f for f in files if f.endswith(".py")]
    return files + ["-k", " or ".join(ids)]


def force_rmtree(p):
    """Delete a folder even if Windows marks some files as read-only (git does that)."""
    def onerror(func, path, exc_info):
        os.chmod(path, stat.S_IWRITE)
        func(path)
    shutil.rmtree(p, onerror=onerror)


def download_repo_once(repo, cache):
    """Download a project one time (with retries), and mark it as complete when done."""
    done = cache + ".done"
    if os.path.exists(done):
        return
    if os.path.exists(cache):
        force_rmtree(cache)                 # leftover from an interrupted download
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    print("Downloading the project once (can take several minutes)...")
    last = ""
    for attempt in range(1, 4):
        r = run(["git", "-c", "http.version=HTTP/1.1", "clone", "--bare",
                 f"https://github.com/{repo}.git", cache], timeout=3600)
        if r.returncode == 0:
            open(done, "w").close()
            return
        last = r.stderr[-300:]
        print(f"Download attempt {attempt} failed, trying again...")
        if os.path.exists(cache):
            force_rmtree(cache)
        time.sleep(10)
    raise RuntimeError("clone failed after 3 tries: " + last)


def prepare_repo(task):
    """Download the project at the buggy version and add the tests that check the fix."""
    path = os.path.join("workspace", task["instance_id"])
    os.makedirs("workspace", exist_ok=True)

    if not os.path.exists(path):
        # download each project only once, then make cheap local copies per task
        cache = os.path.join("workspace", "_cache", task["repo"].replace("/", "__"))
        download_repo_once(task["repo"], cache)
        r = run(["git", "clone", cache, path])
        if r.returncode:
            raise RuntimeError("local clone failed: " + r.stderr[-300:])

    print("Going back to the buggy version...")
    run(["git", "checkout", "-f", task["base_commit"]], cwd=path)
    run(["git", "reset", "--hard"], cwd=path)

    # files that the test patch creates may be left over from an earlier run: remove them first
    for m in re.finditer(r"^diff --git a/(\S+) b/\S+\nnew file mode", task["test_patch"], re.M):
        leftover = os.path.join(path, m.group(1))
        if os.path.exists(leftover):
            os.remove(leftover)

    patch_file = os.path.abspath(os.path.join("workspace", task["instance_id"] + ".test.patch"))
    with open(patch_file, "w", encoding="utf-8", newline="\n") as f:
        f.write(task["test_patch"])
    r = run(["git", "apply", patch_file], cwd=path)
    if r.returncode:
        r = run(["git", "apply", "--ignore-whitespace", patch_file], cwd=path)
    if r.returncode:
        print("WARNING: the test patch did NOT apply:", r.stderr[-300:])
    else:
        print("Test patch applied.")
    return path


# ---------------- DOCKER MODE ----------------
def docker_volume(task):
    return "env-" + task["instance_id"]


def docker_prefix(path, task):
    return ["docker", "run", "--rm",
            "-v", f"{os.path.abspath(path)}:/repo",
            "-v", f"{docker_volume(task)}:/env",
            "-w", "/repo", DOCKER_IMAGES.get(task["instance_id"], DOCKER_IMAGE)]


def setup_docker(path, task):
    if run(["docker", "info"], timeout=60).returncode:
        raise RuntimeError("Docker is not running. Open Docker Desktop and wait until the engine has started.")
    pins = " ".join(shlex.quote(p) for p in get_pins(task))
    script = ("test -f /env/.ready || (python -m venv /env && "
              f"/env/bin/pip install -q pytest -e . {pins} && touch /env/.ready)")
    print("Preparing the Docker environment (first time is slow)...")
    r = run(docker_prefix(path, task) + ["sh", "-c", script])
    if r.returncode:
        raise RuntimeError("docker install failed: " + (r.stdout + r.stderr)[-400:])


def make_docker_runner(task):
    def runner(path, test_args, keep=4000):
        cmd = docker_prefix(path, task) + ["/env/bin/python", "-m", "pytest", "-q", "--tb=short"] \
              + (test_args or [])
        try:
            r = run(cmd, timeout=TEST_TIMEOUT)
        except subprocess.TimeoutExpired:
            return False, f"{TIMEOUT_MARK} after {TEST_TIMEOUT} seconds."
        full = r.stdout + r.stderr
        # a skipped test is not a pass: there must be at least one real pass
        return (r.returncode == 0 and " passed" in full), full[-keep:]
    return runner


def regression_args(task):
    """Existing tests that must keep passing: the test files touched by the test patch."""
    files = re.findall(r"^diff --git a/(\S+) b/", task["test_patch"], re.M)
    return [f for f in files if f.endswith(".py") and os.path.basename(f).startswith("test_")]


def make_checked_runner(task, path):
    """Target tests must pass AND the existing tests of those files must not break."""
    base = make_docker_runner(task)
    reg = regression_args(task)

    known_bad = []
    if reg:
        _, out = base(path, reg, keep=100000)          # run on the UNFIXED code
        if TIMEOUT_MARK in out:
            print("Regression check SKIPPED for this task: its existing tests are too slow")
            reg = []
        else:
            known_bad = re.findall(r"^FAILED (\S+)", out, re.M)
            print(f"Regression check: {len(reg)} test file(s); "
                  f"{len(known_bad)} test(s) already fail before any fix and are ignored")
    extra = ["--deselect=" + x for x in known_bad]

    def runner(fix_path, test_args):
        passed, output = base(fix_path, test_args)
        if not passed or not reg:
            return passed, output
        ok, out2 = base(fix_path, reg + extra)
        if ok:
            return True, output
        return False, ("The target tests pass now, but your change BROKE other tests that passed "
                       "before. Fix the problem without breaking existing behaviour:\n" + out2)
    return runner


# ---------------- VENV MODE (fallback) ----------------
def venv_python(path):
    sub, exe = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    return os.path.abspath(os.path.join(path, ".venv", sub, exe))


def setup_venv(path, task):
    py = venv_python(path)
    if not os.path.exists(py):
        print("Creating a private Python environment...")
        r = run(TASK_PYTHON + ["-m", "venv", os.path.join(path, ".venv")])
        if r.returncode:
            raise RuntimeError("could not create the environment (is Python 3.10 installed?): " + r.stderr[-300:])
        run([py, "-m", "pip", "install", "-q", "pytest"], cwd=path)
        r = run([py, "-m", "pip", "install", "-q", "-e", "."], cwd=path)
        if r.returncode:
            raise RuntimeError("install failed: " + r.stderr[-300:])
    pins = get_pins(task)
    if pins:
        run([py, "-m", "pip", "install", "-q"] + pins, cwd=path)
    return py


# ---------------- run one task ----------------
def run_one(task):
    path = prepare_repo(task)
    if MODE == "docker":
        setup_docker(path, task)
        result = fix_loop(task["problem_statement"], path,
                          test_args=build_test_args(task), runner=make_checked_runner(task, path))
    else:
        py = setup_venv(path, task)
        result = fix_loop(task["problem_statement"], path,
                          python_exe=py, test_args=build_test_args(task))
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