#!/usr/bin/env python3
"""Publish the Turtle files of a scenario to SEGB.

By default it is a dry run: it validates each file with POST /ttl/validate and sends NOTHING.
To really send, pass --send; it checks GET /healthz/ready first. Each upload adds an entry to /history,
so sending twice duplicates the audit trail: send the scenario only once.

Standard library only.

Optional environment variables:
  SEGB_URL    backend URL (default http://localhost:5000)
  SEGB_TOKEN  Bearer token, only if authentication is enabled. It is never printed.

Usage:
    python3 publish_scenario.py                            # dry run: validates ttl/scenario/*.ttl (next to this script)
    python3 publish_scenario.py --send                     # validates and sends, one log per file
    python3 publish_scenario.py --folder other             # uses ttl/other/
    python3 publish_scenario.py --send --skip-validation   # with a logger token (validating needs admin)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


def call(base_url: str, path: str, payload: dict | None, token: str | None) -> tuple[int, dict | str]:
    """Call the API (GET without a payload, POST JSON with one). Return (HTTP code, body).

    Code 0 means there was no answer (no connection or timeout).
    """
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        base_url.rstrip("/") + path,
        data=None if payload is None else json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="GET" if payload is None else "POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
            code = resp.status
    except urllib.error.HTTPError as exc:
        body, code = exc.read().decode("utf-8"), exc.code
    except OSError as exc:  # covers URLError, dropped connection and timeout
        return 0, f"No answer from {base_url}: {getattr(exc, 'reason', exc)}"
    try:
        return code, json.loads(body)
    except json.JSONDecodeError:
        return code, body


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default=os.environ.get("SEGB_URL", "http://localhost:5000"),
                        help="backend URL")
    parser.add_argument("--folder", default="scenario",
                        help="subfolder of ttl/ with the files (sent in alphabetical order)")
    parser.add_argument("--user", default="demo_user",
                        help="'user' value sent to the API")
    parser.add_argument("--skip-validation", action="store_true",
                        help="do not call /ttl/validate (needs role admin); to publish with a logger token")
    parser.add_argument("--send", action="store_true",
                        help="really send (without it, a dry run)")
    args = parser.parse_args()

    token = os.getenv("SEGB_TOKEN")  # never printed
    folder = Path(__file__).resolve().parent / "ttl" / args.folder
    files = sorted(folder.glob("*.ttl"))
    if not files:
        sys.exit(f"No .ttl files in {folder}")

    print(f"Mode: {'REAL SEND' if args.send else 'dry run (nothing is sent)'} | API: {args.url}")
    all_valid = True
    total = 0
    if args.skip_validation:
        print("Not validated: " + ", ".join(f.name for f in files))
    for f in [] if args.skip_validation else files:
        ttl = f.read_text(encoding="utf-8")
        code, body = call(args.url, "/ttl/validate", {"ttl_content": ttl, "user": args.user}, token)
        if code == 0:
            sys.exit(f"{body}. Is the stack up? Try GET /healthz/ready.")
        if code in (401, 403):
            sys.exit(f"{f.name}: HTTP {code}. /ttl/validate needs role admin; check your token. "
                     "With a logger token you can publish using --skip-validation.")
        if code != 200 or not isinstance(body, dict):
            # Broken Turtle does NOT get here: it returns 200 with valid=false and TTL_SYNTAX_ERROR.
            sys.exit(f"{f.name}: validation did not return the expected format (HTTP {code}). Response: {body}")
        issues = body.get("issues", [])
        total += body.get("triple_count", 0)
        print(f"- {f.name}: valid={body.get('valid')} triples={body.get('triple_count')} "
              f"errors={sum(i.get('severity') == 'error' for i in issues)} "
              f"warnings={sum(i.get('severity') == 'warning' for i in issues)}")
        for i in issues:
            print(f"    [{i.get('severity')}] {i.get('code', '?')}: {i.get('message', '')}")
        all_valid &= bool(body.get("valid"))

    if not args.skip_validation:
        print(f"Total: {len(files)} files, {total} triples (added up per file).")
    if not all_valid:
        print("There are validation errors: nothing is sent.")
        return 1
    if not args.send:
        print("Dry run finished. Add --send to publish (only once).")
        return 0

    code, body = call(args.url, "/healthz/ready", None, token)
    if code != 200 or not isinstance(body, dict) or not body.get("ready"):
        print(f"The backend is not ready (HTTP {code}): {body}. Nothing is sent.")
        return 1

    sent: list[str] = []
    for f in files:
        code, body = call(args.url, "/ttl", {"ttl_content": f.read_text(encoding="utf-8"), "user": args.user}, token)
        print(f"- POST /ttl {f.name}: HTTP {code}")
        if code != 201 or not isinstance(body, dict):
            print(f"  Details: {body}")
            if code == 429:
                print("  Another transaction was in progress: this file was not inserted and can be retried.")
            elif code == 0:
                print("  No answer: it is unknown whether it was inserted. Check GET /history before retrying.")
            print(f"  Sent before the failure: {sent or 'none'}. "
                  "Do not send those again: you would duplicate their /history entry.")
            if sent:
                print("  To send only the missing ones, copy them to another subfolder of ttl/ and use --folder.")
            return 1
        print(f"  log_id: {body.get('log_id')}")
        sent.append(f.name)
    print("Sent. Write down the log_id values and check the audit trail with GET /history.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
