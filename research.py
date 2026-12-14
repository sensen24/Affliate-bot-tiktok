"""Riset produk affiliate: ambil data dari Apify, simpan, dan nilai seberapa laku."""
import json
import re
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timezone

import db


class ResearchError(Exception):
    pass


# Nama kolom berbeda-beda antar scraper Apify, jadi kita coba beberapa kemungkinan.
FIELDS = {
    "product_id": ["product_id", "productId", "id", "item_id", "itemId"],
    "name": ["title", "name", "product_name", "productName", "product_title"],
    "url": ["url", "product_url", "productUrl", "link", "pdp_url"],
    "image": ["image", "cover", "image_url", "imageUrl", "main_image", "thumbnail", "images"],
    "price": ["price", "sale_price", "salePrice", "min_price", "current_price", "real_price"],
    "sold": ["sold_count", "sold", "sales", "total_sold", "soldCount", "sales_count", "sold_num"],
    "rating": ["rating", "product_rating", "star", "average_rating"],
    "reviews": ["review_count", "reviews", "reviewCount", "rating_count", "comments"],
    "commission": ["commission", "commission_rate", "commissionRate", "affiliate_commission"],
    "shop_name": ["shop_name", "seller_name", "shopName", "sellerName", "store_name", "seller"],
    "shop_url": ["shop_url", "seller_url", "shopUrl", "store_url"],
    "creators": ["creator_count", "creators", "affiliate_count", "creatorCount", "kol_count"],
    "ads": ["is_ad", "has_ads", "ads", "ad_count", "is_promoted", "sponsored", "ads_count"],
}


def _dig(item, keys):
    for k in keys:
        if k in item and item[k] not in (None, "", []):
            return item[k]
        for parent in ("product", "seller", "shop", "stats", "data"):
            sub = item.get(parent)
            if isinstance(sub, dict) and sub.get(k) not in (None, "", []):
                return sub[k]
    return None


def _num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, dict):
        for k in ("value", "amount", "min", "count", "sale_price"):
            if k in v:
                return _num(v[k])
        return None
    s = str(v).strip().lower().replace("rp", "").replace("terjual", "").replace("sold", "")
    mult = 1
    if s.endswith(("rb", "k")):
        mult, s = 1000, s.rstrip("rbk ")
    elif s.endswith(("jt", "m")):
        mult, s = 1_000_000, s.rstrip("jtm ")
    s = s.replace("+", "").replace("%", "").strip()
    # "10,5" (koma desimal) vs "12.500" (titik ribuan)
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    s = s.replace(",", ".")
    m = re.search(r"\d+(\.\d+)?", s)
    return float(m.group()) * mult if m else None


GMV_KEYS = ["gmv_max", "is_gmv_max", "gmvMax", "ad_gmv", "ads_gmv", "adGmv", "ad_revenue", "adRevenue",
            "ads_revenue", "ad_ratio", "adRatio", "ads_ratio", "ad_sales_ratio", "promoted", "is_promoted",
            "video_ads", "ad_videos", "adVideoCount"]


def gmv_hint(item):
    """Ambil sinyal iklan toko langsung dari data scraper (kalau tersedia)."""
    found = []
    def walk(o, depth=0):
        if depth > 2 or not isinstance(o, dict):
            return
        for k, v in o.items():
            if k in GMV_KEYS and v not in (None, "", 0, False, "0", [], {}):
                found.append(f"{k}={v}" if not isinstance(v, (dict, list)) else k)
            elif isinstance(v, dict):
                walk(v, depth + 1)
    walk(item)
    return "; ".join(found)[:300] or None


def normalize(item):
    out = {k: _dig(item, keys) for k, keys in FIELDS.items()}
    out["gmv_hint"] = gmv_hint(item)
    if isinstance(out["image"], list):
        out["image"] = out["image"][0] if out["image"] else None
    if isinstance(out["image"], dict):
        out["image"] = out["image"].get("url") or next(iter(out["image"].values()), None)
    for k in ("price", "rating", "commission"):
        out[k] = _num(out[k])
    for k in ("sold", "reviews", "creators"):
        n = _num(out[k])
        out[k] = int(n) if n is not None else None
    if out["commission"] is not None and 0 < out["commission"] < 1:
        out["commission"] *= 100  # 0.12 -> 12%
    ads = out.pop("ads")
    if ads is None:
        out["ad_status"] = None
    else:
        n = _num(ads) if not isinstance(ads, bool) else int(ads)
        out["ad_status"] = "ya" if (ads is True or (n or 0) > 0) else "tidak"
    if not out["product_id"]:
        m = re.search(r"(\d{10,})", str(out["url"] or ""))
        out["product_id"] = m.group(1) if m else (out["name"] or "")[:80]
    out["product_id"] = str(out["product_id"])
    return out


def _apify(actor_key, input_key, keyword, extra=None):
    token = db.get_setting("apify_token")
    actor = db.get_setting(actor_key).replace("/", "~")
    if not token:
        raise ResearchError("Token Apify belum diisi di Pengaturan.")
    template = db.get_setting(input_key)
    try:
        filled = template.replace("{keyword}", (keyword or "").replace('"', "'"))
        for k, v in (extra or {}).items():
            filled = filled.replace("{" + k + "}", str(v).replace('"', "'"))
        body = json.loads(filled)
    except ValueError:
        raise ResearchError("Format input Apify di Pengaturan bukan JSON yang valid.")
    if not keyword:  # kata kunci kosong = ambil semua iklan teratas
        body = {k: v for k, v in body.items() if v != ""}
    url = (f"https://api.apify.com/v2/acts/{urllib.parse.quote(actor)}/run-sync-get-dataset-items"
           f"?token={urllib.parse.quote(token)}&timeout=280")
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=320) as r:
            items = json.loads(r.read().decode() or "[]")
    except urllib.error.HTTPError as e:
        raise ResearchError(f"Apify error {e.code}: {e.read().decode(errors='ignore')[:300]}")
    except urllib.error.URLError as e:
        raise ResearchError(f"Tidak bisa menghubungi Apify: {e.reason}")
    if isinstance(items, dict):
        items = items.get("items") or items.get("data") or []
    return items


def run_apify(keyword):
    return _apify("apify_actor", "apify_input", keyword)


def save_items(items, keyword):
    saved = 0
    for raw in items:
        if not isinstance(raw, dict):
            continue
        p = normalize(raw)
        if not p["name"]:
            continue
        with db.db() as c:
            row = c.execute("SELECT id, ad_status, ad_source FROM products WHERE product_id=?",
                            (p["product_id"],)).fetchone()
            ad_status = p["ad_status"]
            if row:
                # status iklan yang diisi manual tidak ditimpa
                if row["ad_source"] == "manual" or ad_status is None:
                    ad_status, ad_source = row["ad_status"], row["ad_source"]
                else:
                    ad_source = "otomatis"
                c.execute(
                    """UPDATE products SET name=?, url=COALESCE(?,url), image=COALESCE(?,image),
                       price=COALESCE(?,price), sold=COALESCE(?,sold), rating=COALESCE(?,rating),
                       reviews=COALESCE(?,reviews), commission=COALESCE(?,commission),
                       shop_name=COALESCE(?,shop_name), shop_url=COALESCE(?,shop_url),
                       creators=COALESCE(?,creators), ad_status=?, ad_source=?, raw=?, gmv_hint=?,
                       updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                    (p["name"], p["url"], p["image"], p["price"], p["sold"], p["rating"],
                     p["reviews"], p["commission"], p["shop_name"], p["shop_url"], p["creators"],
                     ad_status, ad_source, json.dumps(raw)[:20000], p["gmv_hint"], row["id"]))
                ref = row["id"]
            else:
                cur = c.execute(
                    """INSERT INTO products(product_id, name, url, image, price, sold, rating, reviews,
                       commission, shop_name, shop_url, creators, ad_status, ad_source, keyword, raw, gmv_hint)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (p["product_id"], p["name"], p["url"], p["image"], p["price"], p["sold"],
                     p["rating"], p["reviews"], p["commission"], p["shop_name"], p["shop_url"],
                     p["creators"], ad_status or "belum", "otomatis" if ad_status else None,
                     keyword, json.dumps(raw)[:20000], p["gmv_hint"]))
                ref = cur.lastrowid
            if p["sold"] is not None:
                c.execute("INSERT INTO snapshots(product_ref, sold, price) VALUES(?,?,?)",
                          (ref, p["sold"], p["price"]))
        saved += 1
    return saved


def search(keyword):
    items = run_apify(keyword)
    n = save_items(items, keyword)
    relink_ads()
    db.log("info", f"Riset '{keyword}': {n} produk disimpan dari {len(items)} hasil Apify")
    return n


# ---------- Radar iklan (TikTok Creative Center) ----------

AD_FIELDS = {
    "ad_id": ["ad_id", "adId", "id", "material_id", "materialId", "video_id"],
    "title": ["ad_title", "adTitle", "title", "ad_text", "adText", "caption", "text", "description"],
    "brand": ["brand_name", "brandName", "brand", "advertiser", "advertiser_name", "advertiserName"],
    "landing": ["landing_page", "landingPage", "landing_page_url", "landingPageUrl", "url_landing", "destination_url"],
    "video": ["video_url", "videoUrl", "video", "mp4", "video_info"],
    "cover": ["cover", "cover_url", "coverUrl", "thumbnail", "image"],
    "likes": ["likes", "like", "like_count", "likeCount", "digg_count"],
    "ctr": ["ctrTopPercent", "ctr_top_percent", "ctr", "ctr_rank", "ctrPercentile"],
    "budget": ["budget", "budget_level", "budgetLevel", "cost_level"],
    "industry": ["industry", "industry_name", "industryName", "industry_key"],
    "objective": ["objective", "objective_key", "campaign_objective", "objectiveName"],
}

STOP = {"official", "store", "shop", "toko", "original", "ori", "murah", "promo", "the", "dan", "untuk",
        "with", "and", "for", "new", "baru", "free", "gratis", "best", "terbaik", "premium", "indonesia",
        "produk", "beli", "diskon", "sale", "ready", "stock", "stok", "mall", "tiktok", "pcs", "isi"}


def _tokens(text):
    return {t for t in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(t) >= 4 and t not in STOP}


def normalize_ad(item):
    out = {k: _dig(item, keys) for k, keys in AD_FIELDS.items()}
    for k in ("video", "cover"):
        v = out[k]
        if isinstance(v, dict):
            v = v.get("url") or v.get("video_url") or next((x for x in v.values() if isinstance(x, str)), None)
        if isinstance(v, list):
            v = v[0] if v else None
        out[k] = v
    if isinstance(out["industry"], dict):
        out["industry"] = out["industry"].get("label") or out["industry"].get("value")
    n = _num(out["likes"])
    out["likes"] = int(n) if n is not None else None
    out["ctr"] = _num(out["ctr"]) if not isinstance(out["ctr"], (int, float)) else out["ctr"]
    if out["ctr"] is not None and 0 < out["ctr"] < 1:
        out["ctr"] *= 100
    if out["budget"] is not None:
        out["budget"] = str(out["budget"])
    if not out["ad_id"]:
        out["ad_id"] = (out["video"] or out["title"] or "")[:200]
    out["ad_id"] = str(out["ad_id"])
    return out


def match_ad(ad, products):
    """Cari produk yang paling mungkin diiklankan. Kembalikan (product_id, alasan)."""
    text = " ".join(str(ad.get(k) or "") for k in ("title", "brand", "landing")).lower()
    ad_tokens = _tokens(text)
    best, best_score, reason = None, 0, None
    for p in products:
        score, why = 0, None
        if p["product_id"] and len(p["product_id"]) >= 10 and p["product_id"] in (ad.get("landing") or ""):
            score, why = 100, "link iklan langsung ke produk ini"
        else:
            shop = re.sub(r"[^a-z0-9 ]", "", (p["shop_name"] or "").lower())
            shop = " ".join(w for w in shop.split() if w not in STOP)
            if len(shop) >= 4 and shop in text:
                score, why = 60, f"pengiklan = toko '{p['shop_name']}'"
            common = _tokens(p["name"]) & ad_tokens
            if len(common) >= 2 and 20 + len(common) * 8 > score:
                score, why = 20 + len(common) * 8, "kata produk cocok: " + ", ".join(sorted(common)[:4])
        if score > best_score:
            best, best_score, reason = p, score, why
    if best and best_score >= 36:
        return best["id"], reason
    return None, None


def save_ads(items, keyword):
    with db.db() as c:
        products = [dict(r) for r in c.execute("SELECT id, product_id, name, shop_name FROM products")]
    saved = 0
    for raw in items:
        if not isinstance(raw, dict):
            continue
        ad = normalize_ad(raw)
        if not (ad["title"] or ad["brand"]):
            continue
        ref, why = match_ad(ad, products)
        with db.db() as c:
            c.execute(
                """INSERT INTO ads(ad_id, title, brand, landing, video, cover, likes, ctr, budget, industry,
                       objective, keyword, product_ref, match_reason, raw)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(ad_id) DO UPDATE SET title=excluded.title, brand=excluded.brand,
                       likes=COALESCE(excluded.likes, ads.likes), ctr=COALESCE(excluded.ctr, ads.ctr),
                       budget=COALESCE(excluded.budget, ads.budget),
                       product_ref=COALESCE(excluded.product_ref, ads.product_ref),
                       match_reason=COALESCE(excluded.match_reason, ads.match_reason),
                       last_seen=CURRENT_TIMESTAMP""",
                (ad["ad_id"], ad["title"], ad["brand"], ad["landing"], ad["video"], ad["cover"], ad["likes"],
                 ad["ctr"], ad["budget"], ad["industry"], ad["objective"], keyword or "semua", ref, why,
                 json.dumps(raw)[:20000]))
        saved += 1
    relink_ads()
    return saved


def relink_ads():
    """Cocokkan ulang iklan yang belum punya produk, lalu tandai produk yang sedang diiklankan."""
    with db.db() as c:
        products = [dict(r) for r in c.execute("SELECT id, product_id, name, shop_name FROM products")]
        for ad in [dict(r) for r in c.execute("SELECT * FROM ads WHERE product_ref IS NULL")]:
            ref, why = match_ad(ad, products)
            if ref:
                c.execute("UPDATE ads SET product_ref=?, match_reason=? WHERE id=?", (ref, why, ad["id"]))
        c.execute("""UPDATE products SET
                ad_count=(SELECT COUNT(*) FROM ads WHERE ads.product_ref=products.id),
                ad_last_seen=(SELECT MAX(last_seen) FROM ads WHERE ads.product_ref=products.id)""")
        c.execute("""UPDATE products SET ad_status='ya', ad_source='otomatis'
                     WHERE ad_count>0 AND COALESCE(ad_source,'')<>'manual'""")


def search_ads(keyword=""):
    items = _apify("apify_ads_actor", "apify_ads_input", keyword)
    n = save_ads(items, keyword)
    db.log("info", f"Radar iklan '{keyword or 'semua'}': {n} iklan dari {len(items)} hasil")
    return n


# ---------- Deteksi GMV Max ----------

SHOP_OBJ = ("sales", "shop", "product", "conversion", "penjualan", "gmv", "purchase", "catalog")


def is_shop_ad(ad):
    obj = (ad.get("objective") or "").lower()
    land = (ad.get("landing") or "").lower()
    return any(k in obj for k in SHOP_OBJ) or "shop" in land or "/product/" in land


def gmv_signal(product, ads, ad_videos, total_videos, growth):
    """Perkirakan apakah produk sedang didorong iklan GMV Max. Skor 0-100 + alasan."""
    score, why = 0, []
    if product.get("gmv_hint"):
        score += 60
        why.append("Data toko menunjukkan penjualan dari iklan (" + product["gmv_hint"][:60] + ")")
    shop_ads = [a for a in ads if is_shop_ad(a)]
    if shop_ads:
        score += 45
        why.append(f"{len(shop_ads)} iklan TikTok Shop terdeteksi (iklan Shop sekarang berjalan lewat GMV Max)")
    elif ads:
        score += 25
        why.append(f"{len(ads)} iklan penjual terdeteksi di Creative Center")
    if ad_videos:
        score += 35 + min(20, ad_videos * 5)
        why.append(f"{ad_videos} video affiliate berlabel iklan/konten komersial (ciri produk GMV Max)")
    if growth is not None and growth >= 50 and (ads or ad_videos or product.get("gmv_hint")):
        score += 10
        why.append(f"Penjualan melonjak {growth:.0f}% bersamaan dengan iklan")
    score = min(100, score)
    level = "GMV Max (kuat)" if score >= 60 else "Kemungkinan GMV Max" if score >= 35 else None
    return {"score": score, "level": level, "why": why}


# ---------- Analisis ----------

def _parse(ts):
    dt = datetime.fromisoformat(str(ts).replace(" ", "T"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _rate(a, b):
    d = (_parse(b["taken_at"]) - _parse(a["taken_at"])).total_seconds() / 86400
    return (b["sold"] - a["sold"]) / d if d >= 0.2 else None


def analyze(product, snapshots, ads=None, ad_videos=0, total_videos=0):
    """Nilai produk: penjualan/hari, pertumbuhan, iklan, komisi, persaingan -> skor & keputusan."""
    import math
    hot = float(db.get_setting("hot_threshold") or 100)
    good = float(db.get_setting("good_threshold") or 20)
    snaps = [s for s in snapshots if s["sold"] is not None]
    per_day = trend = growth = None
    if len(snaps) >= 2:
        r = _rate(snaps[0], snaps[-1])
        if r is not None and (_parse(snaps[-1]["taken_at"]) - _parse(snaps[0]["taken_at"])).days >= 0 \
                and (_parse(snaps[-1]["taken_at"]) - _parse(snaps[0]["taken_at"])).total_seconds() >= 43200:
            per_day = max(0.0, r)
    if len(snaps) >= 3:
        mid = snaps[len(snaps) // 2]
        r1, r2 = _rate(snaps[0], mid), _rate(mid, snaps[-1])
        if r1 is not None and r2 is not None:
            growth = ((r2 - r1) / r1 * 100) if r1 > 0 else (100.0 if r2 > 0 else 0.0)
            trend = "naik" if growth > 15 else "turun" if growth < -15 else "stabil"

    sold = product.get("sold") or 0
    if per_day is not None:
        label = ("Sangat laku" if per_day >= hot else "Laku" if per_day >= good
                 else "Sedang" if per_day >= 3 else "Sepi")
    else:
        label = ("Sangat laku" if sold >= 10000 else "Laku" if sold >= 1000
                 else "Sedang" if sold >= 100 else "Sepi") + "*"

    last_ad = product.get("ad_last_seen")
    ads_active = bool(last_ad) and (datetime.now(timezone.utc) - _parse(last_ad)).days <= 14
    if product.get("ad_status") == "ya" and product.get("ad_source") == "manual":
        ads_active = True
    price = product.get("price") or 0
    comm = product.get("commission")
    rating = product.get("rating")
    reviews = product.get("reviews") or 0
    creators = product.get("creators")

    gmv = gmv_signal(product, ads or [], ad_videos, total_videos, growth)

    # --- skor 0-100 ---
    score = 0.0
    if per_day is not None:
        score += min(35, math.log10(per_day + 1) / math.log10(hot + 1) * 35)
    else:
        score += min(25, math.log10(sold + 1) / 5 * 25)
    if growth is not None:
        score += max(-8, min(12, growth / 10))
    score += min(15, (comm or 0) * 1.0)
    score += ((rating or 0) / 5) * 12 if rating else 4
    score += min(6, math.log10(reviews + 1) * 2)
    score += (8 if creators < 50 else 5 if creators < 300 else 1) if creators is not None else 3
    score += 10 if (ads_active or gmv["level"]) else 0
    score += 5 if gmv["level"] == "GMV Max (kuat)" else 0
    score += 4 if 25000 <= price <= 250000 else 0
    score = max(0, min(100, round(score)))

    # --- alasan & risiko ---
    plus, minus = [], []
    if per_day is not None and per_day >= good:
        plus.append(f"Terjual sekitar {per_day:,.0f} per hari".replace(",", "."))
    elif per_day is None and sold >= 1000:
        plus.append(f"Sudah terjual {sold:,} (permintaan terbukti)".replace(",", "."))
    if growth is not None and growth > 15:
        plus.append(f"Penjualan sedang naik {growth:.0f}% dibanding periode sebelumnya")
    if gmv["level"]:
        plus.append(f"{gmv['level']}: penjual membayar iklan untuk produk ini, dan GMV Max ikut "
                    "mendorong traffic ke video affiliate yang menampilkan produknya")
    elif ads_active:
        plus.append("Penjual sedang memasang iklan: traffic ke produk ikut terdorong, video affiliate lebih mudah konversi")
    if comm and comm >= 10:
        plus.append(f"Komisi tinggi {comm:.0f}%")
    if rating and rating >= 4.7 and reviews >= 50:
        plus.append(f"Rating {rating:.1f} dari {reviews:,} ulasan: risiko komplain rendah".replace(",", "."))
    if creators is not None and creators < 50:
        plus.append(f"Baru {creators} kreator yang promosi: persaingan masih sepi")
    if 25000 <= price <= 250000:
        plus.append("Harga di rentang beli impulsif TikTok (Rp25rb–250rb)")

    if per_day is None:
        minus.append("Data penjualan harian belum ada; perbarui data minimal 2× berjarak ≥12 jam")
    elif per_day < 3:
        minus.append("Penjualan harian masih sepi")
    if growth is not None and growth < -15:
        minus.append(f"Penjualan turun {abs(growth):.0f}%: tren mungkin sudah lewat")
    if comm is not None and comm < 5:
        minus.append(f"Komisi kecil ({comm:.0f}%)")
    if comm is None:
        minus.append("Besaran komisi belum diketahui")
    if rating is not None and rating < 4.5:
        minus.append(f"Rating {rating:.1f}: risiko retur/komplain")
    if creators is not None and creators >= 500:
        minus.append(f"{creators:,} kreator sudah promosi: persaingan ketat".replace(",", "."))
    if price > 500000:
        minus.append("Harga tinggi: konversi dari video pendek biasanya lebih rendah")

    verdict = ("Layak dipromosikan" if score >= 65 else "Pertimbangkan" if score >= 45 else "Kurang layak")
    per_sale = price * (comm or 0) / 100 if price and comm else None
    return {"per_day": per_day, "trend": trend, "growth": growth, "label": label, "score": score,
            "estimated": per_day is None, "ads_active": ads_active, "verdict": verdict,
            "plus": plus, "minus": minus, "per_sale": per_sale, "gmv": gmv}


def ad_check_links(product):
    q = urllib.parse.quote(product["name"] or "")
    shop = urllib.parse.quote(product["shop_name"] or product["name"] or "")
    return {
        "Cari video bersponsor di TikTok": f"https://www.tiktok.com/search/video?q={q}",
        "Toko di TikTok": f"https://www.tiktok.com/search/user?q={shop}",
        "Creative Center (Top Ads Indonesia)":
            "https://ads.tiktok.com/business/creativecenter/inspiration/topads/pc/id?region=ID",
    }


# ---------- Temukan produk otomatis (tanpa ketik kata kunci) ----------

import threading as _threading

discover_state = {"running": False, "done": 0, "total": 0, "found": 0, "current": "", "error": ""}
_discover_lock = _threading.Lock()


def auto_keywords():
    raw = db.get_setting("auto_keywords") or ""
    return [k.strip() for k in raw.replace("\n", ",").split(",") if k.strip()]


def discover_all(notify=None):
    """Jalankan pencarian untuk semua kata kunci otomatis di latar belakang."""
    if not _discover_lock.acquire(blocking=False):
        return False
    kws = auto_keywords()
    discover_state.update(running=True, done=0, total=len(kws), found=0, current="", error="")

    def job():
        try:
            for kw in kws:
                discover_state["current"] = kw
                try:
                    discover_state["found"] += search(kw)
                except ResearchError as e:
                    discover_state["error"] = str(e)
                    if "401" in str(e) or "token" in str(e).lower():
                        break  # token salah: hentikan, jangan buang kredit
                discover_state["done"] += 1
            if notify:
                try:
                    notify()
                except Exception as e:
                    db.log("warn", f"Notifikasi penemuan gagal: {e}")
            db.log("info", f"Temukan otomatis selesai: {discover_state['found']} produk dari "
                           f"{discover_state['done']} kata kunci")
        finally:
            discover_state.update(running=False, current="")
            _discover_lock.release()

    _threading.Thread(target=job, daemon=True, name="discover").start()
    return True
