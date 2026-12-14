"""Penjadwal: bagi video ke akun & jam, lalu unggah otomatis di latar belakang."""
import os
import random
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import db
import tiktok

TZ = ZoneInfo(os.environ.get("TZ_NAME", "Asia/Jakarta"))
MAX_ATTEMPTS = 3


def now_utc():
    return datetime.now(timezone.utc)


def notify(text):
    token = db.get_setting("telegram_bot_token")
    chat = db.get_setting("telegram_chat_id")
    if not token or not chat:
        return
    try:
        data = urllib.parse.urlencode({"chat_id": chat, "text": text,
                                       "disable_web_page_preview": "true"}).encode()
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data, timeout=15)
    except Exception as e:  # notifikasi gagal tidak boleh menghentikan upload
        db.log("warn", f"Telegram gagal: {e}")


# ---------- Penjadwalan otomatis ----------

def _hm(s):
    h, m = s.split(":")
    return int(h), int(m)


def plan_schedule(video_ids=None):
    """Bagi video berstatus 'baru' ke akun aktif secara bergiliran, merata di jam kerja."""
    with db.db() as c:
        accounts = [dict(r) for r in c.execute("SELECT * FROM accounts WHERE active=1 ORDER BY id")]
        q = "SELECT id, account_id FROM videos WHERE status='baru'"
        args = []
        if video_ids:
            q += f" AND id IN ({','.join('?' * len(video_ids))})"
            args = list(video_ids)
        videos = [dict(r) for r in c.execute(q + " ORDER BY id", args)]
        taken = c.execute(
            "SELECT account_id, scheduled_at FROM videos WHERE status IN "
            "('terjadwal','mengunggah','diproses','di_inbox','terposting') AND scheduled_at IS NOT NULL"
        ).fetchall()
    if not accounts:
        raise ValueError("Belum ada akun TikTok aktif. Hubungkan akun dulu di menu Akun.")
    if not videos:
        return 0

    ws, we = _hm(db.get_setting("window_start")), _hm(db.get_setting("window_end"))
    gap = int(db.get_setting("min_gap_minutes") or 20)

    # hitung slot yang sudah terpakai per akun per hari (waktu lokal)
    used = {}
    for r in taken:
        d = datetime.fromisoformat(r["scheduled_at"]).astimezone(TZ).date()
        used.setdefault((r["account_id"], d), []).append(datetime.fromisoformat(r["scheduled_at"]))

    def slots_for(acc, day):
        limit = acc["daily_limit"] or 15
        start = datetime.combine(day, datetime.min.time(), TZ).replace(hour=ws[0], minute=ws[1])
        end = datetime.combine(day, datetime.min.time(), TZ).replace(hour=we[0], minute=we[1])
        span = (end - start).total_seconds() / 60
        step = max(gap, span / max(1, limit))
        out = []
        for i in range(limit):
            t = start + timedelta(minutes=i * step + random.randint(0, max(1, int(step * 0.3))))
            if t <= end:
                out.append(t)
        return out

    assignments = []
    day = datetime.now(TZ).date()
    remaining = list(videos)
    pointer = 0
    for _ in range(60):  # maksimal 60 hari ke depan
        if not remaining:
            break
        free = {}
        for acc in accounts:
            busy = used.get((acc["id"], day), [])
            cand = [t for t in slots_for(acc, day)
                    if t > datetime.now(TZ) + timedelta(minutes=2)
                    and all(abs((t - b).total_seconds()) > gap * 60 for b in busy)]
            free[acc["id"]] = cand[: max(0, (acc["daily_limit"] or 15) - len(busy))]
        progressed = True
        while remaining and progressed:
            progressed = False
            for _i in range(len(accounts)):
                acc = accounts[pointer % len(accounts)]
                pointer += 1
                # video yang sudah dipilihkan akun tertentu ikut ke akun itu
                vid = next((v for v in remaining if v["account_id"] in (None, acc["id"])), None)
                if vid and free[acc["id"]]:
                    t = free[acc["id"]].pop(0)
                    assignments.append((acc["id"], t.astimezone(timezone.utc).isoformat(), vid["id"]))
                    remaining.remove(vid)
                    progressed = True
                    if not remaining:
                        break
        day += timedelta(days=1)

    with db.db() as c:
        c.executemany("UPDATE videos SET account_id=?, scheduled_at=?, status='terjadwal', error=NULL "
                      "WHERE id=?", assignments)
    return len(assignments)


# ---------- Pekerja latar belakang ----------

def _process_due():
    with db.db() as c:
        job = c.execute(
            """SELECT v.*, a.username, a.open_id, a.access_token, a.refresh_token, a.expires_at
               FROM videos v JOIN accounts a ON a.id=v.account_id
               WHERE v.status='terjadwal' AND v.scheduled_at<=? AND a.active=1
               ORDER BY v.scheduled_at LIMIT 1""",
            (now_utc().isoformat(),)).fetchone()
        if not job:
            return False
        c.execute("UPDATE videos SET status='mengunggah', attempts=attempts+1 WHERE id=?", (job["id"],))
    path = os.path.join(db.VIDEO_DIR, job["filename"])
    mode = db.get_setting("post_mode")
    try:
        token = tiktok.valid_token(job)
        publish_id = tiktok.upload_video(token, path, job["caption"] or "", mode=mode)
        with db.db() as c:
            c.execute("UPDATE videos SET status='diproses', publish_id=? WHERE id=?",
                      (publish_id, job["id"]))
        db.log("info", f"Video #{job['id']} terunggah ke @{job['username']} ({mode})")
    except Exception as e:
        retry = job["attempts"] + 1 < MAX_ATTEMPTS
        with db.db() as c:
            if retry:
                later = (now_utc() + timedelta(minutes=15)).isoformat()
                c.execute("UPDATE videos SET status='terjadwal', scheduled_at=?, error=? WHERE id=?",
                          (later, str(e)[:500], job["id"]))
            else:
                c.execute("UPDATE videos SET status='gagal', error=? WHERE id=?", (str(e)[:500], job["id"]))
        db.log("error", f"Video #{job['id']} gagal: {e}")
        if not retry:
            notify(f"❌ Video #{job['id']} gagal diunggah ke @{job['username']}: {e}")
    return True


def _poll_status():
    with db.db() as c:
        jobs = c.execute(
            """SELECT v.*, a.username, a.open_id, a.access_token, a.refresh_token, a.expires_at
               FROM videos v JOIN accounts a ON a.id=v.account_id
               WHERE v.status='diproses' AND v.publish_id IS NOT NULL LIMIT 10""").fetchall()
    for job in jobs:
        try:
            status, reason = tiktok.fetch_status(tiktok.valid_token(job), job["publish_id"])
        except Exception as e:
            db.log("warn", f"Cek status #{job['id']}: {e}")
            continue
        new = None
        if status == "SEND_TO_USER_INBOX":
            new = "di_inbox"
        elif status == "PUBLISH_COMPLETE":
            new = "terposting"
        elif status == "FAILED":
            new = "gagal"
        if not new:
            continue
        with db.db() as c:
            c.execute("UPDATE videos SET status=?, error=?, done_at=CURRENT_TIMESTAMP WHERE id=?",
                      (new, reason, job["id"]))
        if new in ("di_inbox", "terposting") and db.get_setting("delete_after_upload") == "1":
            try:
                os.remove(os.path.join(db.VIDEO_DIR, job["filename"]))
            except OSError:
                pass
        if new == "di_inbox":
            notify("📥 Draf masuk ke inbox TikTok @{u}\n\nCaption: {c}\n\n🛒 Pasang keranjang kuning:\n"
                   "{p}\n{l}\n\nBuka TikTok → Inbox → notifikasi draf → Tambah link → Produk → Post"
                   .format(u=job["username"], c=(job["caption"] or "")[:200],
                           p=job["product_name"] or "-", l=job["product_link"] or ""))
        elif new == "gagal":
            notify(f"❌ TikTok menolak video #{job['id']} (@{job['username']}): {reason}")


def auto_refresh():
    """Sekali sehari: perbarui data semua kata kunci produk + radar iklan."""
    import research
    if db.get_setting("auto_refresh") != "1" or not db.get_setting("apify_token"):
        return
    now = datetime.now(TZ)
    h, m = _hm(db.get_setting("auto_refresh_time") or "06:00")
    if (now.hour, now.minute) < (h, m) or db.get_setting("last_auto_refresh") == now.date().isoformat():
        return
    db.set_setting("last_auto_refresh", now.date().isoformat())
    with db.db() as c:
        kws = [r[0] for r in c.execute(
            "SELECT DISTINCT keyword FROM products WHERE keyword IS NOT NULL AND keyword<>'manual'")]
    done = 0
    for kw in kws:
        try:
            done += research.search(kw)
        except Exception as e:
            db.log("error", f"Auto refresh '{kw}': {e}")
    ads = 0
    try:
        ads = research.search_ads("")
    except Exception as e:
        db.log("error", f"Auto refresh iklan: {e}")
    import creators as creators_mod
    nc = 0
    with db.db() as c:
        names = [r[0] for r in c.execute("SELECT username FROM creators ORDER BY last_scraped LIMIT 20")]
    for n in names:
        try:
            creators_mod.scrape_creator(n)
            nc += 1
        except Exception as e:
            db.log("error", f"Auto refresh @{n}: {e}")
    notify(f"📊 Data harian diperbarui: {done} produk, {ads} iklan aktif, {nc} afiliator.\nCek halaman Rekomendasi untuk produk yang naik.")


def _loop():
    while True:
        try:
            auto_refresh()
        except Exception as e:
            db.log("error", f"Auto refresh: {e}")
        try:
            while _process_due():
                pass
            _poll_status()
        except Exception as e:
            db.log("error", f"Penjadwal: {e}")
        time.sleep(30)


_started = False


def start():
    global _started
    if _started or os.environ.get("DISABLE_SCHEDULER") == "1":
        return
    _started = True
    with db.db() as c:  # pulihkan pekerjaan yang terputus saat server restart
        c.execute("UPDATE videos SET status='terjadwal' WHERE status='mengunggah'")
    threading.Thread(target=_loop, daemon=True, name="scheduler").start()
