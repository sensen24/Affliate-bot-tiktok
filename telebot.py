"""Bot Telegram interaktif AffiliatePro: baca rekomendasi produk & pilih langsung dari chat.

Perintah:
  /menu            tombol menu
  /top             10 produk paling layak
  /gmv             produk yang lagi GMV Max
  /naik            produk yang penjualannya sedang naik
  /iklan           produk yang penjualnya pasang iklan
  /favorit         produk pilihan Anda
  /cari <kata>     riset produk baru lewat Apify
  /status          antrean video & draf yang menunggu keranjang
  /temukan         cari produk laris otomatis di banyak kategori
Bot hanya melayani Chat ID yang diisi di Pengaturan.
"""
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import db

API = "https://api.telegram.org/bot{token}/{method}"


class TelegramError(Exception):
    pass


def call(method, **params):
    token = db.get_setting("telegram_bot_token").strip()
    if not token:
        raise TelegramError("Token bot belum diisi")
    data = {k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in params.items()
            if v is not None}
    req = urllib.request.Request(API.format(token=token, method=method),
                                 data=urllib.parse.urlencode(data).encode())
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            desc = json.loads(e.read().decode()).get("description", "")
        except ValueError:
            desc = ""
        hint = {
            "chat not found": "Chat ID salah, atau Anda belum menekan Start di bot.",
            "Unauthorized": "Token bot salah. Salin ulang dari @BotFather.",
            "Not Found": "Token bot salah formatnya.",
            "Conflict": "Token bot ini sedang dipakai program lain. Buat bot baru khusus AffiliatePro.",
        }
        extra = next((v for k, v in hint.items() if k.lower() in desc.lower()), "")
        raise TelegramError(f"{e.code} {desc} {extra}".strip())


def send(text, buttons=None, chat_id=None):
    chat = chat_id or db.get_setting("telegram_chat_id").strip()
    if not chat:
        raise TelegramError("Chat ID belum diisi")
    markup = {"inline_keyboard": buttons} if buttons else None
    for part in [text[i:i + 3900] for i in range(0, len(text), 3900)] or [""]:
        call("sendMessage", chat_id=chat, text=part, parse_mode="HTML",
             disable_web_page_preview="true", reply_markup=markup)
        markup = None


def esc(s):
    return (str(s or "")).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ---------- Isi pesan ----------

def _rows(kind):
    import app  # impor di sini agar tidak melingkar
    rows = app._product_rows(sort="score")
    if kind == "gmv":
        rows = sorted([p for p in rows if p["a"]["gmv"]["level"]], key=lambda p: -p["a"]["gmv"]["score"])
    elif kind == "naik":
        rows = [p for p in rows if p["a"]["trend"] == "naik"]
    elif kind == "iklan":
        rows = [p for p in rows if p["a"]["ads_active"]]
    elif kind == "favorit":
        rows = [p for p in rows if p["favorite"]]
    return rows


def _rp(v):
    return "-" if v is None else "Rp" + f"{v:,.0f}".replace(",", ".")


def product_line(i, p):
    a = p["a"]
    tags = []
    if a["gmv"]["level"]:
        tags.append("🚀 " + a["gmv"]["level"])
    elif a["ads_active"]:
        tags.append("📣 Iklan")
    if a["trend"] == "naik" and a["growth"] is not None:
        tags.append(f"📈 +{a['growth']:.0f}%")
    per = f"{a['per_day']:,.0f}/hari".replace(",", ".") if a["per_day"] is not None \
        else f"{(p['sold'] or 0):,} terjual".replace(",", ".")
    comm = f"{p['commission']:.0f}%" if p["commission"] is not None else "-"
    return (f"<b>{i}. {esc(p['name'][:70])}</b>\n"
            f"Skor {a['score']}/100 · {esc(a['verdict'])}\n"
            f"{per} · {_rp(p['price'])} · komisi {comm}"
            + (f"\n{' · '.join(tags)}" if tags else ""))


TITLES = {"top": "🔥 Produk paling layak", "gmv": "🚀 Produk lagi GMV Max",
          "naik": "📈 Produk sedang naik", "iklan": "📣 Penjual pasang iklan",
          "favorit": "★ Produk pilihan Anda"}


def send_list(kind, limit=10, chat_id=None):
    rows = _rows(kind)[:limit]
    if not rows:
        send(f"{TITLES[kind]}\n\nBelum ada data. Tekan tombol di bawah untuk mencari produk otomatis.",
             [[{"text": "🔎 Temukan produk otomatis", "callback_data": "auto"}]], chat_id=chat_id)
        return
    text = f"<b>{TITLES[kind]}</b>\n\n" + "\n\n".join(product_line(i + 1, p) for i, p in enumerate(rows))
    buttons = [[{"text": f"{i + 1}. Detail", "callback_data": f"d:{p['id']}"},
                {"text": "✓ Pilih" if not p["favorite"] else "★ Dipilih", "callback_data": f"f:{p['id']}"}]
               for i, p in enumerate(rows)]
    send(text, buttons, chat_id=chat_id)


def send_detail(pid, chat_id=None):
    rows = [p for p in _rows("top") if p["id"] == pid]
    if not rows:
        send("Produk tidak ditemukan.", chat_id=chat_id)
        return
    p = rows[0]
    a = p["a"]
    base = db.get_setting("base_url").rstrip("/")
    lines = [product_line("", p).replace("<b>. ", "<b>"), ""]
    lines += ["✅ " + esc(x) for x in a["plus"]]
    lines += ["⚠️ " + esc(x) for x in a["minus"]]
    if a["gmv"]["why"]:
        lines += ["", "<i>Bukti iklan: " + esc(" · ".join(a["gmv"]["why"])) + "</i>"]
    if a["per_sale"]:
        lines += ["", f"Komisi per penjualan: <b>{_rp(a['per_sale'])}</b>"]
    buttons = [[{"text": "★ Dipilih" if p["favorite"] else "✓ Pilih produk ini", "callback_data": f"f:{pid}"}]]
    if p["url"]:
        buttons.append([{"text": "🛒 Buka produk", "url": p["url"]}])
    if base.startswith("https://"):
        buttons.append([{"text": "🎬 Upload video produk ini", "url": f"{base}/video?product={pid}"}])
    send("\n".join(lines), buttons, chat_id=chat_id)


def send_status(chat_id=None):
    with db.db() as c:
        counts = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM videos GROUP BY status")}
        inbox = c.execute("SELECT product_name FROM videos WHERE status='di_inbox' ORDER BY done_at DESC LIMIT 10"
                          ).fetchall()
    text = (f"<b>📊 Status antrean</b>\n"
            f"Belum dijadwal: {counts.get('baru', 0)}\nTerjadwal: {counts.get('terjadwal', 0)}\n"
            f"Di inbox (pasang keranjang): {counts.get('di_inbox', 0)}\n"
            f"Terposting: {counts.get('terposting', 0)}\nGagal: {counts.get('gagal', 0)}")
    if inbox:
        text += "\n\n<b>Draf menunggu keranjang:</b>\n" + "\n".join("🛒 " + esc(r[0] or "-") for r in inbox)
    send(text, chat_id=chat_id)


MENU = [[{"text": "🔎 Temukan produk otomatis", "callback_data": "auto"}],
        [{"text": "🔥 Top", "callback_data": "l:top"}, {"text": "🚀 GMV Max", "callback_data": "l:gmv"}],
        [{"text": "📈 Naik", "callback_data": "l:naik"}, {"text": "📣 Iklan", "callback_data": "l:iklan"}],
        [{"text": "★ Favorit", "callback_data": "l:favorit"}, {"text": "📊 Status", "callback_data": "s"}]]


def send_menu(chat_id=None):
    send("<b>AffiliatePro</b>\nPilih menu, atau ketik <code>/cari serum wajah</code> untuk riset produk baru.",
         MENU, chat_id=chat_id)


def discover_report(chat_id=None):
    import research
    st = research.discover_state
    if st["error"] and not st["found"]:
        hint = ""
        if "401" in st["error"] or "token" in st["error"].lower():
            hint = ("\n\n<b>Token Apify salah.</b> Salin ulang token (diawali apify_api_) dari "
                    "console.apify.com/settings/integrations, tempel di panel → Atur → Token API Apify.")
        elif "402" in st["error"] or "credit" in st["error"].lower() or "limit" in st["error"].lower():
            hint = "\n\n<b>Kredit Apify habis atau batas paket tercapai.</b>"
        send(f"❌ Pencarian gagal.\n<code>{esc(st['error'][:300])}</code>{hint}", chat_id=chat_id)
        return
    msg = f"✅ Selesai: {st['found']} produk ditemukan dari {st['done']} kategori."
    if st["error"]:
        msg += f"\n⚠️ Sebagian kategori gagal: <code>{esc(st['error'][:150])}</code>"
    send(msg, chat_id=chat_id)
    send_list("top", limit=10, chat_id=chat_id)


def daily_digest():
    """Dikirim setelah pembaruan data harian."""
    try:
        send_list("top", limit=5)
        if _rows("gmv"):
            send_list("gmv", limit=5)
    except Exception as e:
        db.log("warn", f"Ringkasan Telegram gagal: {e}")


# ---------- Penerima pesan ----------

def handle(update):
    allowed = db.get_setting("telegram_chat_id").strip()
    if "callback_query" in update:
        q = update["callback_query"]
        chat = str(q["message"]["chat"]["id"])
        if chat != allowed:
            return
        data = q.get("data", "")
        try:
            call("answerCallbackQuery", callback_query_id=q["id"])
        except TelegramError:
            pass
        if data.startswith("l:"):
            send_list(data[2:], chat_id=chat)
        elif data.startswith("d:"):
            send_detail(int(data[2:]), chat_id=chat)
        elif data.startswith("f:"):
            pid = int(data[2:])
            with db.db() as c:
                row = c.execute("SELECT name, favorite FROM products WHERE id=?", (pid,)).fetchone()
                if row:
                    c.execute("UPDATE products SET favorite=? WHERE id=?", (0 if row["favorite"] else 1, pid))
            if row:
                base = db.get_setting("base_url").rstrip("/")
                if row["favorite"]:
                    send(f"Dihapus dari pilihan: {esc(row['name'][:60])}", chat_id=chat)
                else:
                    btn = [[{"text": "🎬 Upload video produk ini", "url": f"{base}/video?product={pid}"}]] \
                        if base.startswith("https://") else None
                    send(f"★ Dipilih: <b>{esc(row['name'][:80])}</b>\nSudah masuk Favorit di panel.", btn,
                         chat_id=chat)
        elif data == "s":
            send_status(chat_id=chat)
        elif data == "auto":
            handle({"message": {"chat": {"id": chat}, "text": "/temukan"}})
        return

    msg = update.get("message") or {}
    chat = str((msg.get("chat") or {}).get("id", ""))
    text = (msg.get("text") or "").strip()
    if not chat or not text:
        return
    if chat != allowed:
        # beri tahu Chat ID agar mudah diisi di Pengaturan
        try:
            send(f"Chat ID Anda: <code>{chat}</code>\nIsi angka ini di panel AffiliatePro → Atur → Chat ID.",
                 chat_id=chat)
        except TelegramError:
            pass
        return
    cmd, _, arg = text.partition(" ")
    cmd = cmd.lower().split("@")[0]
    if cmd in ("/start", "/menu", "menu"):
        send_menu(chat_id=chat)
    elif cmd in ("/top", "/gmv", "/naik", "/iklan", "/favorit"):
        send_list(cmd[1:], chat_id=chat)
    elif cmd == "/status":
        send_status(chat_id=chat)
    elif cmd in ("/temukan", "/rekomendasi"):
        import research
        if not db.get_setting("apify_token"):
            send("Token Apify belum diisi di panel.", chat_id=chat)
        elif research.discover_state["running"]:
            send("Pencarian otomatis sedang berjalan, tunggu hasilnya.", chat_id=chat)
        else:
            send(f"🔎 Mencari produk laris di {len(research.auto_keywords())} kategori… "
                 "Hasil dikirim ke sini setelah selesai (±1–2 menit per kategori).", chat_id=chat)
            research.discover_all(notify=lambda: discover_report(chat))
    elif cmd == "/cari":
        if not arg.strip():
            send("Contoh: <code>/cari kipas portable</code>", chat_id=chat)
            return
        send(f"🔎 Mencari <b>{esc(arg)}</b> di TikTok Shop… (1–3 menit)", chat_id=chat)
        import research
        try:
            n = research.search(arg.strip())
            import app
            rows = [p for p in app._product_rows("keyword=?", (arg.strip(),), "score")][:8]
            text_out = f"<b>Hasil '{esc(arg)}'</b> ({n} produk)\n\n" + \
                "\n\n".join(product_line(i + 1, p) for i, p in enumerate(rows))
            buttons = [[{"text": f"{i + 1}. Detail", "callback_data": f"d:{p['id']}"},
                        {"text": "✓ Pilih", "callback_data": f"f:{p['id']}"}] for i, p in enumerate(rows)]
            send(text_out if rows else "Tidak ada produk ditemukan.", buttons or None, chat_id=chat)
        except Exception as e:
            send(f"Gagal mencari: {esc(e)}", chat_id=chat)
    else:
        send_menu(chat_id=chat)


_offset = None


def poll_once():
    global _offset
    res = call("getUpdates", offset=_offset, timeout=25, allowed_updates=["message", "callback_query"])
    for upd in res.get("result", []):
        _offset = upd["update_id"] + 1
        try:
            handle(upd)
        except Exception as e:
            db.log("error", f"Bot Telegram: {e}")


def _loop():
    while True:
        if not db.get_setting("telegram_bot_token"):
            time.sleep(30)
            continue
        try:
            poll_once()
        except TelegramError as e:
            db.log("warn", f"Bot Telegram: {e}")
            time.sleep(60)
        except Exception as e:
            db.log("warn", f"Bot Telegram: {e}")
            time.sleep(15)


_started = False


def start():
    global _started
    import os
    if _started or os.environ.get("DISABLE_SCHEDULER") == "1":
        return
    _started = True
    try:
        call("deleteWebhook")  # getUpdates tidak bisa jalan kalau webhook aktif
    except Exception:
        pass
    threading.Thread(target=_loop, daemon=True, name="telebot").start()
