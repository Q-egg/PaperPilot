"""Reconcile only the generated evaluation threads. Does not issue new inference."""
from pathlib import Path
from collections import defaultdict
import json
from dotenv import dotenv_values
import requests


def main():
    root = Path(__file__).resolve().parents[2]
    folder = root / "acceptance/service"
    config = dotenv_values(root / ".paper.env", interpolate=False)
    grouped = defaultdict(list)
    for item in json.loads(Path(__file__).with_name("http_intents.json").read_text()):
        grouped[item["thread"]].append(item)
    report = {}
    with requests.Session() as client:
        client.trust_env = False
        for mode in ("rules","live"):
            record = json.loads((folder/f"intent_{mode}.json").read_text())
            preds = {r["id"]:r for r in record["predictions"]}
            assert record["project"].startswith("routing-")
            output = {}
            for thread, rows in grouped.items():
                response = client.get(f"http://127.0.0.1:{int(config['PAPER_HTTP_PORT'])}/api/sessions/{thread}",
                    headers={"Authorization": "Bearer "+config["PAPER_API_TOKEN"], "X-Project": record["project"]},
                    allow_redirects=False, timeout=10)
                response.raise_for_status()
                actual = response.json()["turns"]
                assert len(rows)==len(actual)
                for turn, row in zip(actual,rows):
                    assert turn["original"] == row["text"]
                    assert turn["usage"]["trace_id"] == preds[row["id"]]["usage"]["trace_id"]
                    assert turn["intent"] == preds[row["id"]]["intent"]
                output[thread] = [{"id":r["id"],"trace_id":a["usage"]["trace_id"],"text_match":True}
                                  for a,r in zip(actual,rows)]
            report[mode] = {"project":record["project"],"threads":output}
    (folder/"session_check.json").write_text(json.dumps(report,indent=2))
    print("Both independent project histories match the 12 prompts and trace IDs.")


if __name__ == "__main__":
    main()
