import os
from agent import fix_loop

# build a tiny project that has a deliberate bug
os.makedirs("toy_repo", exist_ok=True)
with open("toy_repo/calculator.py", "w") as f:
    f.write("def add(a, b):\n    return a - b\n")
with open("toy_repo/test_calculator.py", "w") as f:
    f.write("from calculator import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n")

# the "bug report" a user would write
issue = "add(2, 3) returns -1 but it should return 5. The add function seems to be wrong."

# let the agent try to fix it
result = fix_loop(issue, "toy_repo")

print("Solved:", result["solved"], "| attempts:", result["attempts"])
print("calculator.py is now:")
print(open("toy_repo/calculator.py").read())