"""Run PR Bouncer's Gemini review with retries, then decide whether the pull request passes.

  pr_bouncer_review.py review <dir>        run the reviewer whose scripts are in <dir>
  pr_bouncer_review.py gate <threshold>    exit 0 only for a complete review below <threshold>

PR Bouncer asks Gemini twice without a pause and gives up, so "503, high demand" failed the
check. Here only that call is repeated, with growing waits. Retrying never changes a score:
it repeats a call that gave no usable answer. No answer in the end means no
review-result.json, and without a complete one the gate stays closed.
"""

import json
import os
import sys
import time
from pathlib import Path

RESULT = Path("review-result.json")
SCANS = Path("scan-results.json")
WAITS = (30, 60, 120)  # seconds between the four attempts

MISSING_KEY = (
    "GEMINI_API_KEY is empty. Dependabot pull requests don't get the Actions secrets: add the "
    "key under Settings > Secrets and variables > Dependabot as well."
)


def is_score(value) -> bool:
    return type(value) is int and 1 <= value <= 10


def review_problem(review) -> str | None:
    """Why a review can't be used, or None if it's fine."""
    if not isinstance(review, dict):
        return "the answer is not an object"
    if not is_score(review.get("risk_score")):
        return "risk_score is not a number from 1 to 10"
    if "existing_risk_score" in review and not is_score(review["existing_risk_score"]):
        return "existing_risk_score is not a number from 1 to 10"
    for key in (
        "critical_issues",
        "finding_evaluations",
        "existing_code_issues",
        "recommendations",
    ):
        items = review.get(key, [])
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            return f"{key} is not a list of objects"
    return None


def with_retries(call):
    """Wrap call_gemini: repeat it until it gives a usable review, or return None."""

    def call_with_retries(prompt):
        attempts = len(WAITS) + 1
        for attempt in range(1, attempts + 1):
            review = call(prompt)
            problem = "no answer" if review is None else review_problem(review)
            if problem is None:
                return review
            print(f"  Attempt {attempt} of {attempts}: {problem}", flush=True)
            if attempt < attempts:
                print(f"  Trying again in {WAITS[attempt - 1]}s", flush=True)
                time.sleep(WAITS[attempt - 1])
        return None

    return call_with_retries


def read_review() -> dict | None:
    """The saved review, or None if there is no complete one."""
    try:
        review = json.loads(RESULT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return review if review_problem(review) is None else None


def error(message: str) -> int:
    print(f"::error::{message}")
    return 1


def review(scripts_dir: str) -> int:
    RESULT.unlink(missing_ok=True)  # never trust one that was already there
    if not os.environ.get("GEMINI_API_KEY"):
        return error(MISSING_KEY)
    if not SCANS.is_file():
        return error("There are no scan results to review.")  # the reviewer would assume none
    sys.path.insert(0, str(Path(scripts_dir).resolve()))
    from gemini_pr_reviewer import PRSecurityReviewer

    reviewer = PRSecurityReviewer()
    reviewer.call_gemini = with_retries(reviewer.call_gemini)
    reviewer.run()
    if read_review() is None:
        RESULT.unlink(missing_ok=True)
        return error("Gemini gave no usable review. If it is overloaded, rerun this job later.")
    return 0


def gate(threshold: int) -> int:
    result = read_review()
    if result is None:
        return error("There is no complete review, so this pull request stays blocked.")
    score = result["risk_score"]
    # Anything not clearly marked as existing counts as new.
    critical = [i for i in result.get("critical_issues", []) if i.get("scope") != "EXISTING"]
    print(f"Risk score of new findings: {score}/10 (blocked from {threshold})")
    print(f"New critical issues: {len(critical)}")
    if score >= threshold or critical:
        return error("The security review found new issues that block this pull request.")
    print("Passed")
    return 0


def main(argv: list[str]) -> int:
    match argv[1:]:
        case ["review", scripts_dir]:
            return review(scripts_dir)
        case ["gate", threshold] if threshold.isdecimal() and 1 <= int(threshold) <= 10:
            return gate(int(threshold))
    print("usage: pr_bouncer_review.py review <dir> | gate <threshold 1-10>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
