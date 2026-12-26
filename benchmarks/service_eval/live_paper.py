"""One short, synthetic paper through the real service. Explicitly opt into paid text inference."""
import argparse
import json
import sys
import time
from base64 import b64decode
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pymupdf
import requests
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from research_core.figures.chart_renderer import render_chart

LOG = "Baseline accuracy: 82%\nRouter accuracy: 91%"
CLAIM = "Sparse routing activates selected experts."


def execute():
    config = dotenv_values(ROOT / ".paper.env", interpolate=False)
    project = "research-eval-" + uuid4().hex[:12]
    url = f"http://127.0.0.1:{int(config['PAPER_HTTP_PORT'])}/api"
    with requests.Session() as http:
        http.trust_env = False
        http.headers.update({"Authorization": "Bearer "+config["PAPER_API_TOKEN"], "X-Project":project})
        def post(path, **kw):
            response = http.post(url + path, timeout=45, allow_redirects=False, **kw)
            response.raise_for_status()
            return response.json()

        def get(path):
            response = http.get(url+path,timeout=15, allow_redirects=False)
            response.raise_for_status()
            return response

        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((42,80),"Synthetic methods note")
            pdf.new_page().insert_text((42,80),CLAIM)
            source = pdf.tobytes(no_new_id=True)
        doc = post("/knowledge/upload", files={"file":("paper.pdf", source,"application/pdf")},
                   data={"doc_id":"RouterStudy","title":"Sparse Routing","author":"Test Author","year":"2025"})
        post("/memory",json={"text":"Explicitly state that this study uses synthetic examples.",
                            "source":"protocol","key":"study"})
        figure = render_chart({"kind":"bar","labels":["Baseline","Router"],
                   "series":[{"name":"Accuracy (%)","values":[82,91]}]},LOG,"16:9")
        asset = post("/figures/upload",files={"file":("accuracy.png",b64decode(figure),"image/png")},
                     data={"caption":"Validation accuracy"})
        start = time.monotonic()
        task = post("/tasks",json={
            "provider":"live","confirm_cost":True,"language":"en","task_id":"validation",
            "goal":"Draft a short synthetic research note comparing a router against a baseline. "
                   "Use the local paper on sparse routing. Limit each section to two short sentences.",
            "experimental_log":LOG, "online_search":False, "use_plotting":False, "figures":[asset],
            "constraints":[r'Only cite in Related Work. Quote the single exact source sentence with \cite{RouterStudy} before the period.',
                           "Do not claim statistical significance or invent architecture, sample sizes or other metrics."],
            "timeout":300, "max_rounds":1})
        path = "/tasks/" + task["task_id"]
        while task["status"] in ("queued","running") and time.monotonic() - start < 345:
            time.sleep(.6)
            task = get(path).json()
        result = get(path+"/result").json()
        response = {"project":project,"task":task,"source_state":doc["vector_state"],
                    "elapsed_s":round(time.monotonic()-start,3),"files":result["files"],
                    "section_count":len(result["sections"]), "issues":result["issues"],
                    "audit":[{k:v for k,v in row.items() if k in ("supported","exists","reason","cite_key")}
                            | {"page":(row.get("evidence") or {}).get("page")} for row in result["audit"]]}
        if "pdf" in result["files"]:
            data = get(path+"/files/pdf").content
            with pymupdf.open(stream=data,filetype="pdf") as paper:
                text = " ".join(p.get_text() for p in paper).split()
                response["pdf"]={"sha256":sha256(data).hexdigest(),"bytes":len(data),"pages":len(paper),
                                  "has_91":"91%" in "".join(text),"has_82":"82%" in "".join(text),
                                  "has_claim":CLAIM[:-1] in " ".join(text)}
        trace = get(path+"/trace").json()
        response["provider_calls"] = sum(e["event"]=="attempt" and e["kind"]=="model" for e in trace["events"])
        response["database_calls"] = sorted({e["provider"] for e in trace["events"] if e["kind"]=="database"})
        return response


if __name__ == "__main__":
    flags = argparse.ArgumentParser(description=__doc__)
    flags.add_argument("--live", action="store_true", required=True)
    flags.add_argument("--output", type=Path, required=True)
    args = flags.parse_args()
    with args.output.open("x") as stream:
        report = execute()
        json.dump(report, stream, indent=2, ensure_ascii=False)
    print(report["task"]["status"],report["section_count"],report["provider_calls"],report.get("pdf"))
