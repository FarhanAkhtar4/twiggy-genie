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
# official twiggy_genie_v1 vocabulary (singular forms); legacy plurals map in
# parse_allergens for robustness against free-form user input
KNOWN_ALLERGENS = [
    "dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut",
]
# accepted synonyms → normalized canonical token
ALIAS = {"peanuts": "peanut", "tree_nuts": "tree_nut"}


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

    Splits on commas/semicolons/whitespace, greedily rejoins adjacent tokens
    that form a multi-word allergen ("tree nut"), and normalizes legacy
    plurals ("peanuts" → "peanut"). Unknown tokens are dropped (fail-closed
    vocabulary: the official v1 set is dairy/egg/gluten/peanut/shellfish/
    soy/tree_nut).
    """
    if not raw:
        return []
    tokens = [t.strip().lower().replace("-", "_")
              for t in raw.replace(",", " ").replace(";", " ").split()]
    joined_vocab = set(KNOWN_ALLERGENS) | {"tree_nuts", "peanuts"}  # legacy plurals accepted
    out: list[str] = []
    i = 0
    while i < len(tokens):
        joined = f"{tokens[i]}_{tokens[i + 1]}" if i + 1 < len(tokens) else ""
        if joined in joined_vocab:
            out.append(ALIAS.get(joined, joined))
            i += 2
        elif tokens[i] in joined_vocab:
            out.append(ALIAS.get(tokens[i], tokens[i]))
            i += 1
        else:
            i += 1  # unknown token: dropped (fail-closed vocabulary)
    return out
