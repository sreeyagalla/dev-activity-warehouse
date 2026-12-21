"""CLI: python -m assistant "how many active developers were there on 2026-12-03?"

Flags: --router rules|llm|auto (default: auto = LLM only if credentials are set), --json, --sql
"""

import argparse
import json
import sys

from .engine import ask, connect, make_router


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m assistant")
    p.add_argument("question", nargs="+")
    p.add_argument("--router", default=None, choices=["rules", "llm", "auto"])
    p.add_argument("--json", action="store_true", help="print the full answer record as JSON")
    p.add_argument("--sql", action="store_true", help="also print the SQL that produced the answer")
    args = p.parse_args(argv)

    con = connect()
    try:
        answer = ask(" ".join(args.question), con, router=make_router(args.router))
    finally:
        con.close()

    if args.json:
        print(json.dumps(answer.to_dict(), indent=2, default=str))
        return 0
    print(answer.text)
    if answer.status == "answered":
        print(f"\n[{answer.intent} via {answer.router} router | source: {', '.join(answer.source_models)}]")
        for c in answer.caveats:
            print(f"  note: {c}")
        if args.sql:
            for s in answer.sql:
                print(f"\n{s}")
    else:
        print(f"\n[refused: {answer.refusal_code} | {answer.router} router]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
