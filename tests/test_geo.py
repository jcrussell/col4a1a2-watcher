"""Country from an affiliation string. Synthetic strings only: no real affiliation is a fixture."""

import logging

import pytest

from col4a1a2 import geo


@pytest.mark.parametrize("text, country, method", [
    ("Dept of A, Univ of B, Springfield, IL 62701, USA.", "US", "alias"),
    ("Dept of A, Univ of B, Sometown, CA 90000", "US", "us_state"),      # CA is California, never Canada
    ("Dept of A, Univ of B, Sometown, ON, Canada", "CA", "alias"),
    ("Dept of A, Univ of B, Sometown, Georgia, USA", "US", "alias"),
    ("Dept of A, Univ of B, Atlanta, Georgia", "US", "us_state"),
    ("Dept of A, Univ of B, Sometown, Georgia", "US", "us_state"),
    ("Dept of A, Univ of B, Tbilisi, Georgia", "GE", "city"),
    ("Dept of A, Univ of B, Sometown, Republic of Georgia", "GE", "alias"),  # written out, the country
    ("Georgia Institute of Testing, Sometown, Japan", "JP", "alias"),     # never a whole-string scan
    ("Dept of A, Univ of B, Albuquerque, New Mexico", "US", "us_state"),
    ("Dept of A, Univ of B, Port Moresby, Papua New Guinea", "PG", "alias"),
    ("Dept of A, Univ of B, Testville, P.R. China", "CN", "alias"),
    ("Dept of A, Univ of B, Testville 450000 China", "CN", "alias"),     # comma-less tail
    ("Dept of A Univ of B Testville WA  USA", "US", "alias"),
    ("Dept of A Univ of B Testville WA 98000", "US", "us_state"),
    ("Dept of A, Univ of B, Hong Kong SAR, China", "HK", "alias"),
    ("Dept of A, Univ of B, Taipei, Taiwan, China", "TW", "alias"),
    ("Dept of A, Univ of B, Testville, Korea", "KR", "alias"),
    ("Dept of A, Univ of B, Testville, The Netherlands", "NL", "alias"),
    ("Dept of A, Univ of B, Testville, Sweden (A.B.C.)", "SE", "alias"),
    ("Dept A, Univ B, Testville, Sweden (A.B., C.D.)", "SE", "alias"),   # commas inside parentheses
    ("Dept A (Unit (X, Y)), Univ B, Testville, Norway", "NO", "alias"),  # nested
    ("Dept of A, Univ of B, Testville, Taiwan, Republic of China", "TW", "alias"),
    ("Dept of A, Univ of B, Testville, Republic of China", "TW", "alias"),
    ("Dept of A, Univ of B, Testville, Peoples' Republic of China", "CN", "alias"),
    ("Dept of A, Univ of B, Testville, People Republic of China", "CN", "alias"),
    ("Dept of A, Univ of B, Testville, Peoples` Republic of China", "CN", "alias"),  # any people-form
    ("Dept A, Univ B, Testville, France, and Dept C, Univ D, Testtown, USA", "FR", "alias"),
    ("Dept of A, and Dept of C, Univ of B, Testville, Denmark", "DK", "alias"),  # first part has no country
    ("Dept of A, Univ of B, Testville, Germany and", "DE", "alias"),
    ("Dept of A, Univ of B, Testland 637000", None, "none"),
    ("Dept of A, Univ of B, Testville, France. Electronic address: someone@example.org.", "FR", "alias"),
    ("Dept of A, Univ of B, Testville, Italy someone@example.org", "IT", "alias"),
    ("Dept of A, Univ of B, Testville, Spain; Dept of C, Univ of D, Testtown, Portugal", "ES", "alias"),
    ("Dept of A, Univ of B, Testville, Swed", None, "none"),               # truncated: counted, not guessed
    ("", None, "none"),
    (None, None, "none"),
])
def test_geo_resolves(text, country, method):
    r = geo.resolve(text)
    assert (r.country, r.method) == (country, method), r


def test_the_matched_token_is_the_country_words_only():
    r = geo.resolve("Dept of A, Univ of B, Testville 450000, People's Republic of China. a@b.cn")
    assert r.matched == "People's Republic of China"
    assert "@" not in geo.clean("Dept of A, Testville, Spain. Electronic address: a@b.es")


def test_resolver_warns_on_collapse(caplog):
    with caplog.at_level(logging.INFO, logger="col4a1a2"):
        assert not geo.warn_on_collapse(100, 90, "test")
        assert geo.warn_on_collapse(100, 50, "test")
    assert any(r.levelname == "WARNING" and "50 of 100" in r.message for r in caplog.records)


def test_iso_names_cover_what_the_hand_tables_did():
    """The tables come from ISO 3166 (pycountry); these are the spellings that needed care."""
    for written, code in [("wales", "GB"), ("the gambia", "GM"), ("democratic republic of the congo", "CD"),
                          ("south korea", "KR"), ("iran", "IR"), ("viet nam", "VN"), ("deutschland", "DE"),
                          ("maroc", "MA"), ("newfoundland", "CA"), ("kosovo", "XK")]:
        assert geo.ALIASES[written] == code, written
    assert geo.US_STATES["district of columbia"] == "DC" and len(geo.USPS) == 51
    assert geo.from_numeric("158") == "TW" and geo.name("KR") == "South Korea" and geo.name("XK") == "Kosovo"
    assert not geo.NOT_NAMES & set(geo.ALIASES), "a city, a person or a word is never a country"


@pytest.mark.parametrize("text", ["Dept of A, Univ of B, Granada", "Dept of A, Stony Brook, Long Island",
                                  "Dept of A, Univ of B, Salvador"])
def test_a_city_named_like_a_country_elsewhere_stays_unresolved(text):
    assert geo.resolve(text).country is None


def test_a_degree_before_the_first_comma_is_not_a_state():
    """A bare postal code is a state after a comma or at the end of a comma-less
    address; "MD" after a name in the first segment is a degree."""
    assert geo.resolve("Jane Example MD, Dept of A, Univ of B").country is None
    assert geo.resolve("Dept of A Univ of B Testville MD").country == "US"
    assert geo.resolve("Dept of A, Univ of B, Testville, MD").country == "US"
