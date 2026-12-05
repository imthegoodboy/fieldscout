"""OpenStreetMap discovery (free, no key): Nominatim geocoding + Overpass tag queries."""
from __future__ import annotations

import hashlib
import time

import httpx

from . import db

NOMINATIM = "https://nominatim.openstreetmap.org/search"
OVERPASS_MIRRORS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter"]
HEADERS = {"User-Agent": "FieldScout/0.1 (open-source BD research agent; https://github.com/imthegoodboy/fieldscout)"}


def geocode(area: str, country: str = "") -> dict | None:
    """Return {'name','bbox':(south,west,north,east),'lat','lon'} for a place."""
    q = f"{area}, {country}" if country else area
    key = "geo:" + q.lower()
    cached = db.cache_get(key)
    if cached is not None:
        return cached or None
    time.sleep(1.1)  # Nominatim usage policy: max 1 request / second
    try:
        r = httpx.get(NOMINATIM, params={"q": q, "format": "json", "limit": 1}, headers=HEADERS, timeout=30)
        r.raise_for_status()
        data = r.json()
    except Exception:
        return None
    if not data:
        db.cache_set(key, {})
        return None
    d = data[0]
    s, n, w, e = (float(x) for x in d["boundingbox"])
    out = {"name": d.get("display_name", area), "bbox": [s, w, n, e], "lat": float(d["lat"]), "lon": float(d["lon"])}
    db.cache_set(key, out)
    return out


def _tag_filter(tag: str) -> str:
    if "=" in tag:
        k, v = tag.split("=", 1)
        return f'["{k.strip()}"="{v.strip()}"]'
    return f'["{tag.strip()}"]'


def query_tags(tags: list[str], bbox: list[float], limit: int = 200) -> list[dict]:
    """Named OSM features matching any tag inside bbox."""
    if not tags:
        return []
    s, w, n, e = bbox
    parts = "".join(f'nwr{_tag_filter(t)}["name"]({s},{w},{n},{e});' for t in tags)
    q = f"[out:json][timeout:60];({parts});out center tags {limit};"
    key = "osm:" + hashlib.sha1(q.encode()).hexdigest()
    cached = db.cache_get(key, max_age_days=30)
    if cached is not None:
        return cached
    data = None
    for url in OVERPASS_MIRRORS:
        try:
            r = httpx.post(url, data={"data": q}, headers=HEADERS, timeout=90)
            if r.status_code == 200:
                data = r.json()
                break
        except Exception:
            continue
        time.sleep(2)
    if data is None:
        return []
    out = []
    for el in data.get("elements", []):
        t = el.get("tags", {})
        lat = el.get("lat") or (el.get("center") or {}).get("lat")
        lon = el.get("lon") or (el.get("center") or {}).get("lon")
        addr = ", ".join(x for x in [t.get("addr:housenumber"), t.get("addr:street"), t.get("addr:suburb"), t.get("addr:city")] if x)
        out.append({
            "name": t.get("name", "").strip(),
            "brand": t.get("brand", "") or t.get("operator", ""),
            "website": t.get("website") or t.get("contact:website") or "",
            "phone": t.get("phone") or t.get("contact:phone") or "",
            "email": t.get("email") or t.get("contact:email") or "",
            "address": addr,
            "lat": lat, "lon": lon,
            "osm_url": f"https://www.openstreetmap.org/{el['type']}/{el['id']}",
            "maps_url": f"https://www.google.com/maps/search/?api=1&query={lat},{lon}" if lat and lon else "",
            "tags": {k: v for k, v in t.items() if k in ("shop", "craft", "amenity", "healthcare", "industrial", "office", "brand", "operator", "opening_hours")},
        })
    db.cache_set(key, out)
    return out
