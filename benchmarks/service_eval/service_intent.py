"""Small live API evaluation. Only synthetic prompts are sent. No labels in the request."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from dotenv import dotenv_values
import requests

DATA = Path(__file__).with_name("http_intents.json")
HASH = "6e73418b99ee25983079c30eb19141eb6c48de5c278fa687abec3c05480e40d4"


def run(live):
    raw = DATA.read_bytes()
    if sha256(raw).hexdigest() != HASH:
        raise ValueError("Dataset changed")
    prompts = [(x['thread'], x['id'], x['text']) for x in json.loads(raw)]
    if len(prompts) != 12:
        raise ValueError("Unexpected size")
    project = "routing-" + uuid4().hex
    c = dotenv_values(DATA.parents[2] / ".paper.env", interpolate=False)
    url = "http://127.0.0.1:" + str(int(c["PAPER_HTTP_PORT"])) + "/api/chat"
    rows = []
    with requests.Session() as http:
        http.trust_env = False
        http.headers.update({"Authorization":"Bearer "+c["PAPER_API_TOKEN"],"X-Project":project})
        for thread, key, text in prompts:
            start = perf_counter()
            result = http.post(url, json={"thread": thread, "text": text, "use_model":live,
                               "confirm_cost": live}, timeout=100, allow_redirects=False)
            result.raise_for_status()
            turn = result.json()
            rows.append({"id":key,"elapsed_ms":round((perf_counter()-start)*1000,2),
                         **{name:turn[name] for name in ("intent","section","confidence","prompt",
                            "question","usage","source","reason","rewrite_source","rewrite_reason")}})
            print("Accepted", len(rows), result.status_code, turn["source"], flush=True)
            if live and turn["reason"] in ("authentication","invalid_request","unavailable"):
                raise RuntimeError("Provider unavailable")
    return {"input_hash": HASH,"project":project,"live":live,"predictions":rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path,required=True)
    parser.add_argument("--live", action="store_true", help="Use the configured paid endpoint (synthetic inputs only)")
    args = parser.parse_args()
    with args.output.open("x") as f:
        json.dump(run(args.live), f, ensure_ascii=False, indent=2)
