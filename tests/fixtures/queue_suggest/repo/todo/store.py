"""Tasks in a JSON file."""
import json
from pathlib import Path


def load(path):
    p = Path(path)
    return json.loads(p.read_text()) if p.exists() else []


def save(path, tasks):
    Path(path).write_text(json.dumps(tasks, indent=2))


def add(path, title):
    if not title.strip():
        raise ValueError("a task needs a title")
    tasks = load(path)
    tasks.append({"id": len(tasks) + 1, "title": title.strip(), "done": False})
    save(path, tasks)
    return tasks[-1]


def mark_done(path, task_id):
    tasks = load(path)
    for task in tasks:
        if task["id"] == task_id:
            task["done"] = True
            save(path, tasks)
            return task
    raise KeyError(task_id)
