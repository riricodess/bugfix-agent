from data import load_tasks

tasks = load_tasks()
print("Total tasks:", len(tasks))

with open("tasks.txt", "w", encoding="utf-8") as f:
    for i, t in enumerate(tasks):
        f.write(f"{i}\t{t['instance_id']}\t{len(t['problem_statement'])} chars\n")

print("\nExample bug report (task 0):\n")
print(tasks[0]["problem_statement"][:600])