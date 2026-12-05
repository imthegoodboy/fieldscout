"""The anti-hallucination rules: names and facts must be traceable to fetched text."""
from fieldscout import verify
from fieldscout.config import find_industry
from fieldscout.discover import Pool, build_queries, generic_words

GENERIC = generic_words(find_industry("Repair and Servicing"))


def test_business_name_must_be_in_source_text():
    assert verify.name_in_text("Fixit Mobile Repair Pvt Ltd", "Welcome to FixIt mobile repairs, Delhi", GENERIC)
    assert not verify.name_in_text("Fixit Mobile Repair", "Best phone repair shops in Noida", GENERIC)


def test_generic_phrases_are_not_businesses():
    pool = Pool(GENERIC)
    pool.add("Mobile Repair", source={"url": "https://x.example", "kind": "search"})
    pool.add("Mobile Repair Shop", source={"url": "https://x.example", "kind": "search"})
    pool.add("Yaantra", source={"url": "https://y.example", "kind": "search"})
    assert [i["name"] for i in pool.items.values()] == ["Yaantra"]


def test_pool_merges_by_domain_and_counts_map_sites():
    pool = Pool(GENERIC)
    pool.add("Acme Phone Care", website="https://acmephone.in/about", source={"url": "a", "kind": "search"})
    pool.add("ACME Phone Care Pvt Ltd", website="https://www.acmephone.in", source={"url": "b", "kind": "search"})
    pool.add("Acme Phone Care", source={"url": "c", "kind": "openstreetmap"}, signal={"osm": True})
    pool.add("Acme Phone Care", source={"url": "d", "kind": "openstreetmap"}, signal={"osm": True})
    assert len(pool.items) == 1
    item = next(iter(pool.items.values()))
    assert item["domain"] == "acmephone.in" and item["osm_count"] == 2 and len(item["sources"]) == 4


def test_linkedin_title_glued_by_search_engine_is_trimmed():
    t = "Jay Prakash - Founder at GoRepair Enterprises | Mobile and ...Rahul Kumar - Founder at Mob"
    assert verify.parse_linkedin_title(t) == {"name": "Jay Prakash", "headline": "Founder at GoRepair Enterprises"}


def test_linkedin_slug_must_match_person():
    assert verify.slug_matches_name("Imran Khan", "https://in.linkedin.com/in/imran-khan-528153110")
    assert not verify.slug_matches_name("Jay Prakash", "https://in.linkedin.com/in/callme404")
    assert verify.normalise_linkedin("https://in.linkedin.com/in/imran-khan-528153110?trk=x") == \
        "https://www.linkedin.com/in/imran-khan-528153110/"


def test_evidence_quotes_must_exist_in_page():
    page = "We have 14 service centres across Delhi NCR with over 120 trained technicians."
    assert verify.quote_supported("14 service centres across Delhi NCR", page)
    assert not verify.quote_supported("25 service centres across India", page)


def test_person_detection():
    assert verify.looks_like_person("Rahul Sharma")
    assert not verify.looks_like_person("Customer Care")
    assert not verify.looks_like_person("Team1 Support")
    assert not verify.person_in_text("Rahul Sharma", "Founded by R. Sharma in 2015")


def test_query_budget_spreads_over_subtypes():
    prof = find_industry("Repair and Servicing")
    qs = build_queries(prof, ["Delhi", "Noida"], 30)
    assert len(qs) <= 30
    assert len({q["subtype"] for q in qs}) >= 6
    assert all("{" not in q["q"] for q in qs)


def test_third_party_text_needs_the_full_business_name():
    assert not verify.business_named_in("Service Clone", "At Clone, I'm building general-purpose androids")
    assert verify.business_named_in("Service Clone", "Founder at Service Clone, Delhi")
    assert verify.business_named_in("Acme Phone Care Pvt Ltd", "Owner - Acme Phone Care | LinkedIn")
    assert verify.business_named_in("Cashify", "Mandeep Manocha - Cashify | LinkedIn")
