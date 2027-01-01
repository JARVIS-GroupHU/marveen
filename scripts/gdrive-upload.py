#!/usr/bin/env python3
"""
Google Drive file-upload helper, scoped to drive.file ONLY (least privilege:
this app can only see/manage files it itself creates, never the rest of the
owner's Drive) -- this is a deliberate, code-level enforcement of the
fleet-hygiene rule "write only to the designated shared folder", not just a
prompt instruction.

Auth: OAuth user token (installed-app flow), the same Desktop OAuth
client already used for Gmail/Calendar. Edits/uploads appear under the
authorizing user's account.

Usage:
  gdrive-upload.py auth-url
  gdrive-upload.py auth-exchange <code_or_redirected_url>
  gdrive-upload.py whoami
  gdrive-upload.py upload <local_path> <drive_folder_id> [--name "custom name"]
"""
import sys, os, json, re, urllib.parse
from google.oauth2.credentials import Credentials as UserCredentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SCOPES = ["https://www.googleapis.com/auth/drive.file"]
STORE = os.environ.get("GDRIVE_STORE_DIR", os.path.join(os.path.dirname(__file__), "..", "store"))
OAUTH_CLIENT = os.path.join(STORE, ".gdrive-oauth-client.json")
OAUTH_TOKEN = os.path.join(STORE, ".gdrive-oauth.json")
PKCE_STATE = os.path.join(STORE, ".gdrive-oauth-pkce.json")
REDIRECT = "http://localhost"
TOKEN_URI = "https://oauth2.googleapis.com/token"


def _client_cfg():
    with open(OAUTH_CLIENT) as f:
        d = json.load(f)
    d = d.get("installed", d.get("web", d))
    return d["client_id"], d["client_secret"]


def _svc():
    with open(OAUTH_TOKEN) as f:
        t = json.load(f)
    creds = UserCredentials(
        token=None, refresh_token=t["refresh_token"],
        client_id=t["client_id"], client_secret=t["client_secret"],
        token_uri=TOKEN_URI, scopes=SCOPES)
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def cmd_auth_url():
    client_id, client_secret = _client_cfg()
    flow = Flow.from_client_config(
        {"installed": {"client_id": client_id, "client_secret": client_secret,
                        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                        "token_uri": TOKEN_URI,
                        "redirect_uris": [REDIRECT]}},
        scopes=SCOPES, redirect_uri=REDIRECT)
    url, _ = flow.authorization_url(access_type="offline", prompt="consent")
    # PKCE: the verifier lives only on this Flow instance, and auth-url /
    # auth-exchange are two separate process invocations -- without saving it
    # here, the later fetch_token() has no verifier to send and Google
    # rejects the exchange with "Missing code verifier".
    with open(PKCE_STATE, "w") as f:
        json.dump({"code_verifier": flow.code_verifier}, f)
    os.chmod(PKCE_STATE, 0o600)
    print(url)


def cmd_auth_exchange(code_or_url):
    # Accept either a bare code or the full (failed) redirect URL the owner pastes back.
    code = code_or_url
    if code_or_url.startswith("http"):
        qs = urllib.parse.urlparse(code_or_url).query
        code = urllib.parse.parse_qs(qs)["code"][0]
    client_id, client_secret = _client_cfg()
    flow = Flow.from_client_config(
        {"installed": {"client_id": client_id, "client_secret": client_secret,
                        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                        "token_uri": TOKEN_URI,
                        "redirect_uris": [REDIRECT]}},
        scopes=SCOPES, redirect_uri=REDIRECT)
    with open(PKCE_STATE) as f:
        flow.code_verifier = json.load(f)["code_verifier"]
    flow.fetch_token(code=code)
    os.remove(PKCE_STATE)
    creds = flow.credentials
    with open(OAUTH_TOKEN, "w") as f:
        json.dump({"refresh_token": creds.refresh_token,
                    "client_id": client_id, "client_secret": client_secret}, f)
    os.chmod(OAUTH_TOKEN, 0o600)
    print("OK, token saved.")


def cmd_whoami():
    svc = _svc()
    about = svc.about().get(fields="user").execute()
    print(about["user"]["emailAddress"])


def cmd_upload(path, folder_id, name=None):
    svc = _svc()
    media = MediaFileUpload(path, resumable=True)
    body = {"name": name or os.path.basename(path), "parents": [folder_id]}
    req = svc.files().create(body=body, media_body=media, fields="id,webViewLink")
    response = None
    while response is None:
        status, response = req.next_chunk()
        if status:
            print(f"uploaded {int(status.progress() * 100)}%", file=sys.stderr)
    print(json.dumps(response))


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    cmd = sys.argv[1]
    if cmd == "auth-url":
        cmd_auth_url()
    elif cmd == "auth-exchange":
        cmd_auth_exchange(sys.argv[2])
    elif cmd == "whoami":
        cmd_whoami()
    elif cmd == "upload":
        name = None
        args = sys.argv[2:]
        if "--name" in args:
            i = args.index("--name")
            name = args[i + 1]
            del args[i:i + 2]
        cmd_upload(args[0], args[1], name)
    else:
        print(f"unknown command: {cmd}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
