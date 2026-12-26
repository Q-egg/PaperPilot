"""Same protocol as retrieval.py, applied once to a separately judged unseen set."""
from pathlib import Path
import retrieval

if __name__ == "__main__":
    retrieval.DATA = Path(__file__).with_name("holdout.json")
    retrieval.DATA_SHA256 = "c71595b7158d894e9f85ce6c8ccbe2dd2ee492c1dfb6c652473a4ee0061fa725"
    retrieval.main()
