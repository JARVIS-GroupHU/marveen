#!/usr/bin/env python3
"""
Export one calendar day's Telegram (or other channel) conversation -- inbound
messages and outbound reply/react/edit_message calls -- into a single
human-readable file.

Why: the Telegram Bot API gives no history/search, and the dashboard's
/api/agents/<name>/conversation endpoint only reads the NEWEST session
transcript, so a day that spans a session restart or sat earlier in an older
file is invisible to it. This script walks EVERY session transcript for the
agent (same discovery as search-channel-history.py) and filters by local
calendar day instead of by keyword.

Usage:
  export-channel-day.py YYYY-MM-DD [--agent NAME] [--tz-offset HOURS] [--out PATH]

  --agent NAME       Which agent's transcripts to read (default: main agent,
                     same discovery as search-channel-history.py --main-only).
  --tz-offset HOURS  Local UTC offset to bucket timestamps by calendar day
                     (default: 2, i.e. CEST/Europe-Budapest in DST).
  --out PATH         Output file (default: stdout).
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = os.path.expanduser("~")
CHANNEL_RE = re.compile(r"<channel\b[^>]*>([\s\S]*?)</channel>")
ATTR_RE = re.compile(r'(\w+)="([^"]*)"')


def main_agent_transcripts() -> list[str]:
    files: list[str] = []
    for base in (os.path.join(REPO_ROOT, ".channels-config"), os.path.join(HOME, ".claude")):
        files += glob.glob(os.path.join(base, "projects", "*", "*.jsonl"))
    return files


def agent_transcripts(name: str) -> list[str]:
    return glob.glob(os.path.join(HOME, ".claude", name, "projects", "*", "*.jsonl"))


def parse_ts(ts: str) -> datetime | None:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def local_day(ts: datetime, tz_offset: float) -> str:
    local = ts + timedelta(hours=tz_offset)
    return local.strftime("%Y-%m-%d")


def local_hhmm(ts: datetime, tz_offset: float) -> str:
    local = ts + timedelta(hours=tz_offset)
    return local.strftime("%H:%M")


def build_error_map(lines: list[str]) -> dict[str, bool]:
    """tool_use_id -> True if its tool_result came back is_error (e.g. the
    outgoing-copy-gate PreToolUse hook blocked a reply/edit before it ever
    reached Telegram). Without this, a rejected-then-corrected send looks
    like the same message was sent twice."""
    errors: dict[str, bool] = {}
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        msg = obj.get("message")
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                tid = block.get("tool_use_id")
                if tid:
                    errors[tid] = bool(block.get("is_error"))
    return errors


def extract_entries(path: str, want_day: str, tz_offset: float) -> list[dict]:
    out: list[dict] = []
    try:
        with open(path, encoding="utf-8") as f:
            raw_lines = f.readlines()
        error_map = build_error_map(raw_lines)
        for line in raw_lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                ts_raw = obj.get("timestamp")
                ts = parse_ts(ts_raw) if isinstance(ts_raw, str) else None
                if ts is None or local_day(ts, tz_offset) != want_day:
                    continue
                msg = obj.get("message")
                if not isinstance(msg, dict):
                    continue
                role = msg.get("role")
                content = msg.get("content")

                if role == "user" and isinstance(content, str) and "<channel" in content:
                    for m in CHANNEL_RE.finditer(content):
                        attrs = dict(ATTR_RE.findall(m.group(0)[: m.group(0).find(">") + 1]))
                        inner = m.group(1).strip()
                        if inner:
                            out.append({
                                "ts": ts, "hhmm": local_hhmm(ts, tz_offset),
                                "kind": "in", "user": attrs.get("user", "?"), "text": inner,
                            })
                    continue

                if role == "assistant" and isinstance(content, list):
                    for block in content:
                        if not isinstance(block, dict) or block.get("type") != "tool_use":
                            continue
                        name = block.get("name", "")
                        if error_map.get(block.get("id"), False):
                            continue  # blocked by a PreToolUse hook -- never reached the channel
                        inp = block.get("input") if isinstance(block.get("input"), dict) else {}
                        if name.endswith("telegram__reply"):
                            txt = inp.get("text", "")
                            if txt:
                                out.append({"ts": ts, "hhmm": local_hhmm(ts, tz_offset), "kind": "out", "label": "válasz", "text": txt})
                        elif name.endswith("telegram__edit_message"):
                            txt = inp.get("text", "")
                            if txt:
                                out.append({"ts": ts, "hhmm": local_hhmm(ts, tz_offset), "kind": "out", "label": "szerkesztés", "text": txt})
                        elif name.endswith("telegram__react"):
                            emoji = inp.get("emoji", "?")
                            out.append({"ts": ts, "hhmm": local_hhmm(ts, tz_offset), "kind": "out", "label": "reakció", "text": emoji})
    except OSError:
        pass
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("day", help="YYYY-MM-DD, local calendar day")
    ap.add_argument("--agent", default=None, help="sub-agent name; default is the main agent")
    ap.add_argument("--tz-offset", type=float, default=2.0)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    files = agent_transcripts(args.agent) if args.agent else main_agent_transcripts()
    if not files:
        print("Nincs kereshető session-transzkript.", file=sys.stderr)
        return 1

    all_entries: list[dict] = []
    for path in files:
        all_entries.extend(extract_entries(path, args.day, args.tz_offset))

    # Dedupe exact (ts, kind, text) collisions that can happen when the same
    # session file is reachable from two base dirs.
    seen = set()
    deduped = []
    for e in sorted(all_entries, key=lambda e: e["ts"]):
        key = (e["ts"], e["kind"], e.get("text"))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(e)

    lines = [f"# Telegram beszelgetes -- {args.day}", ""]
    for e in deduped:
        if e["kind"] == "in":
            lines.append(f"[{e['hhmm']}] Batyai Peter: {e['text']}")
        else:
            label = e.get("label", "valasz")
            lines.append(f"[{e['hhmm']}] Toni Shark ({label}): {e['text']}")
        lines.append("")

    if not deduped:
        lines.append("(nincs talalat ezen a napon)")

    text = "\n".join(lines)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"Irva: {args.out} ({len(deduped)} bejegyzes)")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
