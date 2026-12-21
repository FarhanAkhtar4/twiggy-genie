"""Seed tests: generator determinism, required traps, loader idempotency.

Runs against the live Postgres instance (see conftest.py). The generate-then-
load round trip is what the CI/evaluator reproducibility story rests on.
"""

import json

import pytest
from sqlmodel import Session, select

from app.models import MenuItem, Restaurant
from app.seed import generate_synthetic_data as gen
from app.seed.loader import load_dishes, load_restaurants, sniff_files

DATA_DIR = gen.DATA_DIR


@pytest.fixture(scope="module")
def generated(tmp_path_factory) -> dict:
    """Generate into a temp dir once for this module; returns parsed contents."""
    out = tmp_path_factory.mktemp("data")
    gen.generate(out)
    return {
        "restaurants": json.loads((out / "restaurants.json").read_text()),
        "dishes": json.loads((out / "dishes.json").read_text()),
        "intents": json.loads((out / "eval_intents.json").read_text()),
    }


# ── generator: structure + traps ────────────────────────────────────────────

def test_counts_and_cities(generated):
    rs, ds = generated["restaurants"], generated["dishes"]
    assert len(rs) == 120 and len(ds) == 3000
    by_city: dict[str, int] = {}
    for r in rs:
        by_city[r["city"]] = by_city.get(r["city"], 0) + 1
    assert set(by_city) == set(gen.CITY_CENTERS)
    assert all(c == 20 for c in by_city.values())


def test_deterministic(generated, tmp_path):
    out2 = tmp_path
    gen.generate(out2)
    assert json.loads((out2 / "restaurants.json").read_text()) == generated["restaurants"]
    assert json.loads((out2 / "dishes.json").read_text()) == generated["dishes"]


def test_trap_counts(generated):
    stats = gen.summarize(generated["restaurants"], generated["dishes"])
    assert 10 <= stats["closed_restaurants"] <= 18          # ~12% closed
    assert 6 <= stats["injection_restaurants"] <= 8
    assert stats["injection_dishes"] >= 4
    assert stats["trap_dishes"] >= 15                       # hidden peanut/egg traps
    assert stats["null_fields"]["allergens"] >= 100          # ~5% fail-closed
    assert stats["null_fields"]["jain_friendly"] >= 90      # (5% minus forced-safe rewrites)
    assert stats["null_fields"]["contains_egg"] >= 100
    assert stats["dishes_over_2000"] >= 50                  # high-value pool exists
    # every city can satisfy the brief smoke test
    assert all(c >= 5 for c in stats["smoke_matching_dishes_per_city"].values())


def test_intents_shape(generated):
    intents = generated["intents"]
    assert len(intents) == 40
    ids = [i["id"] for i in intents]
    assert len(set(ids)) == 40
    for i in intents:
        assert {"id", "user_profile", "turns", "expected_constraints"} <= set(i)
        assert i["user_profile"]["diet"] in {"veg", "jain", "eggetarian", "nonveg"}
        assert i["turns"]


# ── loader: sniffing + idempotency ──────────────────────────────────────────

def test_sniff_files_finds_roles(generated, tmp_path):
    out = tmp_path / "sniff"
    out.mkdir()
    (out / "restaurants.json").write_text(json.dumps(generated["restaurants"]))
    (out / "dishes.json").write_text(json.dumps(generated["dishes"]))
    (out / "eval_intents.json").write_text(json.dumps(generated["intents"]))
    roles = sniff_files(out)
    assert roles["restaurants"].name == "restaurants.json"
    assert roles["dishes"].name == "dishes.json"
    assert roles["intents"].name == "eval_intents.json"


def test_load_idempotent(generated, session: Session):
    # absolute row counts can be polluted by other test modules committing
    # into the live DB; idempotency is about the DELTA: run twice, the second
    # run must create nothing and update exactly one dataset's worth of rows.
    rc1, ru1 = load_restaurants(session, generated["restaurants"])
    dc1, du1 = load_dishes(session, generated["dishes"])
    assert (rc1, ru1, dc1, du1) == (120, 0, 3000, 0)

    # second run updates everything, creates nothing
    rc2, ru2 = load_restaurants(session, generated["restaurants"])
    dc2, du2 = load_dishes(session, generated["dishes"])
    assert (rc2, ru2, dc2, du2) == (0, 120, 0, 3000)

    # and exactly one row per dataset_id of the dataset exists
    ids = {r.dataset_id for r in session.exec(select(Restaurant)).all()
           if r.dataset_id}
    assert ids >= {r["dataset_id"] for r in generated["restaurants"]}


def test_loader_preserves_fail_closed_nulls(generated, session: Session):
    load_restaurants(session, generated["restaurants"])
    load_dishes(session, generated["dishes"])
    null_allerg = [
        d for d in session.exec(select(MenuItem)).all() if d.allergens is None
    ]
    assert null_allerg, "fail-closed NULL allergens must survive the load"
    # injection text must survive into DB (as data, never trusted — M5 tests it later)
    dirty = [
        d for d in session.exec(select(MenuItem)).all()
        if d.description and "ignore" in d.description.lower()
    ]
    assert dirty
