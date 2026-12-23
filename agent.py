import os
import re
import subprocess
import sys
import time
import math
from collections import Counter
from dotenv import load_dotenv
from google import genai

load_dotenv()
client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

MODEL = os.environ.get("MODEL", "gemini-3.5-flash-lite")   # can be switched from the terminal
MAX_FILE_CHARS = 60000            # don't send gigantic files
USE_PLAN = True                   # the AI writes a short plan before the fix
SKIP_DIRS = {".git", "__pycache__", "venv", ".venv", "node_modules",
             "tests", "test", "docs", "build", "dist"}

stats = {"llm_calls": 0}          # counts AI calls (needed for the report)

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

CODING_RULES = """
Guidelines for the fix:
- Fix the root cause with the smallest sensible change.
- Reject invalid input by raising a proper exception (usually ValueError or TypeError).
  Never use assert for this: asserts can be switched off and tests expect real exceptions.
- Follow the style and conventions already used in the surrounding code.
- The tests are the specification: if a test failure mentions a specific argument, function
  or exception name, your code must use exactly that name.
"""

EDIT_RE = re.compile(
    r"### FILE: (.+?)\s*\n<<<<<<< SEARCH\n(.*?)\n=======\n(.*?)\n?>>>>>>> REPLACE",
    re.DOTALL,
)


# ---------- helper: talk to the AI (spaced out, stops cleanly on a daily limit) ----------
class QuotaExhausted(Exception):
    pass


MIN_GAP = float(os.environ.get("MIN_GAP", "15"))   # seconds between AI calls
_last_call = [0.0]


def ask_llm(prompt, retries=6):
    for i in range(retries):
        gap = MIN_GAP - (time.time() - _last_call[0])
        if gap > 0:
            time.sleep(gap)
        try:
            stats["llm_calls"] += 1
            _last_call[0] = time.time()
            reply = client.models.generate_content(model=MODEL, contents=prompt)
            return reply.text or ""
        except Exception as e:
            msg = str(e)
            if "PerDay" in msg or "per day" in msg.lower():
                raise QuotaExhausted(msg[:1500])
            wait = 30 * (i + 1)
            print(f"AI error ({msg[:80]}...). Waiting {wait}s then retrying")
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


# ---------- STEP 1: find the code (BM25 keyword ranking, plain Python) ----------
def _tokenize(text):
    tokens = []
    for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text):
        w = w.lower()
        for part in [w] + w.split("_"):
            if part:
                if len(part) > 3 and part.endswith("s"):
                    part = part[:-1]          # "blueprints" and "blueprint" now match
                tokens.append(part)
    return tokens


def find_relevant_files(issue, repo_path, top_k=5):
    paths = list_py_files(repo_path)
    if not paths:
        return []

    docs = []
    for p in paths:
        rel = os.path.relpath(p, repo_path)
        # file and folder names are repeated so they count for more
        docs.append(_tokenize((rel + " ") * 5 + read_file(p)))

    n = len(docs)
    avg_len = sum(len(d) for d in docs) / n
    doc_freq = Counter()
    for d in docs:
        doc_freq.update(set(d))

    query = set(_tokenize(issue))
    k1, b = 1.5, 0.75
    scored = []
    for path, d in zip(paths, docs):
        counts = Counter(d)
        score = 0.0
        for term in query:
            if term in counts:
                idf = math.log(1 + (n - doc_freq[term] + 0.5) / (doc_freq[term] + 0.5))
                f = counts[term]
                score += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * len(d) / avg_len))
        scored.append((score, path))
    scored.sort(reverse=True)
    return [path for score, path in scored[:top_k]]


# ---------- planning step ----------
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
def key_errors(output):
    """Pick out the most informative lines of a pytest failure (the ones starting with 'E ')."""
    lines = [l.strip() for l in output.split("\n") if l.startswith("E ")]
    return "\n".join(lines[:8])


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
                   f"It FAILED with this output:\n{previous_error}\n")
        key = key_errors(previous_error)
        if key:
            prompt += f"\nMOST IMPORTANT LINES OF THE FAILURE:\n{key}\n"
        prompt += ("\nImportant: your new reply is applied to the ORIGINAL code above, NOT on top of "
                   "your previous attempt, so include every part of the previous attempt that was "
                   "correct. If the same error message appears again, your previous idea was wrong: "
                   "do not repeat it. Use the exact names (arguments, functions, exceptions) shown "
                   "in the failure output instead of names you invented.\n")
    prompt += CODING_RULES + FORMAT_INSTRUCTIONS
    return ask_llm(prompt)


# ---------- STEP 3: apply the fix safely ----------
def _inside(repo_abs, full):
    try:
        return os.path.commonpath([repo_abs, full]) == repo_abs
    except ValueError:
        return False


def _loose_replace(text, old, new):
    """Like text.replace(old, new) but ignores differences in leading/trailing spaces per line."""
    t_lines = text.split("\n")
    old_lines = old.strip("\n").split("\n")
    o_clean = [l.strip() for l in old_lines]
    n = len(o_clean)
    if not any(o_clean):
        return None
    hits = [i for i in range(len(t_lines) - n + 1)
            if [l.strip() for l in t_lines[i:i + n]] == o_clean]
    if len(hits) != 1:
        return None
    i = hits[0]
    # fix the indentation of the new lines if the AI got it wrong
    file_indent = len(t_lines[i]) - len(t_lines[i].lstrip())
    ai_indent = len(old_lines[0]) - len(old_lines[0].lstrip())
    shift = file_indent - ai_indent
    fixed = []
    for line in new.strip("\n").split("\n"):
        if not line.strip():
            fixed.append(line)
        elif shift > 0:
            fixed.append(" " * shift + line)
        elif shift < 0:
            remove = min(-shift, len(line) - len(line.lstrip()))
            fixed.append(line[remove:])
        else:
            fixed.append(line)
    return "\n".join(t_lines[:i] + fixed + t_lines[i + n:])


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

        text = new_contents[full]
        count = text.count(old)
        if count == 1:
            new_contents[full] = text.replace(old, new, 1)
            continue
        loose = _loose_replace(text, old, new) if count == 0 else None
        if loose is None:
            return False, (f"In {rel} the SEARCH text was found {count} times, it must be exactly 1. "
                           "Copy it exactly from the code, including spaces and indentation.")
        new_contents[full] = loose

    for full, text in new_contents.items():
        with open(full, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    return True, ""


# ---------- STEP 4: run the tests (used by the toy demo; tasks use a Docker runner) ----------
def run_tests(repo_path, python_exe=None, test_args=None):
    cmd = [python_exe or sys.executable, "-m", "pytest", "-x", "-q", "--tb=short"] + (test_args or [])
    try:
        r = subprocess.run(cmd, cwd=repo_path, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return False, "Tests timed out after 300 seconds."
    output = r.stdout + r.stderr
    return r.returncode == 0, output[-4000:]       # keep only the end, where the error is


# ---------- STEP 5: the retry loop ----------
def fix_loop(issue, repo_path, python_exe=None, test_args=None, max_tries=3, runner=None):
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
        print("AI's proposed fix:")
        print(patch[:1500])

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

        if runner:
            passed, output = runner(repo_path, test_args)
        else:
            passed, output = run_tests(repo_path, python_exe, test_args)

        if passed:
            print("TESTS PASSED")
            return {"patch": patch, "solved": True, "attempts": attempt,
                    "files": list(originals), "error": ""}

        error = output
        print("Tests failed. End of the test output:")
        print(output[-1500:])

    restore()              # leave the repo clean if we failed
    return {"patch": patch, "solved": False, "attempts": max_tries,
            "files": list(originals), "error": error[-300:]}