"""Offline evaluation against manually labeled, expired captcha images."""
import argparse
import json
import time
from pathlib import Path
from service import Recognizer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    folder = Path(__file__).parent / "fixtures"
    labels = json.loads((folder / "labels.json").read_text(encoding="utf-8"))
    recognizer = Recognizer()
    results = []
    for name, expected in labels.items():
        started = time.monotonic()
        result = recognizer.recognize((folder / name).read_bytes())
        results.append({"sample": name, "expected": expected, **result,
                        "correct": result["text"] == expected,
                        "elapsed_ms": round((time.monotonic() - started) * 1000, 1)})
    report = {"samples": len(results), "correct_candidates": sum(r["correct"] for r in results),
              "recognized": sum(r["status"] == "recognized" for r in results),
              "recognized_wrong": sum(r["status"] == "recognized" and not r["correct"] for r in results),
              "needs_review": sum(r["status"] == "needs_review" for r in results),
              "unrecognized": sum(r["status"] == "unrecognized" for r in results), "results": results}
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    # A regression guard for this fixed corpus, not a population accuracy claim.
    if report["correct_candidates"] < 10 or report["recognized_wrong"]:
        raise SystemExit("OCR regression on fixed corpus")


if __name__ == "__main__":
    main()
