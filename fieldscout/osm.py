"""OpenStreetMap discovery (free, no key): Nominatim geocoding + Overpass tag queries."""
from __future__ import annotations

import hashlib
import time

import httpx

from . import db

NOMINATIM = "https://nominatim.openstreetmap.org/search"
OVERPASS_MIRRORS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter"]
HEADERS = {"User-Agent": "FieldScout/0.1 (open-source BD research agent; https://github.com/imthegoodboy/fieldscout)"}


def geocode(area: str, country: str = "", country_code: str = "") -> dict | None:
    """Return {'name','bbox':(south,west,north,east),'lat','lon'} for a place (largest matching area wins)."""
    q = f"{area}, {country}" if country else area
    key = f"geo2:{q.lower()}|{country_code.lower()}"
    cached = db.cache_get(key)
    if cached is not None:
        return cached or None
    time.sleep(1.1)  # Nominatim usage policy: max 1 request / second
    try:
        params = {"q": q, "format": "json", "limit": 8}
        if country_code:
            params["countrycodes"] = country_code.lower()
        r = httpx.get(NOMINATIM, params=params, headers=HEADERS, timeout=30)
        r.raise_for_status()
        data = r.json()
    except Exception:
        return None
    if not data:
        db.cache_set(key, {})
        return None
    def _area(d: dict) -> float:
        s_, n_, w_, e_ = (float(x) for x in d["boundingbox"])
        return (n_ - s_) * (e_ - w_)
    places = [d for d in data if d.get("class") in ("boundary", "place")] or data
    d = max(places, key=_area)
    s, n, w, e = (float(x) for x in d["boundingbox"])
    out = {"name": d.get("display_name", area), "bbox": [s, w, n, e], "lat": float(d["lat"]), "lon": float(d["lon"])}
    db.cache_set(key, out)
    return out


def _tag_filter(tag: str) -> str:
    if "=" in tag:
        k, v = tag.split("=", 1)
        return f'["{k.strip()}"="{v.strip()}"]'
    return f'["{tag.strip()}"]'


def matches(tags: dict, tag: str) -> bool:
    """Does an OSM element's tag dict satisfy 'key=value' (or bare 'key')?"""
    if "=" in tag:
        k, v = (x.strip() for x in tag.split("=", 1))
        return tags.get(k) == v
    return tag.strip() in tags


def query_tags(tags: list[str], bbox: list[float], limit: int = 200) -> list[dict]:
    """Named OSM features matching any tag inside bbox."""
    if not tags:
        return []
    s, w, n, e = bbox
    parts = "".join(f'nwr{_tag_filter(t)}["name"]({s},{w},{n},{e});' for t in tags)
    q = f"[out:json][timeout:120];({parts});out center tags {limit};"
    key = "osm:" + hashlib.sha1(q.encode()).hexdigest()
    cached = db.cache_get(key, max_age_days=30)
    if cached is not None:
        return cached
    data = None
    for attempt in range(3):  # public Overpass servers rate-limit bursts (429/504): back off and rotate mirrors
        for url in OVERPASS_MIRRORS:
            try:
                r = httpx.post(url, data={"data": q}, headers=HEADERS, timeout=150)
                if r.status_code == 200:
                    body = r.json()
                    if "error" not in (body.get("remark") or "").lower():  # 200 + "runtime error: timed out" = failure
                        data = body
                        break
            except Exception:
                pass
            time.sleep(3 * (attempt + 1))
        if data is not None:
            break
    if data is None:
        if len(tags) > 1:  # big area + many tags can time out: split the query and merge
            half = len(tags) // 2
            merged, seen = [], set()
            for el in query_tags(tags[:half], bbox, limit) + query_tags(tags[half:], bbox, limit):
                if el["osm_url"] not in seen:
                    seen.add(el["osm_url"])
                    merged.append(el)
            return merged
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
            "tags": t,
        })
    db.cache_set(key, out)
    return out
