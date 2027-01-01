#!/usr/bin/env python3
"""
Google Drive bulk-download helper, scoped to drive.readonly (can see and read
any file the authorizing account has access to -- including shared folders
granted via an allowlist, not just files this app created itself). Wider than
gdrive-upload.py's drive.file on purpose: a read-only bulk download needs to
see files it did not create.

Auth: OAuth user token (installed-app flow), the same Desktop OAuth
client already used for Gmail/Calendar/Drive-upload, own scope -> own token
file, so this never touches the upload token.

Usage:
  gdrive-download.py auth-url
  gdrive-download.py auth-exchange <code_or_redirected_url>
  gdrive-download.py whoami
  gdrive-download.py list-folder <drive_folder_id>
  gdrive-download.py download <file_id> <local_path>
  gdrive-download.py download-folder <drive_folder_id> <local_dir>
"""
import sys, os, json, urllib.parse, io
from google.oauth2.credentials import Credentials as UserCredentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
STORE = os.environ.get("GDRIVE_STORE_DIR", os.path.join(os.path.dirname(__file__), "..", "store"))
OAUTH_CLIENT = os.path.join(STORE, ".gdrive-download-oauth-client.json")
OAUTH_TOKEN = os.path.join(STORE, ".gdrive-download-oauth.json")
PKCE_STATE = os.path.join(STORE, ".gdrive-download-oauth-pkce.json")
REDIRECT = "http://localhost"
TOKEN_URI = "https://oauth2.googleapis.com/token"

GOOGLE_NATIVE_EXPORT = {
    "application/vnd.google-apps.document": ("application/pdf", ".pdf"),
    "application/vnd.google-apps.spreadsheet": ("application/pdf", ".pdf"),
    "application/vnd.google-apps.presentation": ("application/pdf", ".pdf"),
}


def _client_cfg():
    with open(OAUTH_CLIENT) as f:
        d = json.load(f)
    d = d.get("installed", d.get("web", d))
    return d["client_id"], d["client_secret"]


def _flow():
    client_id, client_secret = _client_cfg()
    return Flow.from_client_config(
        {"installed": {"client_id": client_id, "client_secret": client_secret,
                        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                        "token_uri": TOKEN_URI,
                        "redirect_uris": [REDIRECT]}},
        scopes=SCOPES, redirect_uri=REDIRECT)


def _svc():
    with open(OAUTH_TOKEN) as f:
        t = json.load(f)
    creds = UserCredentials(
        token=None, refresh_token=t["refresh_token"],
        client_id=t["client_id"], client_secret=t["client_secret"],
        token_uri=TOKEN_URI, scopes=SCOPES)
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def cmd_auth_url():
    flow = _flow()
    url, _ = flow.authorization_url(access_type="offline", prompt="consent")
    with open(PKCE_STATE, "w") as f:
        json.dump({"code_verifier": flow.code_verifier}, f)
    os.chmod(PKCE_STATE, 0o600)
    print(url)


def cmd_auth_exchange(code_or_url):
    code = code_or_url
    if code_or_url.startswith("http"):
        qs = urllib.parse.urlparse(code_or_url).query
        code = urllib.parse.parse_qs(qs)["code"][0]
    flow = _flow()
    with open(PKCE_STATE) as f:
        flow.code_verifier = json.load(f)["code_verifier"]
    flow.fetch_token(code=code)
    os.remove(PKCE_STATE)
    creds = flow.credentials
    client_id, client_secret = _client_cfg()
    with open(OAUTH_TOKEN, "w") as f:
        json.dump({"refresh_token": creds.refresh_token,
                    "client_id": client_id, "client_secret": client_secret}, f)
    os.chmod(OAUTH_TOKEN, 0o600)
    print("OK, token saved.")


def cmd_whoami():
    svc = _svc()
    about = svc.about().get(fields="user").execute()
    print(about["user"]["emailAddress"])


def _list_files(svc, folder_id):
    files, page_token = [], None
    while True:
        resp = svc.files().list(
            q=f"'{folder_id}' in parents and trashed = false",
            fields="nextPageToken, files(id,name,mimeType,size)",
            pageSize=200, pageToken=page_token).execute()
        files.extend(resp.get("files", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return files


def cmd_list_folder(folder_id):
    svc = _svc()
    for f in _list_files(svc, folder_id):
        print(json.dumps(f))


def _download_one(svc, f, local_path):
    export = GOOGLE_NATIVE_EXPORT.get(f["mimeType"])
    if export:
        mime, ext = export
        if not local_path.endswith(ext):
            local_path += ext
        req = svc.files().export_media(fileId=f["id"], mimeType=mime)
    else:
        req = svc.files().get_media(fileId=f["id"])
    buf = io.FileIO(local_path, "wb")
    downloader = MediaIoBaseDownload(buf, req)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    buf.close()
    return local_path


def cmd_download(file_id, local_path):
    svc = _svc()
    f = svc.files().get(fileId=file_id, fields="id,name,mimeType,size").execute()
    path = _download_one(svc, f, local_path)
    print(json.dumps({"id": f["id"], "name": f["name"], "saved_to": path}))


def cmd_download_folder(folder_id, local_dir):
    svc = _svc()
    os.makedirs(local_dir, exist_ok=True)
    files = _list_files(svc, folder_id)
    results = []
    for f in files:
        dest = os.path.join(local_dir, f["name"])
        if os.path.exists(dest):
            print(f"skip (already exists): {f['name']}", file=sys.stderr)
            results.append({"id": f["id"], "name": f["name"], "skipped": True})
            continue
        print(f"downloading: {f['name']}", file=sys.stderr)
        path = _download_one(svc, f, dest)
        results.append({"id": f["id"], "name": f["name"], "saved_to": path})
    print(json.dumps(results, ensure_ascii=False))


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
    elif cmd == "list-folder":
        cmd_list_folder(sys.argv[2])
    elif cmd == "download":
        cmd_download(sys.argv[2], sys.argv[3])
    elif cmd == "download-folder":
        cmd_download_folder(sys.argv[2], sys.argv[3])
    else:
        print(f"unknown command: {cmd}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
