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


def normalize(item):
    out = {k: _dig(item, keys) for k, keys in FIELDS.items()}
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


def run_apify(keyword):
    token = db.get_setting("apify_token")
    actor = db.get_setting("apify_actor").replace("/", "~")
    if not token:
        raise ResearchError("Token Apify belum diisi di Pengaturan.")
    template = db.get_setting("apify_input")
    try:
        body = json.loads(template.replace("{keyword}", keyword.replace('"', "'")))
    except ValueError:
        raise ResearchError("Format 'Input Apify' di Pengaturan bukan JSON yang valid.")
    url = (f"https://api.apify.com/v2/acts/{urllib.parse.quote(actor)}/run-sync-get-dataset-items"
           f"?token={urllib.parse.quote(token)}&timeout=240")
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            items = json.loads(r.read().decode() or "[]")
    except urllib.error.HTTPError as e:
        raise ResearchError(f"Apify error {e.code}: {e.read().decode(errors='ignore')[:300]}")
    except urllib.error.URLError as e:
        raise ResearchError(f"Tidak bisa menghubungi Apify: {e.reason}")
    if isinstance(items, dict):
        items = items.get("items") or items.get("data") or []
    return items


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
                       creators=COALESCE(?,creators), ad_status=?, ad_source=?, raw=?,
                       updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                    (p["name"], p["url"], p["image"], p["price"], p["sold"], p["rating"],
                     p["reviews"], p["commission"], p["shop_name"], p["shop_url"], p["creators"],
                     ad_status, ad_source, json.dumps(raw)[:20000], row["id"]))
                ref = row["id"]
            else:
                cur = c.execute(
                    """INSERT INTO products(product_id, name, url, image, price, sold, rating, reviews,
                       commission, shop_name, shop_url, creators, ad_status, ad_source, keyword, raw)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (p["product_id"], p["name"], p["url"], p["image"], p["price"], p["sold"],
                     p["rating"], p["reviews"], p["commission"], p["shop_name"], p["shop_url"],
                     p["creators"], ad_status or "belum", "otomatis" if ad_status else None,
                     keyword, json.dumps(raw)[:20000]))
                ref = cur.lastrowid
            if p["sold"] is not None:
                c.execute("INSERT INTO snapshots(product_ref, sold, price) VALUES(?,?,?)",
                          (ref, p["sold"], p["price"]))
        saved += 1
    return saved


def search(keyword):
    items = run_apify(keyword)
    n = save_items(items, keyword)
    db.log("info", f"Riset '{keyword}': {n} produk disimpan dari {len(items)} hasil Apify")
    return n


# ---------- Analisis ----------

def _parse(ts):
    dt = datetime.fromisoformat(ts.replace(" ", "T"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def analyze(product, snapshots):
    """Hitung penjualan per hari dari selisih snapshot, lalu beri label."""
    hot = float(db.get_setting("hot_threshold") or 100)
    good = float(db.get_setting("good_threshold") or 20)
    per_day, trend = None, None
    snaps = [s for s in snapshots if s["sold"] is not None]
    if len(snaps) >= 2:
        first, last = snaps[0], snaps[-1]
        days = (_parse(last["taken_at"]) - _parse(first["taken_at"])).total_seconds() / 86400
        if days >= 0.5:
            per_day = max(0, (last["sold"] - first["sold"]) / days)
        if len(snaps) >= 3:
            mid = snaps[len(snaps) // 2]
            d1 = (_parse(mid["taken_at"]) - _parse(first["taken_at"])).total_seconds() / 86400
            d2 = (_parse(last["taken_at"]) - _parse(mid["taken_at"])).total_seconds() / 86400
            if d1 > 0.2 and d2 > 0.2:
                r1 = (mid["sold"] - first["sold"]) / d1
                r2 = (last["sold"] - mid["sold"]) / d2
                trend = "naik" if r2 > r1 * 1.15 else "turun" if r2 < r1 * 0.85 else "stabil"

    sold = product["sold"] or 0
    if per_day is not None:
        basis = per_day
        if basis >= hot:
            label = "Sangat laku"
        elif basis >= good:
            label = "Laku"
        elif basis >= 3:
            label = "Sedang"
        else:
            label = "Sepi"
    else:
        # belum ada riwayat: pakai total terjual sebagai perkiraan kasar
        label = ("Sangat laku" if sold >= 10000 else "Laku" if sold >= 1000
                 else "Sedang" if sold >= 100 else "Sepi")
        label += "*"

    # skor 0-100 untuk mengurutkan rekomendasi
    import math
    score = 0.0
    score += min(40, (math.log10(per_day + 1) / math.log10(hot + 1)) * 40) if per_day is not None \
        else min(30, math.log10(sold + 1) / 5 * 30)
    score += min(20, (product["commission"] or 0) * 1.3)
    score += ((product["rating"] or 0) / 5) * 15
    score += min(10, math.log10((product["reviews"] or 0) + 1) * 3)
    creators = product["creators"]
    if creators is not None:  # sedikit pesaing = peluang lebih besar
        score += 10 if creators < 50 else 6 if creators < 300 else 2
    else:
        score += 5
    if trend == "naik":
        score += 5
    return {"per_day": per_day, "trend": trend, "label": label,
            "score": round(min(100, score)), "estimated": per_day is None}


def ad_check_links(product):
    q = urllib.parse.quote(product["name"] or "")
    shop = urllib.parse.quote(product["shop_name"] or product["name"] or "")
    return {
        "Cari video bersponsor di TikTok": f"https://www.tiktok.com/search/video?q={q}",
        "Toko di TikTok": f"https://www.tiktok.com/search/user?q={shop}",
        "Creative Center (Top Ads)":
            "https://ads.tiktok.com/business/creativecenter/inspiration/topads/pc/id",
    }
