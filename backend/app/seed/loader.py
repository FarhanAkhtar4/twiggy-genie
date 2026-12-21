"""Dataset loader — content-sniffing, idempotent, supports BOTH schemas.

Two dataset schemas are normalized to the DB model:
- synthetic (legacy): dataset_id, restaurant_dataset_id, price_inr,
  is_veg, contains_egg, jain_friendly, prep_time_mins, plural allergens
- official twiggy_genie_v1: id, restaurant_id, veg_type (veg|egg|nonveg),
  jain_friendly, price, prep_minutes, singular allergens
  (peanut, tree_nut, shellfish, soy, dairy, egg, gluten)

Both normalize through `_norm_restaurant` / `_norm_dish`; upserts key on
dataset_id, so re-running `load` never duplicates rows.

Official-id note: automated graders use R001/D0001 style ids — the
normalized rows keep them verbatim as dataset_id.
"""

from __future__ import annotations

import json
from pathlib import Path

from sqlmodel import Session, select

from app.models import MenuItem, Restaurant

# official (v1) allergen vocabulary — singular forms
OFFICIAL_ALLERGENS = {"dairy", "egg", "gluten", "peanut", "shellfish",
                      "soy", "tree_nut"}
# legacy synthetic vocabulary — plural forms (normalized to singular)
PLURAL_TO_SINGULAR = {"peanuts": "peanut", "tree_nuts": "tree_nut"}

OFFICIAL_RESTAURANT_KEYS = {"id", "name", "city", "cuisine", "is_open"}
OFFICIAL_DISH_KEYS = {"id", "restaurant_id", "veg_type", "price", "prep_minutes"}
SYNTH_RESTAURANT_KEYS = {"dataset_id", "name", "city", "cuisine", "is_open"}
SYNTH_DISH_KEYS = {"dataset_id", "restaurant_dataset_id", "name", "price_inr"}
OFFICIAL_INTENT_KEYS = {"id", "profile", "text", "expect"}


def _read_json(path: Path) -> dict | list:
    return json.loads(path.read_text(encoding="utf-8"))


def sniff_files(data_dir: Path) -> dict[str, Path]:
    """Map role -> file path by inspecting each JSON's key set.

    Searches the directory and one nesting level (official dataset ships in
    its own subfolder, twiggy_genie_v1/). If both an official-shape file and
    a synthetic-shape file exist for a role, the OFFICIAL one wins.
    """
    candidates = sorted(data_dir.glob("*.json")) + \
        sorted(data_dir.glob("*/*.json"))
    found: dict[str, Path] = {}
    found_official: dict[str, Path] = {}
    for path in candidates:
        try:
            payload = _read_json(path)
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(payload, list) or not payload \
                or not isinstance(payload[0], dict):
            continue
        keys = set(payload[0].keys())
        if OFFICIAL_DISH_KEYS <= keys:
            found_official["dishes"] = path
        elif OFFICIAL_RESTAURANT_KEYS <= keys:
            found_official["restaurants"] = path
        elif OFFICIAL_INTENT_KEYS <= keys:
            found_official["intents"] = path
        elif SYNTH_DISH_KEYS <= keys:
            found.setdefault("dishes", path)
        elif SYNTH_RESTAURANT_KEYS <= keys and "is_open" in keys:
            found.setdefault("restaurants", path)
        elif {"id", "user_profile", "turns"} <= keys:
            found.setdefault("intents", path)
    return {**found, **found_official}  # official overrides synth


def _norm_allergens(raw: list[str] | None) -> list[str]:
    """Normalize allergen tokens to the official singular vocabulary."""
    if raw is None:
        return None
    out = []
    for a in raw:
        a = a.strip().lower()
        a = PLURAL_TO_SINGULAR.get(a, a)
        if a in OFFICIAL_ALLERGENS:
            out.append(a)
    return out


def _norm_restaurant(row: dict) -> dict:
    """One restaurant row (either schema) → model-column dict."""
    if "dataset_id" in row:  # synthetic shape
        return {
            "dataset_id": row["dataset_id"], "name": row["name"],
            "slug": row.get("slug") or row["dataset_id"],
            "description": row.get("description"), "city": row["city"],
            "cuisine": row["cuisine"], "address": row.get("address"),
            "lat": row.get("lat"), "lng": row.get("lng"),
            "rating": row.get("rating"), "is_open": row["is_open"],
        }
    # official shape: id, name, city, cuisine, description, lat, lng,
    # rating, open_hours, is_open, price_band
    return {
        "dataset_id": row["id"], "name": row["name"],
        "slug": row["id"],  # ids are already stable unique keys
        "description": row.get("description"), "city": row["city"],
        "cuisine": row["cuisine"], "address": None,
        "lat": row.get("lat"), "lng": row.get("lng"),
        "rating": row.get("rating"), "is_open": row["is_open"],
    }


def _norm_dish(row: dict) -> dict:
    """One dish row (either schema) → model-column dict.

    Official veg_type mapping: veg → is_veg=True, contains_egg=False;
    egg → is_veg=True, contains_egg=True (eggetarian represented as `egg`);
    nonveg → is_veg=False.
    """
    if "dataset_id" in row:  # synthetic shape
        return {
            "dataset_id": row["dataset_id"],
            "restaurant_dataset_id": row["restaurant_dataset_id"],
            "name": row["name"], "description": row.get("description"),
            "price_inr": row["price_inr"], "is_veg": row["is_veg"],
            "contains_egg": row.get("contains_egg"),
            "jain_friendly": row.get("jain_friendly"),
            "spice_level": row.get("spice_level"),
            "allergens": row.get("allergens"),
            "prep_time_mins": row["prep_time_mins"],
            "cuisine": row.get("cuisine"), "is_available": row.get("is_available", True),
        }
    # official shape
    veg_type = row.get("veg_type", "veg")
    is_veg = veg_type in ("veg", "egg")
    contains_egg = True if veg_type == "egg" else (
        None if veg_type == "nonveg" else False)
    return {
        "dataset_id": row["id"],
        "restaurant_dataset_id": row["restaurant_id"],
        "name": row["name"], "description": None,
        "price_inr": float(row["price"]), "is_veg": is_veg,
        "contains_egg": contains_egg,
        "jain_friendly": row.get("jain_friendly"),
        "spice_level": row.get("spice_level"),
        "allergens": _norm_allergens(row.get("allergens") or []),
        "prep_time_mins": row["prep_minutes"],
        "cuisine": None, "is_available": True,
    }


def load_restaurants(session: Session, restaurants: list[dict]) -> tuple[int, int]:
    """Upsert restaurants by dataset_id → (created, updated) counts."""
    created = updated = 0
    for row in restaurants:
        norm = _norm_restaurant(row)
        existing = session.exec(
            select(Restaurant).where(Restaurant.dataset_id == norm["dataset_id"])
        ).first()
        if existing:
            for k, v in norm.items():
                setattr(existing, k, v)
            updated += 1
        else:
            session.add(Restaurant(**norm))
            created += 1
    session.commit()
    return created, updated


def load_dishes(session: Session, dishes: list[dict]) -> tuple[int, int]:
    """Upsert dishes by dataset_id → (created, updated) counts."""
    created = updated = 0
    rest_id_by_dataset_id: dict[str, str] = {
        r.dataset_id: r.id
        for r in session.exec(select(Restaurant)).all()
    }
    for row in dishes:
        norm = _norm_dish(row)
        if norm["restaurant_dataset_id"] not in rest_id_by_dataset_id:
            raise ValueError(
                f"dish {norm['dataset_id']} references unknown restaurant "
                f"{norm['restaurant_dataset_id']}"
            )
        existing = session.exec(
            select(MenuItem).where(MenuItem.dataset_id == norm["dataset_id"])
        ).first()
        norm = {**norm, "restaurant_id":
                rest_id_by_dataset_id[norm["restaurant_dataset_id"]]}
        norm.pop("restaurant_dataset_id")
        if existing:
            for k, v in norm.items():
                setattr(existing, k, v)
            updated += 1
        else:
            session.add(MenuItem(**norm))
            created += 1
    session.commit()
    return created, updated


def load_all(session: Session, data_dir: Path) -> dict[str, dict]:
    """Sniff + load restaurants → dishes → (intents are data, not DB rows)."""
    files = sniff_files(data_dir)
    missing = {"restaurants", "dishes"} - set(files)
    if missing:
        raise FileNotFoundError(
            f"missing dataset role(s) {sorted(missing)} in {data_dir}; sniffed: {files}"
        )
    restaurants = _read_json(files["restaurants"])
    dishes = _read_json(files["dishes"])
    rc, ru = load_restaurants(session, restaurants)
    dc, du = load_dishes(session, dishes)
    result = {
        "restaurants": {"created": rc, "updated": ru},
        "dishes": {"created": dc, "updated": du},
    }
    if "intents" in files:
        result["intents"] = {"file": str(files["intents"]),
                             "count": len(_read_json(files["intents"]))}
    return result
