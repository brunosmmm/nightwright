"""Write the task list to other formats."""
import csv


def to_csv(tasks, out):
    writer = csv.writer(out)
    writer.writerow(["id", "title", "done"])
    for task in tasks:
        writer.writerow([task["id"], task["title"], task["done"]])
