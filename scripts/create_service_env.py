"""Create local-only Compose credentials once. Never print tokens or replace a live database password."""
import os
import json
from pathlib import Path
from secrets import token_hex

path = Path(__file__).resolve().parents[1] / ".paper.env"
if __name__ == "__main__" and not path.exists():
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), "w") as env:
        for key in ("PAPER_DB_PASSWORD", "MYSQL_ROOT_PASSWORD", "PAPER_REDIS_PASSWORD", "PAPER_API_TOKEN"):
            print(key + "=" + token_hex(24), file=env)
        print("PAPER_HTTP_PORT=18080", file=env)
        print("PAPER_EXTRA_USERS='" + json.dumps({"verification": token_hex(24)}) + "'", file=env)
        print("PAPER_ALLOW_LIVE=1", file=env)
    print("Created local credentials in .paper.env")
elif __name__ == "__main__":
    print("Keeping existing .paper.env")
