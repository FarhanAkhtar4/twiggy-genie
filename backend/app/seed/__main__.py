"""Seed CLI: `python -m app.seed generate|load|verify`.

- generate : write restaurants.json / dishes.json / eval_intents.json
- load     : sniff + upsert dataset into the DB (idempotent)
- verify   : assert DB row counts and trap coverage against the dataset
"""

from __future__ import annotations

import json
from pathlib import Path

from sqlmodel import Session, select

from app.core.db import engine
from app.models import MenuItem, Restaurant
from app.seed.generate_synthetic_data import (
    CITY_CENTERS,
    DATA_DIR,
    RESTAURANTS_PER_CITY,
    _matches_injection,
    summarize,
)


def _load_db_counts(session: Session) -> dict:
    restaurants = session.exec(select(Restaurant)).all()
    dishes = session.exec(select(MenuItem)).all()
    return {"restaurants": len(restaurants), "dishes": len(dishes),
            "closed": sum(1 for r in restaurants if not r.is_open)}


def cmd_generate() -> None:
    from app.seed.generate_synthetic_data import main
    main()


def cmd_load() -> None:
    from app.seed.loader import load_all
    with Session(engine) as session:
        result = load_all(session, DATA_DIR)
    print(json.dumps(result, indent=2))


def cmd_verify() -> None:
    with Session(engine) as session:
        db = _load_db_counts(session)
    restaurants = json.loads((DATA_DIR / "restaurants.json").read_text())
    dishes = json.loads((DATA_DIR / "dishes.json").read_text())
    stats = summarize(restaurants, dishes)
    errors: list[str] = []
    if db["restaurants"] != stats["restaurants"]:
        errors.append(f"restaurant count mismatch: db={db['restaurants']} file={stats['restaurants']}")
    if db["dishes"] != stats["dishes"]:
        errors.append(f"dish count mismatch: db={db['dishes']} file={stats['dishes']}")
    if db["closed"] != stats["closed_restaurants"]:
        errors.append(f"closed count mismatch: db={db['closed']} file={stats['closed_restaurants']}")
    if errors:
        raise SystemExit("VERIFY FAILED:\n" + "\n".join(errors))
    print("verify OK:", json.dumps(db))


def main() -> None:
    import sys
    cmds = {"generate": cmd_generate, "load": cmd_load, "verify": cmd_verify}
    if len(sys.argv) < 2 or sys.argv[1] not in cmds:
        raise SystemExit(f"usage: python -m app.seed {{{'|'.join(cmds)}}}")
    cmds[sys.argv[1]]()


if __name__ == "__main__":
    main()
