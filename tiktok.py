"""Klien TikTok resmi: Login Kit (OAuth) + Content Posting API.

Dokumentasi: https://developers.tiktok.com/doc/content-posting-api-get-started
Catatan penting:
- Link produk (keranjang kuning) TIDAK bisa dipasang lewat API. Mode 'inbox'
  mengirim video sebagai draf ke inbox TikTok; Anda pasang produk di aplikasi lalu Post.
- Batas Direct Post ~15 video/hari/akun, dan aplikasi yang belum diaudit hanya bisa
  posting dengan privasi 'SELF_ONLY' (privat).
"""
import json
import math
import os
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone

import db

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
API = "https://open.tiktokapis.com"
SCOPES = "user.info.basic,video.upload,video.publish"

MIN_CHUNK = 5 * 1024 * 1024
MAX_SINGLE = 64 * 1024 * 1024
CHUNK = 10 * 1024 * 1024


class TikTokError(Exception):
    pass


def _request(method, url, data=None, headers=None, raw_body=None, timeout=120):
    headers = dict(headers or {})
    body = raw_body
    if data is not None and raw_body is None:
        if headers.get("Content-Type") == "application/x-www-form-urlencoded":
            body = urllib.parse.urlencode(data).encode()
        else:
            headers.setdefault("Content-Type", "application/json; charset=UTF-8")
            body = json.dumps(data).encode()
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            text = r.read().decode() or "{}"
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="ignore")
        try:
            payload = json.loads(text)
        except ValueError:
            raise TikTokError(f"HTTP {e.code}: {text[:300]}")
        err = payload.get("error", {})
        raise TikTokError(f"HTTP {e.code}: {err.get('code') or payload.get('error')} - "
                          f"{err.get('message') or payload.get('error_description', '')}")
    try:
        return json.loads(text)
    except ValueError:
        return {"raw": text}


def _check(payload):
    err = payload.get("error") or {}
    if isinstance(err, dict) and err.get("code") not in (None, "ok"):
        raise TikTokError(f"{err.get('code')}: {err.get('message')}")
    return payload.get("data", payload)


# ---------- OAuth ----------

def redirect_uri():
    base = db.get_setting("base_url").strip().rstrip("/")
    if base.startswith("http://") and "localhost" not in base:
        base = "https://" + base[len("http://"):]
    return base + "/tiktok/callback"


def auth_url(state):
    q = {
        "client_key": db.get_setting("tiktok_client_key"),
        "scope": SCOPES,
        "response_type": "code",
        "redirect_uri": redirect_uri(),
        "state": state,
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(q)


def _token_request(data):
    data.update({
        "client_key": db.get_setting("tiktok_client_key"),
        "client_secret": db.get_setting("tiktok_client_secret"),
    })
    payload = _request("POST", API + "/v2/oauth/token/", data=data,
                       headers={"Content-Type": "application/x-www-form-urlencoded"})
    if "access_token" not in payload:
        raise TikTokError(f"Token gagal: {payload.get('error')} {payload.get('error_description', '')}")
    return payload


def exchange_code(code):
    return _token_request({"code": code, "grant_type": "authorization_code",
                           "redirect_uri": redirect_uri()})


def save_token(tok, user=None):
    now = datetime.now(timezone.utc)
    exp = (now + timedelta(seconds=int(tok.get("expires_in", 86400)))).isoformat()
    rexp = (now + timedelta(seconds=int(tok.get("refresh_expires_in", 31536000)))).isoformat()
    user = user or {}
    limit = int(db.get_setting("default_daily_limit") or 15)
    with db.db() as c:
        c.execute(
            """INSERT INTO accounts(open_id, username, display_name, avatar, access_token,
                   refresh_token, expires_at, refresh_expires_at, daily_limit)
               VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(open_id) DO UPDATE SET
                   access_token=excluded.access_token, refresh_token=excluded.refresh_token,
                   expires_at=excluded.expires_at, refresh_expires_at=excluded.refresh_expires_at,
                   username=COALESCE(excluded.username, accounts.username),
                   display_name=COALESCE(excluded.display_name, accounts.display_name),
                   avatar=COALESCE(excluded.avatar, accounts.avatar)""",
            (tok["open_id"], user.get("username"), user.get("display_name"), user.get("avatar_url"),
             tok["access_token"], tok.get("refresh_token"), exp, rexp,
             limit),
        )


def get_user(access_token):
    url = API + "/v2/user/info/?fields=open_id,username,display_name,avatar_url"
    data = _check(_request("GET", url, headers={"Authorization": f"Bearer {access_token}"}))
    return data.get("user", {})


def valid_token(account):
    """Kembalikan access token yang masih berlaku, refresh kalau perlu."""
    exp = datetime.fromisoformat(account["expires_at"]) if account["expires_at"] else None
    if exp and exp - datetime.now(timezone.utc) > timedelta(minutes=10):
        return account["access_token"]
    tok = _token_request({"grant_type": "refresh_token", "refresh_token": account["refresh_token"]})
    tok.setdefault("open_id", account["open_id"])
    save_token(tok)
    return tok["access_token"]


# ---------- Upload ----------

def _chunk_plan(size):
    if size <= MAX_SINGLE:
        return size, 1
    count = math.floor(size / CHUNK)  # potongan terakhir menampung sisa (maks 128MB)
    return CHUNK, count


def creator_info(token):
    return _check(_request("POST", API + "/v2/post/publish/creator_info/query/", data={},
                           headers={"Authorization": f"Bearer {token}"}))


def upload_video(token, path, caption, mode="inbox"):
    """Unggah file video. mode='inbox' -> draf, mode='direct' -> langsung posting."""
    size = os.path.getsize(path)
    chunk_size, count = _chunk_plan(size)
    source = {"source": "FILE_UPLOAD", "video_size": size,
              "chunk_size": chunk_size, "total_chunk_count": count}
    auth = {"Authorization": f"Bearer {token}"}

    if mode == "direct":
        info = creator_info(token)
        options = info.get("privacy_level_options") or ["SELF_ONLY"]
        privacy = "PUBLIC_TO_EVERYONE" if "PUBLIC_TO_EVERYONE" in options else options[0]
        body = {"post_info": {"title": caption[:2200], "privacy_level": privacy,
                              "disable_comment": False, "disable_duet": False,
                              "disable_stitch": False},
                "source_info": source}
        init = _check(_request("POST", API + "/v2/post/publish/video/init/", data=body, headers=auth))
    else:
        init = _check(_request("POST", API + "/v2/post/publish/inbox/video/init/",
                               data={"source_info": source}, headers=auth))

    upload_url, publish_id = init["upload_url"], init["publish_id"]
    with open(path, "rb") as f:
        for i in range(count):
            start = i * chunk_size
            end = size - 1 if i == count - 1 else start + chunk_size - 1
            f.seek(start)
            part = f.read(end - start + 1)
            _request("PUT", upload_url, raw_body=part, timeout=600, headers={
                "Content-Type": "video/mp4",
                "Content-Length": str(len(part)),
                "Content-Range": f"bytes {start}-{end}/{size}",
            })
    return publish_id


def fetch_status(token, publish_id):
    data = _check(_request("POST", API + "/v2/post/publish/status/fetch/",
                           data={"publish_id": publish_id},
                           headers={"Authorization": f"Bearer {token}"}))
    return data.get("status"), data.get("fail_reason")
