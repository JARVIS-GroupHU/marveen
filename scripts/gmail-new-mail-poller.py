#!/usr/bin/env python3
"""
gmail-new-mail-poller.py -- deterministic "is there new mail?" check.

Origin: kanban idea 57d55d93 (Peter, 2026-10-01), built 2026-10-06 on his
explicit go-ahead. The existing email-naptar-figyelo heartbeat burns a full
LLM turn twice a day (07:00/15:00) to answer a yes/no question that plain
code can answer: "is there a new, non-GGo-labelled message?". This script
is that plain-code check. It is cheap, deterministic, and runs far more
often than twice a day -- it NEVER decides what a message means or how to
report it; it only decides whether an agent (garagizike) needs to be woken
up at all. The actual reading/summarising/Telegram-formatting stays her job,
same as before.

Scope match with email-naptar-figyelo (docs/ comment in that scheduled
task's own prompt): "friss" = NOT Gmail's own unread flag, but the absence
of the GGo label (applied by garagizike after she has shown a message to
the owner once). The query below mirrors that heartbeat's own filter
(CI/deploy-bot senders excluded) so this poller does not wake anyone for
noise the heartbeat would have ignored anyway.

De-dup: Gmail's `after:` operator is DAY-granularity, and GGo-labelling
lags behind a 5-10 minute poll (garagizike needs an LLM turn to process and
label). Without its own memory this script would re-notify about the same
unlabelled message every single run until it gets labelled. Fix: a local
state file (store/gmail-poller-state.json) remembers message IDs already
notified about, pruned after NOTIFIED_TTL_DAYS, so a message is flagged to
garagizike exactly once regardless of how many polls it survives unlabelled.

Stdlib only, no pip installs (same rule as usage-collect.py). Never raises
out of main(): a transient Gmail/network failure is logged and skipped,
not a crash that takes the scheduler down with it. Exit code is always 0.
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORE_DIR = os.path.join(REPO_ROOT, "store")
STATE_PATH = os.path.join(STORE_DIR, "gmail-poller-state.json")
AGENT_MSG_SH = os.path.join(REPO_ROOT, "scripts", "agent-msg.sh")

HOME = os.path.expanduser("~")
CLIENT_FILE = os.path.join(HOME, ".gmail-mcp-v2", "gcp-oauth.keys.json")

# (display name, credentials.json path) -- same three accounts and the same
# shared OAuth client as email-naptar-figyelo / the Gmail MCP fork.
ACCOUNTS = [
    ("dbassenator", os.path.join(HOME, ".gmail-mcp-v2", "credentials.json")),
    ("batyai.peter", os.path.join(HOME, ".gmail-mcp-v2-batyai", "credentials.json")),
    ("harombklima", os.path.join(HOME, ".gmail-mcp-v2-harombklima", "credentials.json")),
]

# Same CI/deploy-bot exclusion as email-naptar-figyelo's own query, plus a
# generous day lookback (Gmail `after:` is day-granularity; the GGo label,
# not this date, is the real "already seen" boundary).
QUERY_SUFFIX = (
    " -from:notifications@github.com -from:github.com"
    " -from:netlify.com -from:vercel.com"
)
LOOKBACK_DAYS = 3
NOTIFIED_TTL_DAYS = 7
TOKEN_REFRESH_SKEW_SEC = 120  # refresh if expiring within this many seconds
GMAIL_WAKE_AGENT = "garagizike"
NOTIFY_FROM_AGENT = "toni-shark"


def _load_state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"notified": {}}


def _save_state(state):
    os.makedirs(STORE_DIR, exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_PATH)


def _prune_notified(notified_for_account, now_ts):
    cutoff = now_ts - NOTIFIED_TTL_DAYS * 86400
    return {mid: ts for mid, ts in notified_for_account.items() if ts >= cutoff}


def _refresh_access_token(client_id, client_secret, refresh_token):
    data = urllib.parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://oauth2.googleapis.com/token",
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _get_access_token(creds_path, client_id, client_secret):
    """Return a usable access_token for creds_path, refreshing if needed.

    Best-effort persistence of a refreshed token back into creds_path,
    preserving the gmail-mcp-fork's own {"tokens": {...}, "scopes": [...]}
    shape so other consumers (the MCP server itself) keep working -- but a
    failure to persist must not block this poll, only the fresh in-memory
    token is actually required here.
    """
    with open(creds_path, "r", encoding="utf-8") as f:
        creds = json.load(f)
    tokens = creds.get("tokens", {})
    access_token = tokens.get("access_token")
    expiry_ms = tokens.get("expiry_date")
    now_sec = time.time()
    needs_refresh = (
        not access_token
        or expiry_ms is None
        or (expiry_ms / 1000.0) <= now_sec + TOKEN_REFRESH_SKEW_SEC
    )
    if not needs_refresh:
        return access_token

    refresh_token = tokens.get("refresh_token")
    if not refresh_token:
        raise RuntimeError(f"no refresh_token in {creds_path}")

    refreshed = _refresh_access_token(client_id, client_secret, refresh_token)
    new_access = refreshed["access_token"]
    expires_in = refreshed.get("expires_in", 3600)
    tokens["access_token"] = new_access
    tokens["expiry_date"] = int((now_sec + expires_in) * 1000)
    tokens["token_type"] = refreshed.get("token_type", tokens.get("token_type", "Bearer"))
    creds["tokens"] = tokens
    try:
        tmp = creds_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(creds, f, ensure_ascii=False, indent=2)
        os.replace(tmp, creds_path)
    except OSError:
        pass  # best-effort only; the in-memory token below still works for this poll
    return new_access


def _list_new_messages(access_token, query):
    url = "https://gmail.googleapis.com/gmail/v1/users/me/messages?" + urllib.parse.urlencode({
        "q": query,
        "maxResults": 25,
    })
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {access_token}"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return [m["id"] for m in body.get("messages", [])]


def _send_wake(account_counts):
    """account_counts: list of (display_name, new_message_count). Fires one
    inter-agent message via the reliable-send helper (verify+retry, see
    CLAUDE.md's agent-msg.sh rule) -- never a bare curl."""
    parts = ", ".join(f"{name} ({n})" for name, n in account_counts)
    content = (
        f"[gmail-new-mail-poller] Uj, nem-GGo-cimkezett level erkezett: {parts}. "
        "Nezd at es jelentsd a szokasos modon (email-naptar-figyelo formazassal)."
    )
    result = subprocess.run(
        [AGENT_MSG_SH, NOTIFY_FROM_AGENT, GMAIL_WAKE_AGENT, content],
        capture_output=True, text=True, timeout=30,
    )
    ok = result.returncode == 0 and "OK id=" in (result.stdout or "")
    return ok, (result.stdout or "").strip(), (result.stderr or "").strip()


def main():
    client_id = client_secret = None
    try:
        with open(CLIENT_FILE, "r", encoding="utf-8") as f:
            client_raw = json.load(f)
        client_key = next(iter(client_raw))
        client_id = client_raw[client_key]["client_id"]
        client_secret = client_raw[client_key]["client_secret"]
    except (FileNotFoundError, json.JSONDecodeError, KeyError, StopIteration) as e:
        print(f"FATAL: cannot read shared OAuth client {CLIENT_FILE}: {e}")
        return 0

    now_utc = datetime.now(timezone.utc)
    now_ts = now_utc.timestamp()
    after_date = (now_utc - timedelta(days=LOOKBACK_DAYS)).strftime("%Y/%m/%d")
    query = f"-label:GGo after:{after_date}{QUERY_SUFFIX}"

    state = _load_state()
    notified = state.setdefault("notified", {})

    to_wake = []
    for name, creds_path in ACCOUNTS:
        if not os.path.exists(creds_path):
            print(f"{name}: SKIP (no credentials file at {creds_path})")
            continue
        try:
            access_token = _get_access_token(creds_path, client_id, client_secret)
            message_ids = _list_new_messages(access_token, query)
        except urllib.error.HTTPError as e:
            print(f"{name}: ERROR HTTP {e.code} ({e.reason})")
            continue
        except (urllib.error.URLError, TimeoutError, OSError, KeyError, RuntimeError) as e:
            print(f"{name}: ERROR {e}")
            continue

        account_notified = _prune_notified(notified.get(name, {}), now_ts)
        fresh_ids = [mid for mid in message_ids if mid not in account_notified]
        notified[name] = account_notified  # pruned, written back either way

        if fresh_ids:
            print(f"{name}: {len(fresh_ids)} new message(s) (of {len(message_ids)} matching, not yet notified)")
            to_wake.append((name, len(fresh_ids)))
            for mid in fresh_ids:
                account_notified[mid] = now_ts
        else:
            print(f"{name}: OK, nothing new ({len(message_ids)} matching but already notified)")

    if to_wake:
        ok, out, err = _send_wake(to_wake)
        if ok:
            print(f"Wake sent to {GMAIL_WAKE_AGENT}: {out}")
        else:
            print(f"WARNING: wake to {GMAIL_WAKE_AGENT} FAILED (stdout={out!r} stderr={err!r})")
            # Don't mark as notified if the wake failed to send -- roll back
            # so the next poll retries these exact message IDs.
            for name, _ in to_wake:
                for mid in list(notified.get(name, {}).keys()):
                    if notified[name].get(mid) == now_ts:
                        del notified[name][mid]

    _save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
