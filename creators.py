"""Pelajari afiliator lain: ambil video mereka lewat Apify dan analisis polanya."""
import json
import re
import statistics
from collections import Counter
from datetime import datetime, timezone

import db
import research
from research import ResearchError, _dig, _num, _tokens, match_ad
from scheduler import TZ

VID = {
    "video_id": ["id", "video_id", "videoId", "aweme_id", "item_id"],
    "caption": ["text", "desc", "caption", "description", "title"],
    "posted": ["createTimeISO", "create_time", "createTime", "created_at", "postedAt", "uploadedAt"],
    "views": ["playCount", "play_count", "views", "viewCount", "plays"],
    "likes": ["diggCount", "digg_count", "likes", "likeCount"],
    "comments": ["commentCount", "comment_count", "comments"],
    "shares": ["shareCount", "share_count", "shares"],
    "saves": ["collectCount", "collect_count", "saves", "favorites"],
    "url": ["webVideoUrl", "url", "video_url", "share_url", "link"],
    "hashtags": ["hashtags", "challenges", "tags"],
    "is_ad": ["isAd", "is_ad", "isSponsored", "is_sponsored", "isCommercial", "is_commercial",
              "commercialContent", "isPaidPartnership", "adLabel", "ad_label", "isBrandedContent"],
    "products": ["products", "anchors", "productLinks", "shopProducts", "product", "commerce_info",
                 "anchorInfo", "productUrl", "product_url"],
}
AUTHOR = {
    "username": ["uniqueId", "unique_id", "name", "username", "handle", "authorName", "creator_username"],
    "nickname": ["nickName", "nickname", "displayName", "display_name", "creator_name"],
    "avatar": ["avatar", "avatarThumb", "avatar_url", "originalAvatarUrl"],
    "followers": ["fans", "followerCount", "followers", "follower_count"],
    "total_likes": ["heart", "heartCount", "likes_total", "total_likes"],
    "video_count": ["video", "videoCount", "video_count"],
}


def _author(item):
    a = item.get("authorMeta") or item.get("author") or item.get("creator") or item
    if not isinstance(a, dict):
        a = {"username": a}
    out = {k: _dig(a, keys) for k, keys in AUTHOR.items()}
    for k in ("followers", "total_likes", "video_count"):
        n = _num(out[k])
        out[k] = int(n) if n is not None else None
    if out["username"]:
        out["username"] = str(out["username"]).lstrip("@").strip().lower()
    return out


def _ts(v):
    if v is None:
        return None
    if isinstance(v, (int, float)) or str(v).isdigit():
        v = float(v)
        if v > 1e12:
            v /= 1000
        return datetime.fromtimestamp(v, timezone.utc).isoformat()
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat()
    except ValueError:
        return None


def normalize_video(item):
    v = {k: _dig(item, keys) for k, keys in VID.items()}
    meta = item.get("videoMeta") or item.get("video") or {}
    v["duration"] = _num(meta.get("duration") if isinstance(meta, dict) else None) or _num(item.get("duration"))
    v["cover"] = (meta.get("coverUrl") or meta.get("cover")) if isinstance(meta, dict) else None
    v["cover"] = v["cover"] or item.get("cover") or item.get("coverUrl")
    for k in ("views", "likes", "comments", "shares", "saves"):
        n = _num(v[k])
        v[k] = int(n) if n is not None else 0
    tags = v["hashtags"] or []
    if isinstance(tags, str):
        tags = re.findall(r"#(\w+)", tags)
    tags = [t.get("name") if isinstance(t, dict) else str(t) for t in tags]
    tags += re.findall(r"#(\w+)", v["caption"] or "")
    v["hashtags"] = ",".join(sorted({t.lower() for t in tags if t}))
    ia = v.pop("is_ad")
    v["is_ad"] = 1 if (ia is True or (isinstance(ia, (int, float)) and ia > 0)
                       or (isinstance(ia, str) and ia.lower() in ("true", "1", "yes", "ad", "iklan"))
                       or isinstance(ia, dict) and ia) else 0
    prods = v.pop("products")
    hint = None
    if prods:
        if isinstance(prods, list) and prods:
            p0 = prods[0]
            hint = (p0.get("title") or p0.get("name") or p0.get("url") or json.dumps(p0)[:200]) \
                if isinstance(p0, dict) else str(p0)
        elif isinstance(prods, dict):
            hint = prods.get("title") or prods.get("name") or json.dumps(prods)[:200]
        else:
            hint = str(prods)
    v["has_product"] = 1 if prods else (1 if re.search(r"keranjang|yellow ?basket|link di bio|checkout|co di",
                                                    (v["caption"] or "").lower()) else 0)
    v["product_hint"] = hint
    v["posted"] = _ts(v["posted"])
    v["video_id"] = str(v["video_id"] or v["url"] or "")
    return v


def save_videos(items, source="manual", source_product=None, only_user=None):
    with db.db() as c:
        products = [dict(r) for r in c.execute("SELECT id, product_id, name, shop_name FROM products")]
    touched = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        a = _author(item)
        if only_user and a["username"] and a["username"] != only_user:
            continue
        a["username"] = a["username"] or only_user
        if not a["username"]:
            continue
        v = normalize_video(item)
        with db.db() as c:
            row = c.execute("SELECT id FROM creators WHERE username=?", (a["username"],)).fetchone()
            if row:
                cid = row["id"]
                c.execute("""UPDATE creators SET nickname=COALESCE(?,nickname), avatar=COALESCE(?,avatar),
                             followers=COALESCE(?,followers), total_likes=COALESCE(?,total_likes),
                             video_count=COALESCE(?,video_count), last_scraped=CURRENT_TIMESTAMP WHERE id=?""",
                          (a["nickname"], a["avatar"], a["followers"], a["total_likes"], a["video_count"], cid))
            else:
                cid = c.execute("""INSERT INTO creators(username, nickname, avatar, followers, total_likes,
                                   video_count, source, source_product, last_scraped)
                                   VALUES(?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)""",
                                (a["username"], a["nickname"], a["avatar"], a["followers"], a["total_likes"],
                                 a["video_count"], source, source_product)).lastrowid
            if cid not in touched and a["followers"] is not None:
                c.execute("INSERT INTO creator_snaps(creator_id, followers) VALUES(?,?)", (cid, a["followers"]))
            touched[cid] = touched.get(cid, 0)
            if v["video_id"] and (v["caption"] is not None or v["views"]):
                ref, _ = match_ad({"title": f"{v['caption'] or ''} {v['product_hint'] or ''}",
                                   "brand": "", "landing": v["product_hint"] or ""}, products)
                c.execute("""INSERT INTO creator_videos(video_id, creator_id, caption, posted_at, views, likes,
                             comments, shares, saves, duration, cover, url, hashtags, has_product, product_ref,
                             product_hint, is_ad) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                             ON CONFLICT(video_id) DO UPDATE SET views=excluded.views, likes=excluded.likes,
                             comments=excluded.comments, shares=excluded.shares, saves=excluded.saves,
                             product_ref=COALESCE(excluded.product_ref, creator_videos.product_ref),
                             is_ad=MAX(excluded.is_ad, creator_videos.is_ad),
                             updated_at=CURRENT_TIMESTAMP""",
                          (v["video_id"], cid, v["caption"], v["posted"], v["views"], v["likes"], v["comments"],
                           v["shares"], v["saves"], v["duration"], v["cover"], v["url"], v["hashtags"],
                           v["has_product"], ref, v["product_hint"], v["is_ad"]))
                touched[cid] += 1
    return touched


def scrape_creator(username):
    username = username.strip().lstrip("@").lower()
    username = re.sub(r"^https?://(www\.)?tiktok\.com/@", "", username).split("/")[0].split("?")[0]
    if not username:
        raise ResearchError("Username kosong.")
    items = research._apify("apify_creator_actor", "apify_creator_input", "", extra={"username": username})
    touched = save_videos(items, "manual", only_user=username)
    if not touched:
        raise ResearchError(f"Tidak ada video ditemukan untuk @{username}. Cek username / pengaturan actor.")
    db.log("info", f"Afiliator @{username}: {sum(touched.values())} video dianalisis")
    return sum(touched.values())


def discover(product):
    """Cari kreator yang mempromosikan sebuah produk."""
    if not product["url"]:
        raise ResearchError("Produk ini belum punya link, jadi kreatornya tidak bisa dicari.")
    items = research._apify("apify_affiliate_actor", "apify_affiliate_input", "",
                            extra={"url": product["url"]})
    names = set()
    for it in items:
        if not isinstance(it, dict):
            continue
        lists = [it.get(k) for k in ("creators", "affiliates", "creatorList", "promoters", "kols")]
        found = False
        for lst in lists:
            if isinstance(lst, list):
                for c in lst:
                    u = _author(c if isinstance(c, dict) else {"username": c})["username"]
                    if u:
                        names.add(u)
                        found = True
        if not found:
            u = _author(it)["username"]
            if u and u not in ("", "none"):
                names.add(u)
    with db.db() as c:
        for u in names:
            c.execute("""INSERT INTO creators(username, source, source_product) VALUES(?, 'dari produk', ?)
                         ON CONFLICT(username) DO NOTHING""", (u, product["id"]))
    db.log("info", f"{len(names)} kreator ditemukan untuk produk #{product['id']}")
    return sorted(names)


# ---------- Analisis ----------

def _hook(caption):
    t = re.sub(r"#\w+", "", caption or "").strip()
    t = re.split(r"(?<=[.!?…])\s|\n", t)[0].strip()
    return t[:140]


def _hook_type(h):
    hl = h.lower()
    if "?" in h:
        return "Pertanyaan"
    if re.search(r"\b(jangan|stop|awas|hati-hati|nyesel|nyesal)\b", hl):
        return "Larangan/peringatan"
    if re.search(r"\b\d+\b|rb|ribu|%|murah|diskon|promo|harga", hl):
        return "Angka/harga"
    if re.search(r"\b(pov|aku|gue|gw|saya)\b", hl):
        return "Cerita pribadi/POV"
    if re.search(r"\b(rahasia|ternyata|baru tahu|gak nyangka|ga nyangka|viral)\b", hl):
        return "Rasa penasaran"
    return "Langsung ke produk"


def analyze(creator, videos):
    vids = [dict(v) for v in videos]
    if not vids:
        return None
    views = [v["views"] or 0 for v in vids]
    med = statistics.median(views)
    avg = sum(views) / len(views)
    eng = [((v["likes"] or 0) + (v["comments"] or 0) + (v["shares"] or 0) + (v["saves"] or 0)) / v["views"]
           for v in vids if v["views"]]
    er = (sum(eng) / len(eng) * 100) if eng else None

    dated = sorted([v for v in vids if v["posted_at"]], key=lambda v: v["posted_at"])
    per_day = None
    hours = [0] * 24
    hour_views = [[] for _ in range(24)]
    days = Counter()
    for v in dated:
        t = datetime.fromisoformat(v["posted_at"]).astimezone(TZ)
        hours[t.hour] += 1
        hour_views[t.hour].append(v["views"] or 0)
        days[t.strftime("%A")] += 1
    if len(dated) >= 2:
        span = (datetime.fromisoformat(dated[-1]["posted_at"]) - datetime.fromisoformat(dated[0]["posted_at"]))
        d = max(span.total_seconds() / 86400, 1)
        per_day = len(dated) / d
    best_hours = sorted(range(24), key=lambda h: -(statistics.median(hour_views[h]) if hour_views[h] else -1))
    min_n = 2 if sum(1 for h in range(24) if len(hour_views[h]) >= 2) >= 3 else 1
    best_hours = [h for h in best_hours if len(hour_views[h]) >= min_n][:3]
    busy_hours = [h for h in sorted(range(24), key=lambda h: -hours[h]) if hours[h]][:3]

    durs = [v["duration"] for v in vids if v["duration"]]
    dur_med = statistics.median(durs) if durs else None
    viral = sorted([v for v in vids if med and (v["views"] or 0) >= 3 * med], key=lambda v: -(v["views"] or 0))
    tags = Counter(t for v in vids for t in (v["hashtags"] or "").split(",") if t
                   and t not in ("fyp", "fypシ", "foryou", "foryoupage", "xyzbca", "fypviral"))
    with_prod = sum(1 for v in vids if v["has_product"] or v.get("product_ref"))
    hooks = []
    for v in sorted(vids, key=lambda v: -(v["views"] or 0)):
        h = _hook(v["caption"])
        if h:
            hooks.append({"text": h, "type": _hook_type(h), "views": v["views"], "url": v["url"]})
    types = Counter()
    type_views = {}
    for h in hooks:
        types[h["type"]] += 1
        type_views.setdefault(h["type"], []).append(h["views"] or 0)
    best_type = max(type_views, key=lambda k: statistics.median(type_views[k])) if type_views else None
    products = Counter((v["product_ref"], v["pname"]) for v in vids if v.get("product_ref"))

    # --- insight dalam kalimat ---
    tips = []
    if per_day:
        tips.append(f"Posting rata-rata {per_day:.1f} video/hari" + (
            " — volume tinggi, kemungkinan pakai banyak materi penjual" if per_day >= 5 else ""))
    if busy_hours:
        tips.append("Paling sering posting jam " + ", ".join(f"{h:02d}.00" for h in busy_hours) + " WIB")
    if best_hours:
        tips.append("Views terbaik saat posting jam " + ", ".join(f"{h:02d}.00" for h in best_hours) + " WIB")
    if dur_med:
        tips.append(f"Durasi video umumnya {dur_med:.0f} detik")
    if best_type:
        tips.append(f"Jenis hook paling efektif: {best_type}")
    if viral:
        tips.append(f"{len(viral)} video viral (≥3× median views) — pelajari hook & produknya")
    if vids:
        tips.append(f"{with_prod * 100 // len(vids)}% video terdeteksi jualan (keranjang/produk)")
    if tags:
        tips.append("Hashtag andalan: " + " ".join("#" + t for t, _ in tags.most_common(5)))

    score = 0
    score += min(40, (med / 50000) * 40)
    score += min(25, (er or 0) * 2.5)
    score += min(20, (per_day or 0) * 4)
    score += min(15, len(viral) * 3)
    return {"n": len(vids), "median": med, "avg": avg, "er": er, "per_day": per_day, "hours": hours,
            "best_hours": best_hours, "busy_hours": busy_hours, "dur": dur_med, "viral": viral[:6],
            "tags": tags.most_common(12), "with_prod": with_prod, "hooks": hooks[:12],
            "hook_types": types.most_common(), "best_type": best_type, "tips": tips,
            "products": products.most_common(10), "score": round(min(100, score)),
            "hmax": max(hours) or 1}


def creator_rows():
    with db.db() as c:
        creators = [dict(r) for r in c.execute("SELECT * FROM creators ORDER BY id DESC")]
        vids = {}
        for r in c.execute("""SELECT v.*, p.name AS pname FROM creator_videos v
                              LEFT JOIN products p ON p.id=v.product_ref"""):
            vids.setdefault(r["creator_id"], []).append(dict(r))
    for cr in creators:
        cr["a"] = analyze(cr, vids.get(cr["id"], []))
    return creators, vids


def hook_library(limit=80):
    with db.db() as c:
        rows = [dict(r) for r in c.execute(
            """SELECT v.caption, v.views, v.likes, v.url, v.has_product, c.username, p.name AS pname
               FROM creator_videos v JOIN creators c ON c.id=v.creator_id
               LEFT JOIN products p ON p.id=v.product_ref
               WHERE v.caption IS NOT NULL AND v.caption<>'' ORDER BY v.views DESC LIMIT ?""", (limit * 2,))]
    seen, out = set(), []
    for r in rows:
        h = _hook(r["caption"])
        key = h.lower()[:60]
        if not h or key in seen:
            continue
        seen.add(key)
        r["hook"], r["type"] = h, _hook_type(h)
        out.append(r)
        if len(out) >= limit:
            break
    return out
