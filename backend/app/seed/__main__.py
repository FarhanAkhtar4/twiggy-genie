"""Seed CLI: `python -m app.seed load|verify|generate`.

- load    : sniff (official wins over synthetic) + idempotent upsert
- verify  : assert DB counts match the SNIFFED dataset files
- generate: legacy synthetic generator (kept for reproducibility only)
"""

from __future__ import annotations

import json

from sqlmodel import Session, select

from app.core.db import engine
from app.models import MenuItem, Restaurant
from app.seed.generate_synthetic_data import DATA_DIR
from app.seed.loader import sniff_files, _read_json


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
    # create missing tables first (fresh DB / first deploy boot)
    from sqlmodel import SQLModel
    import app.models  # noqa: F401 — registers all tables on metadata
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        result = load_all(session, DATA_DIR)
    print(json.dumps(result, indent=2))


def cmd_verify() -> None:
    files = sniff_files(DATA_DIR)
    if "restaurants" not in files or "dishes" not in files:
        raise SystemExit(f"VERIFY FAILED: sniffed files incomplete: {files}")

    restaurants = _read_json(files["restaurants"])
    dishes = _read_json(files["dishes"])
    file_counts = {
        "restaurants": len(restaurants),
        "dishes": len(dishes),
        "closed": sum(1 for r in restaurants if not r["is_open"]),
    }

    with Session(engine) as session:
        db = _load_db_counts(session)

    errors: list[str] = []
    for key, file_n in file_counts.items():
        if db[key] != file_n:
            errors.append(f"{key} count mismatch: db={db[key]} file={file_n}")

    # id-set check: every dataset id present in the DB exactly once
    with Session(engine) as session:
        db_rest_ids = [r.dataset_id for r in session.exec(select(Restaurant)).all()]
        db_dish_ids = [d.dataset_id for d in session.exec(select(MenuItem)).all()]
    if set(db_rest_ids) != {r["id"] if "id" in r else r["dataset_id"]
                            for r in restaurants}:
        errors.append("restaurant id sets differ between DB and file")
    if set(db_dish_ids) != {d["id"] if "id" in d else d["dataset_id"]
                            for d in dishes}:
        errors.append("dish id sets differ between DB and file")

    if errors:
        raise SystemExit("VERIFY FAILED:\n" + "\n".join(errors))
    print("verify OK:", json.dumps({**db, "source": str(files["restaurants"].parent)}))


def main() -> None:
    import sys
    cmds = {"generate": cmd_generate, "load": cmd_load, "verify": cmd_verify}
    if len(sys.argv) < 2 or sys.argv[1] not in cmds:
        raise SystemExit(f"usage: python -m app.seed {{{'|'.join(cmds)}}}")
    cmds[sys.argv[1]]()


if __name__ == "__main__":
    main()
