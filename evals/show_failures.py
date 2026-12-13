"""Print the failed cases from a results file:  python -m evals.show_failures [file]
Defaults to the newest file in evals/results/."""
import json
import sys
from pathlib import Path

RESULTS = Path(__file__).parent / "results"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else max(RESULTS.glob("*.json"), key=lambda p: p.stat().st_mtime)
    data = json.loads(path.read_text(encoding="utf-8"))
    for r in data["results"]:
        if r["passed"]:
            continue
        bad = [k for k, v in r["checks"].items() if not v]
        print(f"\n=== {r['case']['id']}  failed {bad}")
        print("Q:    ", r["case"]["message"])
        print("Tools:", [t["name"] for t in r["tool_calls"]])
        if "facts" in bad:
            print("Wanted:", r["case"]["facts"])
            odd = sorted({c for c in r["reply"] if ord(c) > 127})
            print("Non-ASCII in reply:", [f"{c} U+{ord(c):04X}" for c in odd])
        print("Reply:", r["reply"])


if __name__ == "__main__":
    main()