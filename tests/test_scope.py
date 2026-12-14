import json
from pathlib import Path

import pytest

from furnace.discovery.scope import FURNITURE, NOT_INCLUDED, KeywordScope, words

VOCABULARY = (
    Path(__file__).resolve().parents[2]
    / "backend/furnish-common/furnish_common/colors/vocabulary.json"
)


def test_words_are_lowercase_and_singular():
    assert words("Dining-Chairs_SET of 2") == ["dining", "chair", "set", "of", "2"]
    assert words("benches dresses glass status chaise") == [
        "bench",
        "dress",
        "glass",
        "status",
        "chaise",
    ]


def test_whole_words_only():
    scope = KeywordScope.of(include=["table"])
    assert scope.decide("oak-dining-table").in_scope
    assert not scope.decide("android-tablet").in_scope
    assert not scope.decide("comfortable-vegetable-stable").in_scope


def test_exclusion_wins_and_reports_the_longest_phrase():
    scope = KeywordScope.of(include=["table", "coffee table"], exclude=["lamp"])
    d = scope.decide("coffee-table-with-lamp")
    assert (d.in_scope, d.reason) == (False, "exclude:lamp")
    assert scope.decide("lift-top-coffee-table").reason == "include:coffee table"


def test_extend_adds_words_without_changing_the_original():
    extended = FURNITURE.extend(exclude=["polywood"])
    assert not extended.decide("polywood-adirondack-bench").in_scope
    assert FURNITURE.decide("polywood-storage-bench").in_scope


@pytest.mark.parametrize(
    "slug",
    [
        "light-gray-fabric-sofa",
        "cloth-upholstered-accent-chair",
        "hairpin-leg-coffee-table",
        "natural-linen-headboard",
    ],
)
def test_colours_and_materials_never_exclude(slug):
    assert FURNITURE.decide(slug).in_scope, FURNITURE.decide(slug)


@pytest.mark.parametrize(
    "slug",
    [
        "iron-table-lamp",
        "outdoor-patio-chair-cover",
        "4d-massage-chair",
        "bath-vanity-with-sink",
        "xbox-series-x-console",
        "carters-blanket-sleeper",
        "queen-air-mattress-with-headboard",
        "propane-fire-pit",
        "cascade-mountain-tech-padded-camp-chair",
        "tommy-bahama-hi-boy-beach-chair",
        "glide-bikes-12-ezee-glider-balance-bike",
        "pokmon-collectors-chest-plus-pencil-case",
        "vita-keyhole-4-x-4-composting-garden-bed",
        "table-tennis-paddle-set",
        "intex-pool-float",
        "elongated-toilet-seat",
        "board-game-night-bundle",
        "sunvilla-13ft-round-3-tier-cantilever-umbrella",
        "queen-mattress",
        "satin-nickel-cabinet-knob-10-pack",
    ],
)
def test_things_named_after_furniture_are_out(slug):
    assert not FURNITURE.decide(slug).in_scope, FURNITURE.decide(slug)


@pytest.mark.skipif(not VOCABULARY.exists(), reason="furnish-common not checked out")
def test_every_vocabulary_furniture_type_is_in_scope():
    types = json.loads(VOCABULARY.read_text())["furnitureTypes"]
    names = [t["name"] for t in types] + [
        a for t in types for a in t.get("aliases", [])
    ]
    missed = [
        n
        for n in names
        if n.lower() not in NOT_INCLUDED and not FURNITURE.decide(n).in_scope
    ]
    assert missed == []


@pytest.mark.parametrize(
    "slug",
    [
        "polywood-long-beach-adirondack-chair",
        "agio-7-piece-patio-dining-set",
        "sunvilla-5-piece-woven-conversation-set",
        "propane-fire-pit-table",
        "brandemore-chaise-lounges-2-pack",
        "outdoor-teak-bench",
        "patio-porch-swing",
    ],
)
def test_outdoor_furniture_is_in(slug):
    assert FURNITURE.decide(slug).in_scope, FURNITURE.decide(slug)


@pytest.mark.parametrize(
    "slug",
    [
        # ING-043: types vocabulary 9 has that single words used to exclude
        "stag-pacifica-outdoor-table-tennis-table-with-accessories-gray",
        "playcraft-sport-7-ft-pool-table",
        "triumph-48-in-air-hockey-game-table",
        "ashby-5-piece-living-room-set",
        "rolling-kitchen-cart-with-butcher-block-top",
        "3-shelf-over-the-toilet-storage-cabinet",
    ],
)
def test_borderline_types_are_in(slug):
    assert FURNITURE.decide(slug).in_scope, FURNITURE.decide(slug)


@pytest.mark.parametrize(
    "slug",
    [
        # West Elm lists ~50 banquettes (2026-12-12)
        "build-your-own-mid-century-banquette",
        "mp-anniina-channeled-u-shaped-dining-banquette",
    ],
)
def test_furniture_beyond_the_vocabulary_is_in(slug):
    assert FURNITURE.decide(slug).in_scope, FURNITURE.decide(slug)


def test_a_longer_inclusion_covers_an_exclusion():
    scope = KeywordScope.of(include=["vanity", "sink vanity"], exclude=["sink"])
    assert scope.decide("single-sink-vanity").reason == "include:sink vanity"
    assert scope.decide("kitchen-sink").reason == "exclude:sink"
    # covered in one place doesn't cover it everywhere
    assert scope.decide("sink-vanity-with-sink-faucet").reason == "exclude:sink"


@pytest.mark.parametrize(
    "slug,in_scope",
    [
        # Pottery Barn lists ~120 vanities and ~6 kitchen islands (2026-12-12)
        ("moro-single-sink-vanity-24-mp", True),
        ("wilbur-72-double-bath-vanity-mp", True),
        ("anton-double-bathroom-vanity-68-78-b4129", True),
        ("toulouse-vanity-desk", True),
        ("reed-kitchen-island", True),
        ("russo-vanity-mirror-mp", False),
        ("marble-vanity-backsplash-mp", False),
        ("emma-3-light-vanity-fixture-by-artika", False),
        ("ove-bennett-4-light-vanity", False),
        ("housemark-liam-3-light-led-bath-vanity", False),
        ("vanity-fair-everyday-napkin-2-ply-110-count-6-pack", False),
        ("vintage-islands-tropical-floral-pillow", False),
        ("kohler-kitchen-sink", False),
    ],
)
def test_vanities_and_kitchen_islands(slug, in_scope):
    assert FURNITURE.decide(slug).in_scope is in_scope, FURNITURE.decide(slug)
