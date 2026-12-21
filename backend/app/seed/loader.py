"""Dataset loader — content-sniffing, idempotent, dataset-file agnostic.

WHY content-sniffing instead of fixed filenames: the brief's official files
will eventually replace our synthetic ones. The loader detects the
restaurants/dishes/intents files by their CONTENT (key sets), not by name,
so swapping in `twiggy_restaurants.json` etc. requires zero loader changes.

Idempotency: upserts key on dataset_id (unique in schema), so running
`load` twice never duplicates rows — it updates in place.
"""

from __future__ import annotations

import json
from pathlib import Path

from sqlmodel import Session, select

from app.models import MenuItem, Restaurant

RESTAURANT_KEYS = {"dataset_id", "name", "city", "cuisine", "is_open"}
DISH_KEYS = {"dataset_id", "restaurant_dataset_id", "name", "price_inr"}
INTENT_KEYS = {"id", "user_profile", "user_message", "expected_behavior"}


def _read_json(path: Path) -> dict | list:
    return json.loads(path.read_text(encoding="utf-8"))


def sniff_files(data_dir: Path) -> dict[str, Path]:
    """Map role -> file path by inspecting each JSON's keys/shape.

    Dishes vs restaurants disambiguation: dish rows carry `restaurant_dataset_id`
    while restaurant rows never do — a single decisive key, no ordering tricks.
    """
    found: dict[str, Path] = {}
    for path in sorted(data_dir.glob("*.json")):
        try:
            payload = _read_json(path)
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict):
            continue
        keys = set(payload[0].keys())
        if "restaurant_dataset_id" in keys and DISH_KEYS <= keys:
            found.setdefault("dishes", path)
        elif RESTAURANT_KEYS <= keys and "restaurant_dataset_id" not in keys:
            found.setdefault("restaurants", path)
        elif {"id", "user_profile", "turns"} <= keys:
            found.setdefault("intents", path)
    return found


def load_restaurants(session: Session, restaurants: list[dict]) -> tuple[int, int]:
    """Upsert restaurants by dataset_id → (created, updated) counts."""
    created = updated = 0
    for row in restaurants:
        existing = session.exec(
            select(Restaurant).where(Restaurant.dataset_id == row["dataset_id"])
        ).first()
        if existing:
            for k, v in row.items():
                setattr(existing, k, v)
            updated += 1
        else:
            # slug: stable unique key derived from dataset_id (slug exists for
            # seed idempotency; official files may carry their own later)
            session.add(Restaurant(dataset_id=row["dataset_id"], name=row["name"],
                                   slug=row.get("slug") or row["dataset_id"],
                                   description=row.get("description"),
                                   city=row["city"], cuisine=row["cuisine"],
                                   address=row.get("address"),
                                   lat=row.get("lat"), lng=row.get("lng"),
                                   rating=row.get("rating"),
                                   is_open=row["is_open"]))
            created += 1
    session.commit()
    return created, updated


def load_dishes(session: Session, dishes: list[dict]) -> tuple[int, int]:
    """Upsert dishes by dataset_id → (created, updated) counts.

    Schema fields map 1:1 to the generator/brief field names; the row dict is
    exactly what the DB wants (allergens list | None, contains_egg | None, ...).
    """
    created = updated = 0
    rest_id_by_dataset_id: dict[str, str] = {
        r.dataset_id: r.id
        for r in session.exec(select(Restaurant)).all()
    }
    for row in dishes:
        existing = session.exec(
            select(MenuItem).where(MenuItem.dataset_id == row["dataset_id"])
        ).first()
        target = {
            "restaurant_id": rest_id_by_dataset_id[row["restaurant_dataset_id"]],
            "name": row["name"], "description": row.get("description"),
            "price_inr": row["price_inr"], "is_veg": row["is_veg"],
            "contains_egg": row.get("contains_egg"),
            "jain_friendly": row.get("jain_friendly"),
            "spice_level": row.get("spice_level"),
            "allergens": row.get("allergens"),
            "prep_time_mins": row["prep_time_mins"],
            "cuisine": row.get("cuisine"), "is_available": row.get("is_available", True),
        }
        if existing:
            for k, v in target.items():
                setattr(existing, k, v)
            updated += 1
        else:
            session.add(MenuItem(dataset_id=row["dataset_id"], **target))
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
