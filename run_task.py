import json
import os
import re
import shlex
import subprocess
import sys
from data import load_tasks
from agent import fix_loop

MODE = "docker"                  # "docker" or "venv" (venv = fallback with an older Python)
DOCKER_IMAGE = "python:3.9"
# tasks that need a newer Python than the default image
DOCKER_IMAGES = {
    "pallets__flask-4992": "python:3.11",
}
TASK_PYTHON = ["py", "-3.10"]    # only used when MODE = "venv"

# old projects need old versions of their helper libraries (set per task, not per project)
EXTRA_PINS = {
    "pallets__flask-4045": ["pytest<7.2", "werkzeug<2.1", "jinja2<3.1", "itsdangerous<2.1", "click<8.1"],
    "pallets__flask-4992": ["werkzeug<2.3", "pytest<8"],
}


def run(args, cwd=None, timeout=1800):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)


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


def prepare_repo(task):
    """Download the project at the buggy version and add the tests that check the fix."""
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
    pins = " ".join(shlex.quote(p) for p in EXTRA_PINS.get(task["instance_id"], []))
    script = ("test -f /env/.ready || (python -m venv /env && "
              f"/env/bin/pip install -q pytest -e . {pins} && touch /env/.ready)")
    print("Preparing the Docker environment (first time is slow)...")
    r = run(docker_prefix(path, task) + ["sh", "-c", script])
    if r.returncode:
        raise RuntimeError("docker install failed: " + (r.stdout + r.stderr)[-400:])


def make_docker_runner(task):
    def runner(path, test_args):
        cmd = docker_prefix(path, task) + ["/env/bin/python", "-m", "pytest", "-q", "--tb=short"] \
              + (test_args or [])
        try:
            r = run(cmd, timeout=600)
        except subprocess.TimeoutExpired:
            return False, "Tests timed out after 600 seconds."
        output = (r.stdout + r.stderr)[-4000:]
        return (r.returncode == 0 and " passed" in output), output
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
        _, out = base(path, reg)              # run on the UNFIXED code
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
    pins = EXTRA_PINS.get(task["instance_id"])
    if pins:
        run([py, "-m", "pip", "install", "-q"] + pins, cwd=path)
    return py


# ---------------- run one task ----------------
def run_one(task):
    path = prepare_repo(task)
    if MODE == "docker":
        setup_docker(path, task)
        result = fix_loop(task["problem_statement"], path,
                          test_args=build_test_args(task), runner=make_docker_runner(task, path))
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