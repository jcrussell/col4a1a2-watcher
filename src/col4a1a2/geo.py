"""A country from an affiliation string, deterministically and offline.

    resolve("Dept of X, Univ of Y, Springfield, IL 62701, USA.")  ->  ("US", "USA", "alias")

Used for one thing: counting where the papers come from, by the first author's
first affiliation. The answer is machine-derived and not hand-checked, so the
page and `geography.json` say so and count what could not be resolved.

The rules, and why:

- **The first institution, as far as the text marks it.** Only the part
  before the first ";" is read, and of that only the part before the first
  ", and " if that part names a country on its own ("Dept A, Paris, France,
  and Dept B, Boston, USA" is France). Institutions joined by a bare comma
  cannot be told apart from the parts of one address, so there the country
  written last is the one counted.
- **Parentheticals are dropped first**, before the string is split on
  commas: they hold authors' initials ("(A.B., C.D.)"), whose commas would
  otherwise cut the address short.
- **Right to left, by comma segment, never the whole string.** A country is
  written last; scanning the whole string would find Georgia in "Georgia
  Institute of Technology", Jordan in a surname and Guinea in "Papua New
  Guinea". Within a segment only its trailing words are tried, longest first,
  so a comma-less tail ("Zhengzhou China", "Seattle WA USA") still resolves
  and "New Mexico" is a state, not Mexico.
- **A bare two-letter code is only ever a US state, and never in the first
  segment.** "CA" is California, not Canada; Canada is written out.
- **Georgia is the US state by default.** It is the country only when the
  segment before it is a Georgian city we know (Tbilisi, Batumi, Kutaisi):
  "Tbilisi, Georgia" is GE, while "Atlanta, Georgia" and a Georgia with no
  known city before it are the US state; "Republic of Georgia", written
  out, is the country. Papers from Georgia the country are
  few, so a Georgian address naming no city we know is miscounted as the US.
- **"Republic of China" is Taiwan only on its own.** Preceded by any
  spelling of "People's" ("Peoples' Republic of China", "People Republic of
  China") it is China.
- **By what the text says.** "Hong Kong SAR, China" counts as HK and
  "Taipei, Taiwan, China" as TW: the more specific place, written just before
  China, wins.
- **Truncated or unrecognized strings stay unresolved**, and are counted.
- **Names come from ISO 3166, via pycountry**, never its `lookup` or
  `search_fuzzy`: `lookup` matches two-letter codes ("CA" would be Canada)
  and fuzzy matching is a guess. The tables are built once, at import.

`GEO_RESOLVER_VERSION` keys the tracked log `affiliations.jsonl`: bump it only
when a change here would resolve some string differently, and a new set of
rows is appended beside the old ones.
"""

from __future__ import annotations

import gettext
import logging
import re
import unicodedata
from dataclasses import dataclass

import pycountry

log = logging.getLogger("col4a1a2")

GEO_RESOLVER_VERSION = "1"

# Below this share resolved, a run warns: a collapse means the parsing broke.
MIN_RESOLVED = 0.85

_EMAIL = re.compile(r"\S+@\S+")
_ELECTRONIC = re.compile(r"\belectronic address\s*:?.*$", re.IGNORECASE)
_PUNCT = re.compile(r"[.\[\]{}\"“”+]")
_PAREN = re.compile(r"\([^()]*\)")
_AND = re.compile(r",\s*and\s+", re.IGNORECASE)  # ", and Dept B, ...": the next institution
_BRACKET = re.compile(r"\[[^\]]*\]")
_GLUED = re.compile(r"^([^\W\d]{4,})\d+$")  # "Singapore637553": a postcode run into the name

# Natural Earth features world-atlas draws with no ISO id, by name. Kosovo has no
# ISO code; XK is the user-assigned code in common use. N. Cyprus and Somaliland
# are drawn with no data.
UNNUMBERED = {"Kosovo": "XK", "N. Cyprus": None, "Somaliland": None}


def from_numeric(n: str) -> str | None:
    """The alpha-2 code for an ISO 3166-1 numeric code, as Natural Earth ids are written."""
    c = pycountry.countries.get(numeric=n)
    return c.alpha_2 if c else None


def name(code: str) -> str:
    """A country's short English name: ISO's common name where it has one ("Taiwan",
    not "Taiwan, Province of China"), else its name, uninverted."""
    if code == "XK":
        return "Kosovo"
    c = pycountry.countries.get(alpha_2=code)
    if not c:
        return code
    return getattr(c, "common_name", None) or _uninvert(c.name)


def _uninvert(s: str) -> str:
    """ISO writes some names inverted ("Korea, Republic of"); an address never does."""
    head, sep, tail = s.partition(", ")
    return f"{tail} {head}" if sep else s


def _key(s: str) -> str:
    """A name as `_tail` compares it: casefolded, without the punctuation `_words` drops, one space apart.
    ISO's bracketed alternatives ("Wales [Cymru GB-CYM]") go first."""
    return " ".join(_PUNCT.sub("", _PAREN.sub(" ", _BRACKET.sub(" ", s))).split()).casefold()


def _with_article(key: str) -> list[str]:
    """A name with and without a leading "the": "The Gambia", "Democratic Republic of the Congo"."""
    bare = key.removeprefix("the ")
    return [bare, "the " + bare]


# Every name ISO 3166-1 gives a country (name, common and official names, uninverted),
# in English and in the languages addresses are written in ("Deutschland", "Brasil").
# A spelling two countries share is dropped rather than guessed at.
LANGUAGES = ("de", "es", "fr", "it", "nl", "pt", "tr", "pl", "sv", "da", "nb", "fi", "cs")


def _iso_names() -> dict[str, str]:
    english: dict[str, str] = {}
    for c in pycountry.countries:
        for n in filter(None, (c.name, getattr(c, "common_name", None), getattr(c, "official_name", None))):
            for k in _with_article(_key(_uninvert(n))):
                english[k] = c.alpha_2
    native: dict[str, set[str]] = {}
    for lang in LANGUAGES:
        tr = gettext.translation("iso3166-1", pycountry.LOCALES_DIR, languages=[lang]).gettext
        for c in pycountry.countries:
            for n in filter(None, (c.name, getattr(c, "common_name", None), getattr(c, "official_name", None))):
                for k in _with_article(_key(_uninvert(tr(n)))):
                    native.setdefault(k, set()).add(c.alpha_2)
    out = {k: next(iter(v)) for k, v in native.items() if len(v) == 1 and k not in english}
    out.update(english)
    return out


# Regions written where a country would be: the UK's four nations, and Canada's and
# Australia's provinces, states and territories. Victoria is left out: it is also a
# city in Canada, and a university's name.
REGIONS = {"GB": {"GB-ENG", "GB-SCT", "GB-WLS", "GB-NIR"}, "CA": None, "AU": None}
NOT_REGIONS = {"victoria"}


def _regions() -> dict[str, str]:
    out = {}
    for country, codes in REGIONS.items():
        for sd in pycountry.subdivisions.get(country_code=country):
            if (codes is None or sd.code in codes) and _key(sd.name) not in NOT_REGIONS:
                out[_key(sd.name)] = country
    return out


# Ways the papers write a country that ISO does not list, casefolded, dots removed.
EXTRA_ALIASES = {
    "US": ["usa", "us", "united states", "united states of america"],
    "GB": ["uk", "great britain", "britain"],
    "CN": ["pr china", "p r china", "prc", "peoples republic of china", "people’s republic of china",
           "peoples' republic of china", "peoples’ republic of china", "people republic of china", "mainland china"],
    "TW": ["republic of china", "roc", "taiwan roc", "taiwan republic of china"],
    # "Republic of China" after a people-form is China, whatever the spelling: see `_tail`.
    "HK": ["hong kong sar", "hongkong", "hksar", "hong kong special administrative region"],
    "MO": ["macau", "macao sar", "macau sar"],
    "KR": ["korea", "korea south", "korea republic of", "rep of korea"],
    "KP": ["dprk"],
    "IR": ["ir iran", "iran islamic republic of"],
    "RU": ["russia"],
    # Written out, it is the country; a bare "Georgia" is decided by the city before it.
    "GE": ["republic of georgia"],
    "NL": ["holland"],
    "TR": ["turkey", "turkiye"],
    "CI": ["cote d'ivoire", "ivory coast"],
    "CD": ["dr congo", "drc", "congo-kinshasa"],
    "LA": ["lao pdr"],
    "MK": ["macedonia", "republic of north macedonia"],
    "BA": ["bosnia"],
    "SZ": ["swaziland"],
    "MM": ["burma"],
    "SA": ["kingdom of saudi arabia", "ksa"],
    "AE": ["uae"],
    "PS": ["palestine"],
    "IE": ["republic of ireland"],
    "XK": ["kosovo"],
    "CA": ["québec", "newfoundland"],
}
# Translated names that are also a city, a person or an English word, so an address
# ending in one would be misplaced: Salvador (Bahia), Granada (Spain), Norfolk
# (Virginia, England), Guadalupe (Mexico), Maurice and Maurizio (people), and
# "Island" (Iceland) in "Long Island". Better unresolved and counted than wrong.
NOT_NAMES = {"salvador", "granada", "norfolk", "guadalupe", "maurice", "maurizio", "island", "man", "benim", "fas"}
ALIASES: dict[str, str] = {k: v for k, v in {**_iso_names(), **_regions()}.items() if k not in NOT_NAMES}
ALIASES.update({a: code for code, names in EXTRA_ALIASES.items() for a in names})
# Georgia is both; decided by the city before it.
AMBIGUOUS = {"georgia"}

# The fifty states and DC, by name, and their two-letter postal codes (ISO 3166-2:US).
_STATES = [sd for sd in pycountry.subdivisions.get(country_code="US") if sd.type in ("State", "District")]
US_STATES = {_key(sd.name): sd.code.removeprefix("US-") for sd in _STATES} | {"washington dc": "DC"}
USPS = frozenset(US_STATES.values())
# ISO alpha-3, as a few papers write the country; only ever matched in capitals, and
# only these: most alpha-3 codes are also some institution's initials.
ALPHA3 = {a: pycountry.countries.get(alpha_3=a).alpha_2
          for a in ("USA", "GBR", "CHN", "IND", "SAU", "DEU", "FRA", "ITA", "ESP", "JPN", "KOR", "BRA", "AUS",
                    "CAN", "NLD", "CHE", "SWE", "TUR", "IRN", "POL")}

# Cities written with no country after them, and the cities that decide Georgia.
CITIES = {
    "atlanta": "US", "augusta": "US", "savannah": "US", "athens ga": "US", "boston": "US", "new york city": "US",
    "chicago": "US", "philadelphia": "US", "baltimore": "US", "bethesda": "US", "houston": "US",
    "los angeles": "US", "san francisco": "US", "seattle": "US", "st louis": "US", "saint louis": "US",
    "tbilisi": "GE", "batumi": "GE", "kutaisi": "GE",
    "beijing": "CN", "shanghai": "CN", "guangzhou": "CN", "shenzhen": "CN", "wuhan": "CN", "chengdu": "CN",
    "hangzhou": "CN", "nanjing": "CN", "zhengzhou": "CN", "changsha": "CN", "chongqing": "CN", "tianjin": "CN",
    "xi'an": "CN", "jinan": "CN", "shenyang": "CN", "harbin": "CN",
    "tokyo": "JP", "osaka": "JP", "kyoto": "JP", "seoul": "KR", "taipei": "TW", "singapore": "SG",
    "london": "GB", "paris": "FR", "berlin": "DE", "munich": "DE", "milan": "IT", "rome": "IT", "madrid": "ES",
    "barcelona": "ES", "amsterdam": "NL", "toronto": "CA", "montreal": "CA", "sydney": "AU", "melbourne": "AU",
    "tehran": "IR", "istanbul": "TR", "ankara": "TR", "new delhi": "IN", "mumbai": "IN", "cairo": "EG",
}



@dataclass(frozen=True)
class Resolution:
    country: str | None
    matched: str
    method: str  # alias | us_state | city | none


NONE = Resolution(None, "", "none")


def clean(s: str) -> str:
    """The part before the first ";", with parentheticals, email addresses and their labels removed."""
    s = unicodedata.normalize("NFC", s or "")
    s = s.split(";")[0]
    s = _ELECTRONIC.sub("", s)
    s = _EMAIL.sub("", s)
    while (t := _PAREN.sub(" ", s)) != s:  # innermost first, so nested parentheses go too
        s = t
    return s.strip(" \t\n.,")


def _words(segment: str) -> list[str]:
    """A segment's words, without parentheticals (authors' initials), punctuation, anything holding
    a digit (postcodes, street numbers) or a trailing "and" left by a cut-off list."""
    words = [_GLUED.sub(r"\1", w) for w in _PUNCT.sub("", _PAREN.sub(" ", segment)).split()]
    words = [w for w in words if not any(c.isdigit() for c in w)]
    while words and words[-1].casefold() == "and":
        words.pop()
    return words


def _tail(words: list[str], *, first: bool, alone: bool = False) -> tuple[str, str, str] | None:
    """(code, matched words, method) from a segment's trailing words, longest first."""
    for k in range(min(5, len(words)), 0, -1):
        tail = words[-k:]
        key = " ".join(tail).casefold()
        matched = " ".join(tail)
        if key in AMBIGUOUS:
            return ("?", matched, "ambiguous")
        if key in ALIASES:
            code = ALIASES[key]
            # "People's Republic of China" in a spelling not listed: China, not Taiwan.
            if code == "TW" and key.startswith("republic of china") and k < len(words) \
                    and words[-k - 1].casefold().startswith("people"):
                return ("CN", " ".join(words[-k - 1:]), "alias")
            return (code, matched, "alias")
        if key in US_STATES:
            return ("US", matched, "us_state")
        if key in CITIES:
            return (CITIES[key], matched, "city")
        # A bare code is a US state only where a state is written: after a comma,
        # or at the end of a comma-less address, never as an institution's initials
        # or a degree before the first comma ("John Smith MD, Department of ...").
        if k == 1 and tail[0] in USPS and (not first or (alone and len(words) >= 3)):
            return ("US", matched, "us_state")
        if k == 1 and tail[0] in ALPHA3:
            return (ALPHA3[tail[0]], matched, "alias")
    return None


def resolve(s: str | None) -> Resolution:
    """The country an affiliation names, or `NONE`."""
    text = clean(s or "")
    first = _AND.split(text, maxsplit=1)
    if len(first) > 1 and (hit := _resolve(first[0])).country:
        return hit
    return _resolve(text)


def _resolve(text: str) -> Resolution:
    """The country one address names, scanning its comma segments right to left."""
    segments = [x.strip() for x in text.split(",")]
    words = [_words(x) for x in segments]
    for i in range(len(segments) - 1, -1, -1):
        hit = _tail(words[i], first=i == 0, alone=len(segments) == 1)
        if not hit:
            continue
        code, matched, method = hit
        before = _tail(words[i - 1], first=i - 1 == 0) if i > 0 else None
        if method == "ambiguous":
            if before and before[2] == "city" and before[0] == "GE":
                return Resolution("GE", matched, "city")
            return Resolution("US", matched, "us_state")
        # Written as "<place>, China": the place says which.
        if code == "CN" and before and before[0] in ("HK", "MO", "TW"):
            return Resolution(before[0], before[1], before[2])
        return Resolution(code, matched, method)
    return NONE


def warn_on_collapse(asked: int, resolved: int, what: str) -> bool:
    """Log asked against resolved; warn, and return True, below `MIN_RESOLVED`."""
    log.info("%s: %d of %d affiliations resolved to a country", what, resolved, asked)
    if asked and resolved < asked * MIN_RESOLVED:
        log.warning("%s: only %d of %d affiliations resolved (below %.0f%%); check the resolver",
                    what, resolved, asked, 100 * MIN_RESOLVED)
        return True
    return False
