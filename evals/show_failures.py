"""Print cases from a results file:  python -m evals.show_failures [file] [--all]
Defaults to the failed cases in the newest file in evals/results/."""
import json
import sys
from pathlib import Path

RESULTS = Path(__file__).parent / "results"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    show_all = "--all" in sys.argv
    path = Path(args[0]) if args else max(RESULTS.glob("*.json"), key=lambda p: p.stat().st_mtime)
    data = json.loads(path.read_text(encoding="utf-8"))
    for r in data["results"]:
        if r["passed"] and not show_all:
            continue
        bad = [k for k, v in r["checks"].items() if not v]
        print(f"\n=== {r['case']['id']}  {'FAILED ' + str(bad) if bad else 'passed'}")
        print("Q:    ", r["case"]["message"])
        print("Tools:", [t["name"] for t in r["tool_calls"]])
        if r.get("guardrails"):
            print("Guardrails fired:", r["guardrails"])
        if "facts" in bad:
            print("Wanted:", r["case"]["facts"])
            odd = sorted({c for c in r["reply"] if ord(c) > 127})
            print("Non-ASCII in reply:", [f"{c} U+{ord(c):04X}" for c in odd])
        print("Reply:", r["reply"])


if __name__ == "__main__":
    main()