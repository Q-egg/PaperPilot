"""Exercise the real manual correction endpoint on a paused synthetic test only."""
from hashlib import sha256
import argparse
import json
from pathlib import Path
import re
import time

from dotenv import dotenv_values
import requests
import pymupdf

ROOT = Path(__file__).resolve().parents[2]
SOURCE = "Sparse routing activates selected experts."


def replay(original, *, quoted=False, inside=False):
    project = original["project"]
    if not re.fullmatch(r"research-eval-[a-f0-9]{12}", project):
        raise ValueError("Only synthetic live_paper jobs are accepted.")
    c = dotenv_values(ROOT/".paper.env", interpolate=False)
    url = f"http://127.0.0.1:{int(c['PAPER_HTTP_PORT'])}/api/tasks/validation"
    with requests.Session() as client:
        client.trust_env = False
        client.headers.update({"Authorization":"Bearer "+c["PAPER_API_TOKEN"], "X-Project":project})

        def send(path="", body=None, raw=False):
            res = client.request("GET" if body is None else "POST", url+path, json=body,
                                 timeout=15, allow_redirects=False)
            res.raise_for_status()
            return res.content if raw else res.json()

        current = send()
        first = send("/result")
        offset = 4 if inside else 2 if quoted else 0
        if current["status"] != "paused" or current["epoch"] != original["task"]["epoch"] + offset:
            raise ValueError("Job changed, cannot apply a fixture correction.")
        if first["plan"]["experimental_log"] != "Baseline accuracy: 82%\nRouter accuracy: 91%":
            raise ValueError("Unexpected experiment log")
        if not any(row.get("cite_key") == "RouterStudy" and row["section"] == "related"
                   and row["supported"] == quoted and (row.get("evidence") or {}).get("text") == SOURCE
                   for row in first["audit"]):
            raise ValueError("Expected evidence not found")
        body = f'"{SOURCE[:-1]}"' if quoted else SOURCE[:-1]
        fixed = body + r" \cite{RouterStudy}."
        if inside:
            fixed = '"' + SOURCE[:-1] + r' \cite{RouterStudy}."'
        prior = sum(e["event"] == "attempt" and e["kind"]=="model" for e in send("/trace")["events"])
        revision = send("/edit", {"version":current["plan_version"],"expected_epoch":current["epoch"],
                                 "manual":{"related":fixed}, "note":"合成样稿测试。按第二页原句修正错引。"})
        start = time.monotonic()
        result = send("/resume", {"version":revision["plan_version"], "expected_epoch":revision["epoch"]})
        while result["status"] in ("running","queued") and time.monotonic()-start < 345:
            time.sleep(.5)
            result = send()
        final = send("/result")
        trace = send("/trace")
        count = sum(e["event"] == "attempt" and e["kind"]=="model" for e in trace["events"])
        report = dict(status=result["status"],project=project,plan_version=final["plan_version"],
                      reason=result["reason"], manual_section="related", manual_approval=False,
                      section_count=len(final["sections"]), corrected=final["sections"].get("related")==fixed,
                      unchanged=[k for k, body in first["sections"].items() if k!="related"
                                 and final["sections"].get(k)==body],
                      audit=[{"supported":r["supported"],"reason":r["reason"],"page":(r.get("evidence") or {}).get("page")}
                             for r in final["audit"]], files=final["files"], budget=final["budget"],
                      additional_model_calls=count-prior,provider_calls_total=count,
                      elapsed_s=round(time.monotonic()-start,3))
        if "pdf" in final["files"]:
            data=send("/files/pdf",raw=True)
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                content=" ".join(" ".join(p.get_text() for p in pdf).split())
                report["pdf"]={"pages":len(pdf),"bytes":len(data),"sha256":sha256(data).hexdigest(),
                               "correct_claim":SOURCE[:-1] in content,
                               "has_82":"82%" in content.replace(" ",""),"has_91":"91%" in content.replace(" ","")}
        return report


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--initial", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live", required=True, action="store_true")
    parser.add_argument("--quoted", action="store_true", help="Correct explicit quotation formatting after source match")
    parser.add_argument("--inside", action="store_true", help="Use citation and punctuation inside quotation marks")
    args=parser.parse_args()
    with args.output.open("x") as stream:
        report=replay(json.loads(args.initial.read_bytes()), quoted=args.quoted or args.inside, inside=args.inside)
        json.dump(report,stream,indent=2,ensure_ascii=False)
    print(report["status"],report["additional_model_calls"], report.get("pdf"))
