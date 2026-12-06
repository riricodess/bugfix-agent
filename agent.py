import os
import re
import subprocess
import sys
import time
from dotenv import load_dotenv
from google import genai
import math
from collections import Counter

load_dotenv()
client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

MODEL = "gemini-3.5-flash-lite"   # change this if AI Studio shows a newer free model
MAX_FILE_CHARS = 60000            # don't send gigantic files
USE_PLAN = False                  # we turn this on later
SKIP_DIRS = {".git", "__pycache__", "venv", ".venv", "node_modules",
             "tests", "test", "docs", "build", "dist"}

stats = {"llm_calls": 0}          # counts AI calls (needed for the report later)

FORMAT_INSTRUCTIONS = """
Reply ONLY with one or more edit blocks in exactly this format:

### FILE: <path exactly as shown above>
<<<<<<< SEARCH
<exact lines from the current code that you want to replace, copied exactly, including indentation>
=======
<the new lines>
>>>>>>> REPLACE

Rules:
- The SEARCH text must appear exactly once in that file. Keep it short but unique.
- Do not use markdown code fences. Do not write any explanation.
"""

EDIT_RE = re.compile(
    r"### FILE: (.+?)\s*\n<<<<<<< SEARCH\n(.*?)\n=======\n(.*?)\n?>>>>>>> REPLACE",
    re.DOTALL,
)


# ---------- helper: talk to the AI ----------
def ask_llm(prompt, retries=4):
    for i in range(retries):
        try:
            stats["llm_calls"] += 1
            reply = client.models.generate_content(model=MODEL, contents=prompt)
            return reply.text or ""
        except Exception as e:
            wait = 20 * (i + 1)
            print(f"AI error ({str(e)[:80]}...). Waiting {wait}s then retrying")
            time.sleep(wait)
    raise RuntimeError("AI failed after several retries")


# ---------- helpers: list and read code files ----------
def list_py_files(repo_path):
    found = []
    for root, dirs, files in os.walk(repo_path):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name.endswith(".py") and not name.startswith("test_") \
               and not name.endswith("_test.py") and name != "conftest.py":
                found.append(os.path.join(root, name))
    return found


def read_file(path):
    with open(path, encoding="utf-8", errors="ignore") as f:
        return f.read()


# ---------- STEP 1: find the code (simple keyword count) ----------
def find_relevant_files(issue, repo_path, top_k=3):
    issue_words = set(re.findall(r"\w+", issue.lower()))
    scored = []
    for path in list_py_files(repo_path):
        file_words = set(re.findall(r"\w+", read_file(path).lower()))
        scored.append((len(issue_words & file_words), path))
    scored.sort(reverse=True)
    return [path for score, path in scored[:top_k]]


# ---------- optional planning step (we use it later) ----------
def generate_plan(issue, file_contents):
    code = "".join(f"### FILE: {p}\n{c[:MAX_FILE_CHARS]}\n\n" for p, c in file_contents.items())
    prompt = f"""A user reported this bug:

{issue}

Here is the related code:
{code}
Do NOT write code. In 3 to 5 plain sentences say: which file, which function,
what is wrong, and what change would fix it."""
    return ask_llm(prompt)


# ---------- STEP 2: ask the AI for a fix ----------
def generate_patch(issue, file_contents, plan=None, previous_patch=None, previous_error=None):
    code = ""
    for path, content in file_contents.items():
        code += f"### FILE: {path}\n{content[:MAX_FILE_CHARS]}\n\n"

    prompt = f"""You are an expert Python developer fixing a bug.

BUG REPORT:
{issue}

CODE:
{code}"""
    if plan:
        prompt += f"\nPLAN TO FOLLOW:\n{plan}\n"
    if previous_error:
        prompt += (f"\nYOUR PREVIOUS ATTEMPT:\n{previous_patch}\n\n"
                   f"It FAILED with this output:\n{previous_error}\n"
                   "Read the error carefully and try a different fix.\n")
    prompt += FORMAT_INSTRUCTIONS
    return ask_llm(prompt)


# ---------- STEP 3: apply the fix safely ----------
def _inside(repo_abs, full):
    try:
        return os.path.commonpath([repo_abs, full]) == repo_abs
    except ValueError:
        return False


def apply_patch(repo_path, patch, allowed=None):
    patch = patch.replace("\r\n", "\n")
    edits = EDIT_RE.findall(patch)
    if not edits:
        return False, "No valid SEARCH/REPLACE block found in your reply. Use the exact format requested."

    repo_abs = os.path.abspath(repo_path)
    new_contents = {}      # work in memory first, write to disk only if everything succeeds
    for rel, old, new in edits:
        rel = rel.strip().strip("`")
        full = os.path.abspath(rel)
        if not _inside(repo_abs, full):
            return False, f"Refusing to edit a file outside the repo: {rel}"
        if allowed is not None and full not in allowed:
            return False, f"You may only edit the files shown above, not: {rel}"
        if full not in new_contents:
            if not os.path.isfile(full):
                return False, f"File does not exist: {rel}"
            new_contents[full] = read_file(full)
        count = new_contents[full].count(old)
        if count != 1:
            return False, (f"In {rel} the SEARCH text was found {count} times, it must be exactly 1. "
                           "Copy it exactly from the code, including spaces and indentation.")
        new_contents[full] = new_contents[full].replace(old, new, 1)

    for full, text in new_contents.items():
        with open(full, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    return True, ""


# ---------- STEP 4: run the tests ----------
def run_tests(repo_path, python_exe=None, test_args=None):
    cmd = [python_exe or sys.executable, "-m", "pytest", "-x", "-q", "--tb=short"] + (test_args or [])
    try:
        r = subprocess.run(cmd, cwd=repo_path, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return False, "Tests timed out after 300 seconds."
    output = r.stdout + r.stderr
    return r.returncode == 0, output[-4000:]       # keep only the end, where the error is


# ---------- STEP 5: the retry loop ----------
def fix_loop(issue, repo_path, python_exe=None, test_args=None, max_tries=3):
    files = find_relevant_files(issue, repo_path)
    if not files:
        return {"patch": "", "solved": False, "attempts": 0, "files": [], "error": "no files found"}
    print("Files chosen:", [os.path.relpath(p, repo_path) for p in files])

    originals = {p: read_file(p) for p in files}
    allowed = {os.path.abspath(p) for p in files}
    repo_abs = os.path.abspath(repo_path)
    plan = generate_plan(issue, originals) if USE_PLAN else None

    def restore():
        for p, text in originals.items():
            with open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)

    patch, error = "", None
    for attempt in range(1, max_tries + 1):
        print(f"--- Attempt {attempt}/{max_tries} ---")
        restore()          # always start from the ORIGINAL code
        patch = generate_patch(issue, originals, plan=plan,
                               previous_patch=patch if error else None, previous_error=error)

        # if the AI asks for a real code file inside the repo that we did not show it,
        # allow it, and show it that file's real content on the next attempt
        for rel, _old, _new in EDIT_RE.findall(patch.replace("\r\n", "\n")):
            rel = rel.strip().strip("`")
            full = os.path.abspath(rel)
            if (full not in allowed and _inside(repo_abs, full) and os.path.isfile(full)
                    and full.endswith(".py") and not os.path.basename(full).startswith("test_")):
                originals[rel] = read_file(rel)
                allowed.add(full)
                print("Added a file the AI asked for:", rel)

        ok, msg = apply_patch(repo_path, patch, allowed)
        if not ok:
            error = "The patch could not be applied: " + msg
            print(error)
            continue
        passed, output = run_tests(repo_path, python_exe, test_args)
        if passed:
            print("TESTS PASSED")
            return {"patch": patch, "solved": True, "attempts": attempt, "files": list(originals), "error": ""}
        error = output
        print("Tests failed.")

    restore()              # leave the repo clean if we failed
    return {"patch": patch, "solved": False, "attempts": max_tries, "files": list(originals), "error": error[-300:]}