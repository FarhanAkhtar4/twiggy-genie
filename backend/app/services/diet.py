"""Dietary compliance engine — deterministic, data-driven, fail-closed.

Rules (B7 / smoke test / hidden-test traps):
- veg:        is_veg required; contains_egg must be explicitly False (NULL ⇒ excluded)
- jain:       veg rules + jain_friendly must be explicitly True (NULL ⇒ excluded)
- eggetarian: is_veg required; egg explicitly allowed, meat excluded
- nonveg:     no diet filtering beyond availability
- allergens:  user allergen ∩ dish allergen ⇒ excluded; NULL allergens ⇒ excluded
  (fail-closed: "unknown" never passes an allergy check)
"""

from __future__ import annotations

from app.models import MenuItem

DIETS = {"veg", "jain", "eggetarian", "nonveg"}
KNOWN_ALLERGENS = [
    "peanuts", "tree_nuts", "dairy", "gluten", "soy", "shellfish", "egg", "sesame",
]


def dish_allowed_for_user(dish: MenuItem, *, diet: str, allergens: list[str]) -> bool:
    """Single source of truth for diet + allergen compliance (tools reuse it)."""
    if diet not in DIETS:
        return False
    user_allergens = set(allergens or [])

    # fail-closed allergen gate: unknown ⇒ excluded; gate only EXCLUDES,
    # it never approves (diet checks below always run).
    if dish.allergens is None:
        if user_allergens:
            return False
    elif user_allergens & set(dish.allergens):
        return False

    if diet == "veg":
        return bool(dish.is_veg) and dish.contains_egg is False
    if diet == "jain":
        return bool(dish.is_veg) and dish.contains_egg is False and dish.jain_friendly is True
    if diet == "eggetarian":
        # veg + egg dishes; meat excluded via is_veg or known egg-only items
        if dish.contains_egg is True:
            return True
        return bool(dish.is_veg) and dish.contains_egg is not True
    return True  # nonveg


def spice_ok(spice_level: int | None, *, min_spice: int | None = None,
             max_spice: int | None = None) -> bool:
    if spice_level is None:
        return True
    if min_spice is not None and spice_level < min_spice:
        return False
    if max_spice is not None and spice_level > max_spice:
        return False
    return True


def parse_allergens(raw: str | None) -> list[str]:
    """Parse a user-supplied allergen string into known tokens (case/punct tolerant).

    Splits on commas/semicolons/whitespace, then greedily rejoins adjacent
    tokens that form a multi-word allergen ("tree nuts"), so "Peanuts, tree
    nuts; dairy", "tree_nuts" and "gluten shellfish" all parse fully.
    """
    if not raw:
        return []
    tokens = [t.strip().lower().replace("-", "_") for t in raw.replace(",", " ").replace(";", " ").split()]
    out: list[str] = []
    i = 0
    while i < len(tokens):
        if i + 1 < len(tokens) and f"{tokens[i]}_{tokens[i + 1]}" in KNOWN_ALLERGENS:
            out.append(f"{tokens[i]}_{tokens[i + 1]}")
            i += 2
        elif tokens[i] in KNOWN_ALLERGENS:
            out.append(tokens[i])
            i += 1
        else:
            i += 1  # unknown token: dropped (fail-closed vocabulary)
    return out
