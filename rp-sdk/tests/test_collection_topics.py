"""``GET /api/v1/collection/topics.json``: the served topics index."""

import shutil

from researcher_profiles import ResearcherProfile

from .factories import build_profile_dir

ADA, BOB, CY = "0000-0002-1825-0097", "0000-0001-5109-3700", "0000-0004-4600-113X"
TOPICS = "/api/v1/collection/topics.json"


def _topic(code: str, display: str, **entry) -> dict:
    """An OpenAlex-topic research interest, inferred from papers unless ``entry`` says otherwise."""
    return {
        "@type": "ResearchInterest",
        "concept": {
            "@id": f"https://openalex.org/{code}",
            "system": "https://openalex.org/topics",
            "code": code,
            "display": display,
        },
        "method": "inferred",
        "generator": "openalex-topics@2026-09",
        "assertedAt": "2026-10-01T00:00:00Z",
        **entry,
    }


CHROMATIN = _topic("T1", "Genomics and Chromatin Dynamics")
METHYLATION = _topic("T2", "Epigenetics and DNA Methylation")
TEXT = {
    "@type": "ResearchInterest",
    "concept": {"label": "Turning GWAS hits into mechanisms", "unmapped": True},
    "method": "inferred",
    "generator": "llm",
    "assertedAt": "2026-10-01T00:00:00Z",
    "weight": 0.5,
}


def test_topics_group_the_profiles_a_caller_may_read(any_store, tmp_path, make_api_client):
    """A topic lists the profiles that claim it, by the card ``base`` URL. A
    free-text interest is no topic, an owner's neutral answer takes a topic
    off, and a profile whose interests section the caller may not read is in
    no topic."""
    build_profile_dir(tmp_path / "ada", rid=ADA, research_interests=[CHROMATIN, METHYLATION, TEXT])
    neutral = _topic(
        "T2", "Epigenetics and DNA Methylation", method="declared", generator="user", weight=0
    )
    build_profile_dir(
        tmp_path / "bob",
        rid=BOB,
        research_interests=[
            CHROMATIN,
            METHYLATION,
            {**neutral, "assertedAt": "2026-11-01T00:00:00Z"},
        ],
    )
    build_profile_dir(
        tmp_path / "cy",
        rid=CY,
        research_interests=[CHROMATIN],
        section_visibility=[{"section": "focus", "visibility": "private"}],
    )
    for slug in ("ada", "bob", "cy"):
        if hasattr(any_store, "put"):
            any_store.put(ResearcherProfile.from_files(tmp_path / slug))
        else:
            shutil.copytree(tmp_path / slug, any_store.root / slug)
    c = make_api_client(any_store, tier_from_header=True)

    def index(tier: str) -> dict:
        r = c.get(TOPICS, headers={"X-Tier": tier})
        assert r.status_code == 200, r.text
        assert r.headers["cache-control"] == "private, no-store"
        return {
            label: [b.removeprefix("http://testserver/api/v1/profiles/") for b in bases]
            for label, bases in r.json()["index"].items()
        }

    assert index("public") == {
        "epigenetics and dna methylation": ["ada/content/"],
        "genomics and chromatin dynamics": ["ada/content/", "bob/content/"],
    }
    assert index("private")["genomics and chromatin dynamics"] == [
        "ada/content/",
        "bob/content/",
        "cy/content/",
    ]
    # The bases are the cards' own, so a client can name each member.
    cards = {card["base"] for card in c.get("/api/v1/collection.json").json()["cards"]}
    assert {f"http://testserver/api/v1/profiles/{s}/content/" for s in ("ada", "bob")} <= cards
