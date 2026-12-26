"""Run a nonbillable storage / graph smoke test inside the service image."""
from uuid import uuid4

from server import demo
from server.repositories import job_repository as jobs
from server.repositories import mysql_repository as db
from server.services.project_factory import open_project
from server.workers.task_worker import run_task


def main():
    db.migrate()
    demo.seed()
    p = open_project("selfcheck", uuid4().hex, provider="demo", register=True)
    for doc in p.library.catalog():
        print("Document state", doc["vector_state"])
    print("Matches", len(p.library.retrieve("sparse routing", mode="dense")["hits"]))
    assert p.assistant("a").preview("查找论文", use_model=False)["intent"] == "search"
    assert p.assistant("a").history()[0]["intent"] == "search"
    p.memory.remember("reference original material", "manual")
    task = "probe"
    jobs.new_job(p, task, p.inputs("sparse routing", demo.LOG, language="en"), "demo", "initial")
    row = jobs.state_for(p.stores.scope, task)
    run_task.run(row["job_id"], row["generation"])
    state = p.status(task)
    print(state["status"], state["reason"], state["budget"])
    if state["status"] != "completed":
        print({k:(n["status"],n.get("reason")) for k,n in state["nodes"].items()})
        print([(a["node"], a["status"]) for a in p.trace(task)["events"]])
        raise SystemExit(1)


if __name__ == "__main__":
    main()
