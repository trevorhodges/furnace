"""Deciding from a few words (usually a URL slug) whether a product is in scope.

KeywordScope matches whole words and phrases, so "table" doesn't match
"tablet" or "comfortable". Exclusions win over inclusions: "table-lamp" is out.
Discover favours recall; Foundry's Extract confirms scope from the page itself.
An exclusion inside a longer inclusion yields to it: "sink" is out, but
"single-sink-vanity" matches "sink vanity" and is in.

FURNITURE is the default for Furnish: furniture, indoor and outdoor, as the
vocabulary's furniture types describe it (backend/furnish-common vocabulary.json; a test
checks every type name and alias is included, except NOT_INCLUDED). Vendors
extend it with their own words. Exclusions are words that name something else
("lamp") or an accessory ("cover"), never colours or materials ("light", "cloth").
The test of scope: a piece of furniture people would tell apart by looking at
it. Mattresses, cushions, umbrellas and portable camp or beach chairs are out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from furnace.discovery.model import ScopeDecision


def words(text: str) -> list[str]:
    """Lowercase words, singular: 'Dining-Chairs_Set' -> ['dining', 'chair', 'set']."""
    return [_singular(w) for w in re.split(r"[^a-z0-9]+", text.lower()) if w]


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith(("ches", "shes", "sses", "xes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _phrases(terms) -> frozenset[tuple[str, ...]]:
    return frozenset(tuple(words(t)) for t in terms if words(t))


@dataclass(frozen=True)
class KeywordScope:
    include: frozenset[tuple[str, ...]]
    exclude: frozenset[tuple[str, ...]] = field(default_factory=frozenset)

    @classmethod
    def of(cls, include, exclude=()) -> "KeywordScope":
        return cls(_phrases(include), _phrases(exclude))

    def extend(self, include=(), exclude=()) -> "KeywordScope":
        return KeywordScope(
            self.include | _phrases(include), self.exclude | _phrases(exclude)
        )

    def decide(self, text: str) -> ScopeDecision:
        found = words(text)
        hit = _first_match(found, self.exclude, ignore=_spans(found, self.include))
        if hit:
            return ScopeDecision(in_scope=False, reason=f"exclude:{hit}")
        hit = _first_match(found, self.include)
        if hit:
            return ScopeDecision(in_scope=True, reason=f"include:{hit}")
        return ScopeDecision(in_scope=False, reason="no furniture word")


def _spans(found: list[str], phrases) -> list[tuple[int, int]]:
    """Where each phrase occurs in `found`: (start, end) word positions."""
    return [
        (i, i + len(phrase))
        for phrase in phrases
        for i in range(len(found) - len(phrase) + 1)
        if tuple(found[i : i + len(phrase)]) == phrase
    ]


def _first_match(found: list[str], phrases, ignore=()) -> str:
    """The longest phrase that occurs in `found` as consecutive words.

    An occurrence inside a longer `ignore` span doesn't count: that is how an
    inclusion such as "sink vanity" covers the exclusion "sink".
    """
    best = ""
    for phrase in phrases:
        n = len(phrase)
        if n > len(found) or len(" ".join(phrase)) <= len(best):
            continue
        for i in range(len(found) - n + 1):
            if tuple(found[i : i + n]) != phrase:
                continue
            if any(a <= i and i + n <= b and b - a > n for a, b in ignore):
                continue
            best = " ".join(phrase)
            break
    return best


# Vocabulary aliases too ambiguous to use alone: "server" is mostly electronics,
# "sleeper" mostly baby clothing (sleeper sofas still match "sofa")
NOT_INCLUDED = {"server", "sleeper"}

FURNITURE = KeywordScope.of(
    include=[
        # seating
        "sofa",
        "couch",
        "settee",
        "loveseat",
        "love seat",
        "sectional",
        "chair",
        "armchair",
        "recliner",
        "glider",
        "euro lounger",
        "ottoman",
        "pouf",
        "footstool",
        "bench",
        "banquette",  # not a vocabulary type: Extract maps it to Bench
        "stool",
        "barstool",
        "futon",
        "sleeper sofa",
        "sofa bed",
        "chaise sectional",
        # tables
        "table",
        "dinette",
        # beds and bedroom
        "bed",
        "daybed",
        "headboard",
        "bedroom set",
        "bedroom collection",
        "bedroom suite",
        "dresser",
        "nightstand",
        "night table",
        "chest",
        "chest of drawers",
        "armoire",
        "wardrobe",
        # dining
        "dining set",
        "dining collection",
        "dining room set",
        "living room set",
        # storage and media
        "bookcase",
        "bookshelf",
        "shelving unit",
        "etagere",
        "cabinet",
        "curio",
        "console",
        "credenza",
        "sideboard",
        "buffet",
        "hutch",
        "tv stand",
        "entertainment center",
        "media console",
        "lateral file",
        # kitchen and bath (not vocabulary types)
        "kitchen island",
        "kitchen cart",
        "island cart",
        "over the toilet",  # bathroom storage; covers the exclusion "toilet"
        "vanity",
        "sink vanity",  # covers the exclusion "sink"
        "bath vanity",  # covers the exclusion "bath"
        # game tables (the user's call, 2026-12-13); each covers an exclusion
        "game table",
        "pool table",
        "billiard table",
        "table tennis table",
        "ping pong table",
        # office
        "desk",
        "workstation",
        "office set",
        "office suite",
        "office collection",
        "desk set",
        # outdoor
        "adirondack",
        "chaise",
        "lounger",
        "sunbed",
        "rocker",
        "patio set",
        "conversation set",
        "seating set",
        "lounge set",
        "bistro set",
        "patio bar set",
        "outdoor bar set",
        "fire pit set",
        "deck box",
        "outdoor storage box",
        "patio storage box",
        "deck storage box",
        "porch swing",
        "patio swing",
    ],
    exclude=[
        # not furniture, though named after it
        "lamp",
        "lighting",
        "chandelier",
        "vanity light",
        "vanity mirror",
        "vanity fixture",
        "light vanity",  # 3-light vanity: a light fixture
        "led bath vanity",
        "vanity fair",  # a brand of paper napkins
        "sconce",
        "backsplash",
        "pendant light",
        "ceiling light",
        "floor light",
        "night light",
        "string light",
        "led light",
        "light fixture",
        "light bulb",
        "ceiling fan",
        "speaker",
        "sink",
        "faucet",
        "toilet",
        "bath",
        "shower",
        "heater",
        "massage",
        "massager",
        "game",
        "toy",
        "doll",
        "bike",
        "bicycle",
        "camp",
        "camping",
        "beach chair",
        "beach cart",
        "beach wagon",
        "beach tent",
        "beach towel",
        "pool",
        "floating",
        "pokmon",
        "pokemon",
        "dollhouse",
        "crib",
        "mattress topper",
        "air mattress",
        "pillow",
        "comforter",
        "duvet",
        "sheet",
        "blanket",
        "quilt",
        "bedding",
        "tablecloth",
        "table cloth",
        "linen set",
        "table runner",
        "placemat",
        "caddy",
        "scratcher",
        "cat tree",
        "pet",
        "dog",
        "cat",
        "crate",
        "kennel",
        "planter",
        "plant",
        "golf",
        "driver",
        "trailer",
        "garage",
        "locker",
        "tool",
        "toolbox",
        "workbench",
        "freezer",
        "refrigerator",
        "cooler",
        "device",
        "therapy",
        "monitor arm",
        "xbox",
        "playstation",
        "nintendo",
        # accessories for furniture
        "cover",
        "slipcover",
        "cushion",
        "pad",
        "mat",
        "protector",
        "replacement",
        "hardware",
        "knob",
        "drawer pull",
        "cabinet pull",
        "hinge",
        # outdoor things that aren't furniture
        "garden bed",
        "raised bed",
        "table tennis",
        "ping pong",
        "pickleball",
        "beach lounger",
        "beach day",
        "umbrella",
        "canopy",
        "shed",
        "grill",
        "hammock",
        "gazebo",
        "pergola",
    ],
)
