"""AffiliatePro — panel riset produk & antrean upload video TikTok affiliate."""
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import (Flask, abort, flash, jsonify, redirect, render_template, request,
                   send_from_directory, session, url_for)

import db
import creators as creators_mod
import research
import scheduler
import tiktok

BASE = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, template_folder=BASE, static_folder=None)
STATIC_FILES = {"style.css", "app.js"}


def _static(filename):
    if filename not in STATIC_FILES:
        abort(404)
    return send_from_directory(BASE, filename)


app.add_url_rule("/static/<path:filename>", endpoint="static", view_func=_static)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024 * 1024  # 4 GB per kiriman
app.permanent_session_lifetime = timedelta(days=30)

ALLOWED = {".mp4", ".mov", ".webm"}
STATUS_LABEL = {
    "baru": "Belum dijadwal", "terjadwal": "Terjadwal", "mengunggah": "Mengunggah",
    "diproses": "Diproses TikTok", "di_inbox": "Di inbox (pasang keranjang)",
    "terposting": "Terposting", "gagal": "Gagal",
}

db.init()


@app.context_processor
def helpers():
    def local(ts, fmt="%d %b %H:%M"):
        if not ts:
            return "-"
        dt = datetime.fromisoformat(str(ts).replace(" ", "T"))
        if not dt.tzinfo:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(scheduler.TZ).strftime(fmt)

    def rupiah(v):
        return "-" if v is None else "Rp" + f"{v:,.0f}".replace(",", ".")

    def angka(v):
        if v is None:
            return "-"
        v = float(v)
        if v >= 1_000_000:
            return f"{v / 1_000_000:.1f}jt".replace(".", ",")
        if v >= 1000:
            return f"{v / 1000:.1f}rb".replace(".", ",")
        return f"{v:.0f}"

    return {"local": local, "rupiah": rupiah, "angka": angka, "STATUS_LABEL": STATUS_LABEL,
            "csrf": session.get("csrf", "")}


def login_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if not session.get("ok"):
            return redirect(url_for("login", next=request.path))
        if request.method == "POST" and request.form.get("csrf", request.headers.get("X-CSRF")) \
                != session.get("csrf"):
            abort(400, "Token formulir tidak valid, muat ulang halaman.")
        return f(*a, **kw)
    return wrapper


@app.route("/login", methods=["GET", "POST"])
def login():
    password = os.environ.get("ADMIN_PASSWORD", "admin123")
    if request.method == "POST":
        if secrets.compare_digest(request.form.get("password", ""), password):
            session.permanent = True
            session["ok"] = True
            session["csrf"] = secrets.token_hex(16)
            return redirect(request.args.get("next") or url_for("dashboard"))
        flash("Kata sandi salah.", "error")
    return render_template("login.html", default_pw=password == "admin123")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------- Dashboard ----------

@app.route("/")
@login_required
def dashboard():
    today = datetime.now(scheduler.TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    t0 = today.astimezone(timezone.utc).isoformat()
    t1 = (today + timedelta(days=1)).astimezone(timezone.utc).isoformat()
    with db.db() as c:
        counts = {r["status"]: r["n"] for r in
                  c.execute("SELECT status, COUNT(*) n FROM videos GROUP BY status")}
        today_jobs = c.execute(
            """SELECT v.*, a.username FROM videos v LEFT JOIN accounts a ON a.id=v.account_id
               WHERE v.scheduled_at>=? AND v.scheduled_at<? ORDER BY v.scheduled_at""",
            (t0, t1)).fetchall()
        inbox = c.execute(
            """SELECT v.*, a.username FROM videos v LEFT JOIN accounts a ON a.id=v.account_id
               WHERE v.status='di_inbox' ORDER BY v.done_at DESC LIMIT 20""").fetchall()
        accounts = c.execute("SELECT * FROM accounts ORDER BY id").fetchall()
        logs = c.execute("SELECT * FROM logs ORDER BY id DESC LIMIT 12").fetchall()
        n_products = c.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    capacity = sum((a["daily_limit"] or 0) for a in accounts if a["active"])
    setup = {
        "tiktok": bool(db.get_setting("tiktok_client_key") and db.get_setting("base_url")),
        "akun": bool(accounts),
        "apify": bool(db.get_setting("apify_token")),
        "telegram": bool(db.get_setting("telegram_bot_token")),
    }
    return render_template("dashboard.html", counts=counts, today_jobs=today_jobs, inbox=inbox,
                           accounts=accounts, logs=logs, capacity=capacity, setup=setup,
                           n_products=n_products, mode=db.get_setting("post_mode"),
                           top=_product_rows(sort="score")[:6])


# ---------- Riset produk ----------

def _product_rows(where="1=1", args=(), sort="score"):
    with db.db() as c:
        products = [dict(r) for r in c.execute(f"SELECT * FROM products WHERE {where}", args)]
        snaps = {}
        for r in c.execute("SELECT product_ref, sold, taken_at FROM snapshots ORDER BY taken_at"):
            snaps.setdefault(r["product_ref"], []).append(dict(r))
        ads_by = {}
        for r in c.execute("SELECT product_ref, objective, landing, budget FROM ads WHERE product_ref IS NOT NULL "
                           "AND last_seen >= datetime('now', '-14 days')"):
            ads_by.setdefault(r["product_ref"], []).append(dict(r))
        vids_by = {r["product_ref"]: (r["ad"], r["n"]) for r in c.execute(
            "SELECT product_ref, SUM(is_ad) ad, COUNT(*) n FROM creator_videos "
            "WHERE product_ref IS NOT NULL GROUP BY product_ref")}
    for p in products:
        adv, nv = vids_by.get(p["id"], (0, 0))
        p["a"] = research.analyze(p, snaps.get(p["id"], []), ads_by.get(p["id"], []), adv or 0, nv)
        p["history"] = snaps.get(p["id"], [])
        vals = [s["sold"] for s in p["history"] if s["sold"] is not None][-20:]
        if len(vals) >= 2:
            lo, hi = min(vals), max(vals)
            rng = (hi - lo) or 1
            p["spark"] = " ".join(f"{i * 88 / (len(vals) - 1) + 1:.1f},{26 - (v - lo) / rng * 24:.1f}"
                                  for i, v in enumerate(vals))
        else:
            p["spark"] = None
    keys = {
        "score": lambda p: -p["a"]["score"],
        "laku": lambda p: -(p["a"]["per_day"] if p["a"]["per_day"] is not None else (p["sold"] or 0) / 1000),
        "terjual": lambda p: -(p["sold"] or 0),
        "komisi": lambda p: -(p["commission"] or 0),
        "baru": lambda p: -p["id"],
    }
    products.sort(key=keys.get(sort, keys["score"]))
    return products


@app.route("/produk")
@login_required
def products():
    q = request.args.get("q", "").strip()
    sort = request.args.get("sort", "score")
    iklan = request.args.get("iklan", "")
    fav = request.args.get("fav") == "1"
    where, args = ["1=1"], []
    if q:
        where.append("(name LIKE ? OR shop_name LIKE ? OR keyword LIKE ?)")
        args += [f"%{q}%"] * 3
    if iklan in ("ya", "tidak", "belum"):
        where.append("ad_status=?")
        args.append(iklan)
    if fav:
        where.append("favorite=1")
    rows = _product_rows(" AND ".join(where), args, sort)
    keywords = []
    with db.db() as c:
        keywords = [r[0] for r in c.execute(
            "SELECT DISTINCT keyword FROM products WHERE keyword IS NOT NULL ORDER BY id DESC LIMIT 12")]
    return render_template("products.html", products=rows, q=q, sort=sort, iklan=iklan, fav=fav,
                           keywords=keywords, has_apify=bool(db.get_setting("apify_token")))


@app.route("/produk/cari", methods=["POST"])
@login_required
def products_search():
    kw = request.form.get("keyword", "").strip()
    if not kw:
        flash("Isi kata kunci produk dulu.", "error")
        return redirect(url_for("products"))
    try:
        n = research.search(kw)
        flash(f"{n} produk untuk '{kw}' berhasil diperbarui.", "ok")
    except research.ResearchError as e:
        flash(str(e), "error")
    return redirect(url_for("products", q=kw))


@app.route("/produk/refresh", methods=["POST"])
@login_required
def products_refresh():
    """Ambil ulang semua kata kunci agar riwayat penjualan (volume/hari) terbentuk."""
    with db.db() as c:
        kws = [r[0] for r in c.execute("SELECT DISTINCT keyword FROM products WHERE keyword IS NOT NULL")]
    total, errors = 0, []
    for kw in kws:
        try:
            total += research.search(kw)
        except research.ResearchError as e:
            errors.append(str(e))
            break
    flash(f"Diperbarui: {total} produk dari {len(kws)} kata kunci." if not errors else errors[0],
          "error" if errors else "ok")
    return redirect(url_for("products"))


@app.route("/produk/tambah", methods=["POST"])
@login_required
def products_add():
    f = request.form
    item = {k: f.get(k) for k in ("name", "url", "price", "sold", "commission", "shop_name", "rating")}
    if not item["name"]:
        flash("Nama produk wajib diisi.", "error")
    else:
        research.save_items([item], "manual")
        flash("Produk ditambahkan.", "ok")
    return redirect(url_for("products"))


# ---------- Radar iklan ----------

@app.route("/iklan")
@login_required
def ads():
    show = request.args.get("show", "")
    q = request.args.get("q", "").strip()
    where, args = ["1=1"], []
    if show == "cocok":
        where.append("a.product_ref IS NOT NULL")
    elif show == "belum":
        where.append("a.product_ref IS NULL")
    if q:
        where.append("(a.title LIKE ? OR a.brand LIKE ? OR a.keyword LIKE ?)")
        args += [f"%{q}%"] * 3
    with db.db() as c:
        rows = c.execute(f"""SELECT a.*, p.name AS pname, p.id AS pid FROM ads a
                             LEFT JOIN products p ON p.id=a.product_ref WHERE {' AND '.join(where)}
                             ORDER BY a.last_seen DESC, COALESCE(a.ctr, 999), a.likes DESC LIMIT 300""",
                         args).fetchall()
        stats = c.execute("""SELECT COUNT(*) n, SUM(product_ref IS NOT NULL) m,
                             COUNT(DISTINCT brand) b FROM ads""").fetchone()
    advertised = _product_rows("ad_status='ya'", (), "score")
    gmv = sorted([p for p in _product_rows(sort="score") if p["a"]["gmv"]["level"]],
                 key=lambda p: (-p["a"]["gmv"]["score"], -p["a"]["score"]))
    return render_template("ads.html", ads=rows, stats=stats, show=show, q=q, advertised=advertised, gmv=gmv,
                           has_apify=bool(db.get_setting("apify_token")))


@app.route("/iklan/cari", methods=["POST"])
@login_required
def ads_search():
    kw = request.form.get("keyword", "").strip()
    try:
        n = research.search_ads(kw)
        flash(f"{n} iklan aktif ditemukan{(' untuk ' + repr(kw)) if kw else ''}. Produk yang cocok sudah ditandai.", "ok")
    except research.ResearchError as e:
        flash(str(e), "error")
    return redirect(url_for("ads", q=kw))


@app.route("/iklan/<int:aid>/cari-produk", methods=["POST"])
@login_required
def ad_find_product(aid):
    """Cari produk TikTok Shop berdasarkan merek iklan, lalu cocokkan."""
    with db.db() as c:
        ad = c.execute("SELECT * FROM ads WHERE id=?", (aid,)).fetchone()
    if not ad:
        abort(404)
    kw = (ad["brand"] or ad["title"] or "")[:60]
    try:
        n = research.search(kw)
        with db.db() as c:
            ad2 = c.execute("SELECT product_ref FROM ads WHERE id=?", (aid,)).fetchone()
        flash(f"{n} produk '{kw}' diambil." + (" Iklan berhasil dicocokkan ke produk." if ad2["product_ref"]
              else " Belum ada yang cocok otomatis — pilih manual di halaman ini."), "ok")
    except research.ResearchError as e:
        flash(str(e), "error")
    return redirect(url_for("ads", q=ad["brand"] or ""))


@app.route("/iklan/<int:aid>/tautkan", methods=["POST"])
@login_required
def ad_link(aid):
    pid = request.form.get("product_ref") or None
    with db.db() as c:
        c.execute("UPDATE ads SET product_ref=?, match_reason=? WHERE id=?",
                  (pid, "ditautkan manual" if pid else None, aid))
    research.relink_ads()
    flash("Tautan iklan diperbarui.", "ok")
    return redirect(request.referrer or url_for("ads"))


# ---------- Pelajari afiliator ----------

@app.route("/afiliator")
@login_required
def creators():
    rows, _ = creators_mod.creator_rows()
    sort = request.args.get("sort", "score")
    key = {"score": lambda c: -(c["a"]["score"] if c["a"] else -1),
           "views": lambda c: -(c["a"]["median"] if c["a"] else -1),
           "followers": lambda c: -(c["followers"] or 0),
           "baru": lambda c: -c["id"]}.get(sort)
    rows.sort(key=key)
    return render_template("creators.html", creators=rows, sort=sort,
                           has_apify=bool(db.get_setting("apify_token")))


@app.route("/afiliator/tambah", methods=["POST"])
@login_required
def creators_add():
    names = [n for n in re.split(r"[\s,]+", request.form.get("usernames", "")) if n.strip()][:10]
    ok, errs = 0, []
    for n in names:
        try:
            creators_mod.scrape_creator(n)
            ok += 1
        except research.ResearchError as e:
            errs.append(str(e))
    if ok:
        flash(f"{ok} afiliator dianalisis.", "ok")
    for e in errs[:3]:
        flash(e, "error")
    return redirect(url_for("creators"))


@app.route("/afiliator/analisis-baru", methods=["POST"])
@login_required
def creators_scrape_pending():
    with db.db() as c:
        names = [r[0] for r in c.execute(
            "SELECT username FROM creators WHERE last_scraped IS NULL ORDER BY id LIMIT 10")]
    ok = 0
    for n in names:
        try:
            creators_mod.scrape_creator(n)
            ok += 1
        except research.ResearchError as e:
            flash(str(e), "error")
    flash(f"{ok} afiliator baru dianalisis.", "ok")
    return redirect(url_for("creators"))


@app.route("/afiliator/<int:cid>")
@login_required
def creator_detail(cid):
    rows, vids = creators_mod.creator_rows()
    cr = next((c for c in rows if c["id"] == cid), None)
    if not cr:
        abort(404)
    videos = sorted(vids.get(cid, []), key=lambda v: -(v["views"] or 0))
    with db.db() as c:
        snaps = c.execute("SELECT followers, taken_at FROM creator_snaps WHERE creator_id=? ORDER BY taken_at",
                          (cid,)).fetchall()
        src = c.execute("SELECT id, name FROM products WHERE id=?", (cr["source_product"],)).fetchone() \
            if cr["source_product"] else None
    growth = None
    if len(snaps) >= 2 and snaps[0]["followers"]:
        growth = snaps[-1]["followers"] - snaps[0]["followers"]
    return render_template("creator_detail.html", c=cr, a=cr["a"], videos=videos, growth=growth, src=src)


@app.route("/afiliator/<int:cid>/aksi", methods=["POST"])
@login_required
def creator_action(cid):
    with db.db() as c:
        cr = c.execute("SELECT username FROM creators WHERE id=?", (cid,)).fetchone()
        if not cr:
            abort(404)
        if request.form.get("action") == "hapus":
            c.execute("DELETE FROM creators WHERE id=?", (cid,))
            flash("Afiliator dihapus dari pantauan.", "ok")
            return redirect(url_for("creators"))
        if "note" in request.form:
            c.execute("UPDATE creators SET note=? WHERE id=?", (request.form["note"], cid))
            flash("Catatan disimpan.", "ok")
            return redirect(url_for("creator_detail", cid=cid))
    try:
        n = creators_mod.scrape_creator(cr["username"])
        flash(f"{n} video @{cr['username']} diperbarui.", "ok")
    except research.ResearchError as e:
        flash(str(e), "error")
    return redirect(url_for("creator_detail", cid=cid))


@app.route("/afiliator/hook")
@login_required
def hooks():
    t = request.args.get("t", "")
    rows = creators_mod.hook_library(120)
    types = sorted({r["type"] for r in rows})
    if t:
        rows = [r for r in rows if r["type"] == t]
    return render_template("hooks.html", hooks=rows, types=types, t=t)


@app.route("/produk/<int:pid>/kreator", methods=["POST"])
@login_required
def product_creators(pid):
    with db.db() as c:
        p = c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    if not p:
        abort(404)
    try:
        names = creators_mod.discover(dict(p))
        flash(f"{len(names)} afiliator yang promosi produk ini ditambahkan. Tekan 'Analisis afiliator baru' "
              "untuk mempelajari video mereka." if names else "Belum ada afiliator yang ditemukan.",
              "ok" if names else "error")
    except research.ResearchError as e:
        flash(str(e), "error")
        return redirect(url_for("product_detail", pid=pid))
    return redirect(url_for("creators"))


# ---------- Rekomendasi ----------

@app.route("/rekomendasi")
@login_required
def recommend():
    f = request.args.get("f", "")
    rows = _product_rows(sort="score")
    if f == "iklan":
        rows = [p for p in rows if p["a"]["ads_active"]]
    elif f == "naik":
        rows = [p for p in rows if p["a"]["trend"] == "naik"]
    elif f == "gmv":
        rows = sorted([p for p in rows if p["a"]["gmv"]["level"]], key=lambda p: -p["a"]["gmv"]["score"])
    elif f == "layak":
        rows = [p for p in rows if p["a"]["verdict"] == "Layak dipromosikan"]
    allrows = _product_rows(sort="score")
    summary = {
        "total": len(allrows),
        "layak": sum(p["a"]["verdict"] == "Layak dipromosikan" for p in allrows),
        "naik": sum(p["a"]["trend"] == "naik" for p in allrows),
        "iklan": sum(p["a"]["ads_active"] for p in allrows),
        "gmv": sum(bool(p["a"]["gmv"]["level"]) for p in allrows),
    }
    return render_template("recommend.html", products=rows[:60], f=f, summary=summary,
                           last=db.get_setting("last_auto_refresh"), disc=research.discover_state,
                           n_kw=len(research.auto_keywords()), has_apify=bool(db.get_setting("apify_token")))


def _discover_notify():
    import telebot
    telebot.send(f"✅ Penemuan produk selesai: {research.discover_state['found']} produk.")
    telebot.send_list("top", limit=10)


@app.route("/rekomendasi/temukan", methods=["POST"])
@login_required
def discover():
    if not db.get_setting("apify_token"):
        flash("Isi token Apify dulu di Pengaturan.", "error")
    elif research.discover_all(notify=_discover_notify if db.get_setting("telegram_bot_token") else None):
        flash(f"Mencari produk di {len(research.auto_keywords())} kategori. Proses berjalan di latar belakang "
              "(sekitar 1–2 menit per kategori). Halaman ini akan diperbarui otomatis.", "ok")
    else:
        flash("Pencarian otomatis sedang berjalan.", "ok")
    return redirect(url_for("recommend"))


@app.route("/rekomendasi/status")
@login_required
def discover_status():
    return jsonify(research.discover_state)


@app.route("/produk/<int:pid>")
@login_required
def product_detail(pid):
    rows = _product_rows("id=?", (pid,))
    if not rows:
        abort(404)
    p = rows[0]
    with db.db() as c:
        vids = c.execute("""SELECT v.*, a.username FROM videos v LEFT JOIN accounts a ON a.id=v.account_id
                            WHERE product_ref=? ORDER BY v.id DESC""", (pid,)).fetchall()
        ads_rows = c.execute("SELECT * FROM ads WHERE product_ref=? ORDER BY last_seen DESC", (pid,)).fetchall()
        promoters = c.execute("""SELECT c.id, c.username, c.followers, COUNT(v.id) n, MAX(v.views) top
                                 FROM creators c LEFT JOIN creator_videos v ON v.creator_id=c.id AND v.product_ref=?
                                 WHERE c.source_product=? OR v.id IS NOT NULL
                                 GROUP BY c.id ORDER BY top DESC""", (pid, pid)).fetchall()
    return render_template("product_detail.html", p=p, videos=vids, links=research.ad_check_links(p),
                           ads=ads_rows, promoters=promoters)


@app.route("/produk/<int:pid>/ubah", methods=["POST"])
@login_required
def product_update(pid):
    f = request.form
    with db.db() as c:
        if "ad_status" in f:
            c.execute("UPDATE products SET ad_status=?, ad_source='manual' WHERE id=?",
                      (f["ad_status"], pid))
        if "favorite" in f:
            c.execute("UPDATE products SET favorite=? WHERE id=?", (int(f["favorite"]), pid))
        if "note" in f:
            c.execute("UPDATE products SET note=? WHERE id=?", (f["note"], pid))
        if "sold" in f and f["sold"].strip():
            sold = int(float(f["sold"]))
            c.execute("UPDATE products SET sold=? WHERE id=?", (sold, pid))
            c.execute("INSERT INTO snapshots(product_ref, sold) VALUES(?,?)", (pid, sold))
        if f.get("delete") == "1":
            c.execute("DELETE FROM products WHERE id=?", (pid,))
            flash("Produk dihapus.", "ok")
            return redirect(url_for("products"))
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify(ok=True)
    return redirect(request.referrer or url_for("product_detail", pid=pid))


# ---------- Antrean video ----------

@app.route("/video")
@login_required
def videos():
    status = request.args.get("status", "")
    with db.db() as c:
        q = """SELECT v.*, a.username FROM videos v LEFT JOIN accounts a ON a.id=v.account_id"""
        args = []
        if status:
            q += " WHERE v.status=?"
            args.append(status)
        q += " ORDER BY CASE v.status WHEN 'baru' THEN 0 WHEN 'gagal' THEN 1 ELSE 2 END, " \
             "v.scheduled_at IS NULL, v.scheduled_at, v.id DESC LIMIT 500"
        rows = c.execute(q, args).fetchall()
        accounts = c.execute("SELECT * FROM accounts WHERE active=1 ORDER BY id").fetchall()
        counts = {r["status"]: r["n"] for r in
                  c.execute("SELECT status, COUNT(*) n FROM videos GROUP BY status")}
    prods = _product_rows(sort="score")[:300]
    return render_template("videos.html", videos=rows, accounts=accounts, products=prods,
                           status=status, counts=counts, mode=db.get_setting("post_mode"))


@app.route("/video/unggah", methods=["POST"])
@login_required
def videos_upload():
    files = request.files.getlist("files")
    caption = request.form.get("caption", "").strip()
    pref = request.form.get("product_ref") or None
    account = request.form.get("account_id") or None
    pname, plink = request.form.get("product_name", "").strip(), request.form.get("product_link", "").strip()
    if pref:
        with db.db() as c:
            p = c.execute("SELECT name, url FROM products WHERE id=?", (pref,)).fetchone()
        if p:
            pname, plink = pname or p["name"], plink or (p["url"] or "")
    added = 0
    for f in files:
        ext = os.path.splitext(f.filename or "")[1].lower()
        if ext not in ALLOWED:
            continue
        name = f"{uuid.uuid4().hex}{ext}"
        path = os.path.join(db.VIDEO_DIR, name)
        f.save(path)
        with db.db() as c:
            c.execute("""INSERT INTO videos(filename, original_name, size, caption, product_ref,
                         product_name, product_link, account_id) VALUES(?,?,?,?,?,?,?,?)""",
                      (name, f.filename, os.path.getsize(path), caption, pref, pname, plink, account))
        added += 1
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify(added=added)
    flash(f"{added} video ditambahkan ke antrean." if added else "Tidak ada file video yang valid.",
          "ok" if added else "error")
    return redirect(url_for("videos"))


@app.route("/video/jadwalkan", methods=["POST"])
@login_required
def videos_schedule():
    ids = [int(i) for i in request.form.getlist("ids")] or None
    try:
        n = scheduler.plan_schedule(ids)
        flash(f"{n} video dijadwalkan merata ke akun & jam posting." if n else
              "Tidak ada video baru untuk dijadwalkan.", "ok" if n else "error")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("videos"))


@app.route("/video/aksi", methods=["POST"])
@login_required
def videos_action():
    ids = [int(i) for i in request.form.getlist("ids")]
    action = request.form.get("action")
    if not ids:
        flash("Pilih video dulu.", "error")
        return redirect(url_for("videos"))
    marks = ",".join("?" * len(ids))
    with db.db() as c:
        if action == "hapus":
            for r in c.execute(f"SELECT filename FROM videos WHERE id IN ({marks})", ids).fetchall():
                try:
                    os.remove(os.path.join(db.VIDEO_DIR, r["filename"]))
                except OSError:
                    pass
            c.execute(f"DELETE FROM videos WHERE id IN ({marks})", ids)
        elif action == "batal":
            c.execute(f"UPDATE videos SET status='baru', scheduled_at=NULL WHERE id IN ({marks}) "
                      "AND status IN ('terjadwal','gagal')", ids)
        elif action == "sekarang":
            c.execute(f"UPDATE videos SET status='terjadwal', scheduled_at=?, attempts=0 WHERE id IN ({marks}) "
                      "AND account_id IS NOT NULL AND status IN ('baru','terjadwal','gagal')",
                      [datetime.now(timezone.utc).isoformat()] + ids)
        elif action == "selesai":
            c.execute(f"UPDATE videos SET status='terposting', done_at=CURRENT_TIMESTAMP "
                      f"WHERE id IN ({marks}) AND status='di_inbox'", ids)
    flash("Aksi diterapkan.", "ok")
    return redirect(request.referrer or url_for("videos"))


@app.route("/video/<int:vid>/ubah", methods=["POST"])
@login_required
def video_update(vid):
    f = request.form
    with db.db() as c:
        c.execute("""UPDATE videos SET caption=?, product_name=?, product_link=?,
                     account_id=COALESCE(?, account_id) WHERE id=?""",
                  (f.get("caption", ""), f.get("product_name", ""), f.get("product_link", ""),
                   f.get("account_id") or None, vid))
    flash("Video diperbarui.", "ok")
    return redirect(request.referrer or url_for("videos"))


@app.route("/video/file/<path:name>")
@login_required
def video_file(name):
    return send_from_directory(db.VIDEO_DIR, name)


# ---------- Akun TikTok ----------

@app.route("/akun")
@login_required
def accounts():
    with db.db() as c:
        rows = c.execute("""SELECT a.*, (SELECT COUNT(*) FROM videos v WHERE v.account_id=a.id
                            AND v.status IN ('di_inbox','terposting')) AS sent
                            FROM accounts a ORDER BY id""").fetchall()
    ready = bool(db.get_setting("tiktok_client_key") and db.get_setting("tiktok_client_secret")
                 and db.get_setting("base_url"))
    return render_template("accounts.html", accounts=rows, ready=ready,
                           redirect_uri=tiktok.redirect_uri() if db.get_setting("base_url") else "")


@app.route("/akun/hubungkan")
@login_required
def account_connect():
    state = secrets.token_urlsafe(16)
    session["oauth_state"] = state
    return redirect(tiktok.auth_url(state))


@app.route("/tiktok/callback")
@login_required
def tiktok_callback():
    if request.args.get("error"):
        flash(f"TikTok menolak: {request.args.get('error_description') or request.args['error']}", "error")
        return redirect(url_for("accounts"))
    if request.args.get("state") != session.pop("oauth_state", None):
        flash("Sesi login TikTok kedaluwarsa, coba lagi.", "error")
        return redirect(url_for("accounts"))
    try:
        tok = tiktok.exchange_code(request.args.get("code", ""))
        try:
            user = tiktok.get_user(tok["access_token"])
        except tiktok.TikTokError:
            user = {}
        tiktok.save_token(tok, user)
        flash(f"Akun @{user.get('username') or user.get('display_name') or 'TikTok'} terhubung.", "ok")
    except tiktok.TikTokError as e:
        flash(str(e), "error")
    return redirect(url_for("accounts"))


@app.route("/akun/<int:aid>/ubah", methods=["POST"])
@login_required
def account_update(aid):
    f = request.form
    with db.db() as c:
        if f.get("delete") == "1":
            c.execute("DELETE FROM accounts WHERE id=?", (aid,))
        else:
            c.execute("UPDATE accounts SET daily_limit=?, active=? WHERE id=?",
                      (max(1, min(25, int(f.get("daily_limit") or 15))), 1 if f.get("active") else 0, aid))
    flash("Akun diperbarui.", "ok")
    return redirect(url_for("accounts"))


# ---------- Pengaturan ----------

SETTING_KEYS = ["apify_token", "apify_actor", "apify_input", "apify_ads_actor", "apify_ads_input",
                "apify_creator_actor", "apify_creator_input", "apify_affiliate_actor", "apify_affiliate_input",
                "auto_refresh", "auto_refresh_time", "auto_keywords", "auto_discover_daily", "tiktok_client_key", "tiktok_client_secret",
                "base_url", "post_mode", "default_daily_limit", "window_start", "window_end",
                "min_gap_minutes", "delete_after_upload", "telegram_bot_token", "telegram_chat_id",
                "hot_threshold", "good_threshold"]
SECRET_KEYS = {"apify_token", "tiktok_client_secret", "telegram_bot_token"}


@app.route("/pengaturan", methods=["GET", "POST"])
@login_required
def settings():
    if request.method == "POST":
        for k in SETTING_KEYS:
            if k not in request.form and k not in ("delete_after_upload", "auto_refresh", "auto_discover_daily"):
                continue
            v = request.form.get(k, "").strip()
            if k in ("delete_after_upload", "auto_refresh", "auto_discover_daily"):
                v = "1" if request.form.get(k) else "0"
            if k in SECRET_KEYS and v.startswith("••••"):
                continue  # tidak diubah
            if k == "base_url" and v:
                v = v.rstrip("/")
                if v.startswith("http://") and "localhost" not in v and "127.0.0.1" not in v:
                    v = "https://" + v[len("http://"):]
                elif not v.startswith("http"):
                    v = "https://" + v
            if k in ("telegram_bot_token", "telegram_chat_id", "apify_token",
                     "tiktok_client_key", "tiktok_client_secret"):
                v = v.replace(" ", "")
            db.set_setting(k, v)
        flash("Pengaturan disimpan.", "ok")
        return redirect(url_for("settings"))
    values = {k: db.get_setting(k) for k in SETTING_KEYS}
    masked = {k: (("••••" + values[k][-4:]) if values[k] and k in SECRET_KEYS else values[k]) for k in values}
    env_locked = {k for k in SETTING_KEYS if os.environ.get(k.upper())}
    if not values["base_url"]:
        masked["base_url_hint"] = request.host_url.rstrip("/")
    with db.db() as c:
        verifs = [r["key"][7:] for r in c.execute("SELECT key FROM settings WHERE key LIKE 'verify:%'")]
    return render_template("settings.html", s=masked, env_locked=env_locked, verifs=verifs,
                           host=request.host_url.rstrip("/"))


@app.route("/pengaturan/tes-telegram", methods=["POST"])
@login_required
def test_telegram():
    import telebot
    try:
        telebot.send("✅ Tes notifikasi AffiliatePro berhasil.\nKetik /menu untuk melihat rekomendasi produk.")
        flash("Pesan tes terkirim. Cek Telegram Anda.", "ok")
    except Exception as e:
        flash(f"Telegram gagal: {e}", "error")
    return redirect(url_for("settings"))


# ---------- Halaman publik: verifikasi TikTok, Terms, Privacy ----------

@app.route("/<name>.txt")
def verify_file(name):
    """Sajikan file verifikasi URL dari TikTok for Developers (mis. tiktokXXXX.txt)."""
    content = db.get_setting(f"verify:{name}.txt")
    if not content:
        abort(404)
    return content, 200, {"Content-Type": "text/plain; charset=utf-8"}


@app.route("/pengaturan/verifikasi", methods=["POST"])
@login_required
def upload_verify():
    f = request.files.get("file")
    if not f or not (f.filename or "").lower().endswith(".txt"):
        flash("Pilih file .txt verifikasi dari TikTok.", "error")
        return redirect(url_for("settings"))
    name = os.path.basename(f.filename)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.txt", name):
        flash("Nama file verifikasi tidak valid.", "error")
        return redirect(url_for("settings"))
    db.set_setting(f"verify:{name}", f.read(4096).decode("utf-8", "ignore").strip())
    flash(f"File verifikasi terpasang di {request.host_url}{name} — sekarang tekan Verify di TikTok.", "ok")
    return redirect(url_for("settings"))


@app.route("/terms")
def terms():
    return render_template("legal.html", kind="terms")


@app.route("/privacy")
def privacy():
    return render_template("legal.html", kind="privacy")


@app.route("/health")
def health():
    return {"ok": True}


scheduler.start()
import telebot  # noqa: E402
telebot.start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)), debug=False)
