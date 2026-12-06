import json
import os
import time
import urllib.request

CACHE = "swe_lite.json"
URL = ("https://datasets-server.huggingface.co/rows?dataset=princeton-nlp/SWE-bench_Lite"
       "&config=default&split=test&offset={offset}&length=100")


def load_tasks():
    """Returns the list of 300 SWE-bench Lite tasks (downloads once, then reads from a local file)."""
    if os.path.exists(CACHE):
        with open(CACHE, encoding="utf-8") as f:
            return json.load(f)

    tasks, offset = [], 0
    while True:
        data = None
        for attempt in range(4):
            try:
                with urllib.request.urlopen(URL.format(offset=offset), timeout=60) as r:
                    data = json.load(r)
                break
            except Exception as e:
                print("Download problem:", e, "- retrying")
                time.sleep(5 * (attempt + 1))
        if data is None:
            raise RuntimeError("Could not download the dataset. Check your internet and try again.")

        for item in data["rows"]:
            if item.get("truncated_cells"):
                print("Warning: some fields were cut off for", item["row"]["instance_id"])
            tasks.append(item["row"])
        offset += 100
        if offset >= data["num_rows_total"]:
            break

    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(tasks, f)
    return tasks