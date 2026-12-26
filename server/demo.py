"""Explicit offline gateway double. It cannot use a user's documents or provider credentials."""
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from research_core.agents.agent_registry import AgentRegistry
from research_core.common.hash_utils import scope_digest as digest
from research_core.manuscript import FIELDS
from research_core.runtime.reliability import call
from server.repositories.library_repository import MySQLLibrary
from server.repositories.mysql_repository import transaction

MODEL = "synthetic-routing-v1"
LOG = "Baseline accuracy: 82%\nRouter accuracy: 91%"
CLAIM = "Sparse routing activates selected experts."
REF = "DemoSparse"
QUERY = "Sparse routing"
USER = "demo-system"
PROJECT = "synthetic-citations-v1"


def seed():
    import pymupdf
    # Separate fixed reference scope. Never mix fictional sources into uploaded research.
    with transaction() as db:
        db.execute("INSERT IGNORE INTO paper_scopes VALUES (%s,%s,%s)", (digest(USER, PROJECT), USER, PROJECT))
    library = MySQLLibrary(USER, PROJECT)
    if library.documents():
        return
    with TemporaryDirectory() as work:
        path = Path(work) / "reference.pdf"
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((48, 80), "2. Results")
            pdf[0].insert_text((48, 132), CLAIM)
            pdf.save(path, no_new_id=True)
        library.index_pdf(path, doc_id=REF, title=QUERY, authors=["Test Author"], year=2025)


def predict(ctx, operation, private):
    def response():
        time.sleep(.09)
        if operation == "outline":
            return {"title": "Sparse Routing (Synthetic Example)",
                    "sections": {s: "Evaluate "+s for s in FIELDS},
                    "queries": [QUERY], "plotting_plan": [{"figure_id": "scores", "plot_type": "plot",
                      "title": "Accuracy", "objective": "Compare methods", "aspect_ratio": "16:9"}]}
        if operation == "plot":
            return {"caption": "Validation accuracy", "chart": {"kind": "bar",
                    "labels": ["Baseline", "Router"], "series": [{"name": "Accuracy (%)", "values": [82, 91]}]}}
        if operation == "review":
            return {"issues": []}
        if operation == "revise":
            return {"text": private["original"]}
        if operation != "write":
            raise ValueError("Unsupported demo operation")
        text = {
            "abstract": "We compare routing on a fixed synthetic validation set.",
            "introduction": "We examine the prediction accuracy of a sparse router.",
            "related": r"Sparse routing activates selected experts \cite{DemoSparse}.",
            "method": "A router selects a subset of available experts.",
            "experiments": r"Router accuracy was 91\%.",
            "conclusion": "The router achieved higher accuracy on this validation set.",
        }
        if ctx.inputs.get("demo_scenario") == "wrong_number":
            text["experiments"] = r"Router accuracy was 97\%."
        if ctx.inputs.get("demo_scenario") == "unsupported":
            text["related"] = r"Sparse routing activates every available expert \cite{DemoSparse}."
        return {"text": text[private["section"]]}
    return call("model", "demo", operation, response, model=MODEL, attempts=1)


def nodes():
    return AgentRegistry(ask=predict)
