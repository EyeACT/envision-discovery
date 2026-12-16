"""Cleaning for dataset metadata: licenses, creators, affiliations and keywords.

The license policy and the name and keyword checks come from fair-ly-accurate
(``fairly``), the same copy poster-repo-to-json uses, so both pipelines clean
these fields the same way:

* ``fairly.licenses``: one license vocabulary (SPDX / Creative Commons), the
  rights entry for each license (name, URL, SPDX id), and the junk test for
  values that are not a license ("No license available").
* ``fairly.people``: junk creator names, affiliation text that bled into a
  name, and two name forms of one person.
* ``fairly.subjects``: splitting lumped keyword strings, the dedup key.
* ``fairly.presets``: the organization and subject cleaners.

Everything here is deterministic and works on one record at a time, except
``harmonize_corpus``, which picks one spelling for values that differ only in
case, accents or punctuation across a whole export.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict

from fairly.controlled import fold_key
from fairly.licenses import license_from_uri, license_info, normalize, normalize_rights_list
from fairly.people import creator_name_is_junk, fold_name, is_placeholder, same_author, split_name_affiliation
from fairly.presets import ORG_CLEANER, SUBJECT_CLEANER
from fairly.subjects import split_subject, subject_key

# ---------------------------------------------------------------------------
# Licenses
# ---------------------------------------------------------------------------


def _rights_candidates(value) -> list:
    """Flatten the license shapes the repository APIs use into rights entries.

    Handles strings (ids, names, URLs), Zenodo legacy ``{"id": ...}``,
    InvenioRDM ``{"id", "title": {"en": ...}, "props": {"url": ...}}``,
    Figshare ``{"name", "url"}``, DataCite ``{"rights", "rightsUri",
    "rightsIdentifier"}`` and lists of any of these.
    """
    if value is None:
        return []
    if isinstance(value, list):
        out = []
        for v in value:
            out.extend(_rights_candidates(v))
        return out
    if isinstance(value, str):
        return [value] if value.strip() else []
    if not isinstance(value, dict):
        return []
    if any(k in value for k in ("rights", "rightsUri", "rightsURI", "rightsIdentifier", "rightsName")):
        return [value]
    title = value.get("title")
    if isinstance(title, dict):
        title = title.get("en") or next(iter(title.values()), None)
    props = value.get("props") if isinstance(value.get("props"), dict) else {}
    uri = value.get("url") or value.get("link") or props.get("url")
    name = value.get("name") or title
    ident = value.get("id") or value.get("identifier")
    entry = {}
    if isinstance(ident, str) and ident.strip():
        entry["rightsIdentifier"] = ident
    if isinstance(name, str) and name.strip():
        entry["rights"] = name
    if isinstance(uri, str) and uri.strip():
        entry["rightsUri"] = uri
    return [entry] if entry else []


def rights_list(*values) -> list[dict]:
    """The license values as cleaned DataCite rights entries (``rights``,
    ``rightsUri``, ``rightsIdentifier``...), every entry kept, junk dropped.
    This is what a scraper stores next to the one canonical ``license`` value,
    so a second license or a custom license URL is not lost."""
    entries = []
    for v in values:
        entries.extend(_rights_candidates(v))
    return normalize_rights_list(entries)


def canonical_license(*values) -> str | None:
    """One license value for a record: the canonical id (``CC-BY-4.0``) when any
    of ``values`` is a known license, else the first value that is real license
    text and not a placeholder, else None."""
    entries = []
    for v in values:
        entries.extend(_rights_candidates(v))
    cleaned = normalize_rights_list(entries)
    for e in cleaned:
        if e.get("rightsIdentifier"):
            return e["rightsIdentifier"]
        canon = normalize(e.get("rights") or "")
        if canon:
            return canon
    for e in cleaned:
        text = e.get("rights") or e.get("rightsName")
        if isinstance(text, str) and text.strip():
            return " ".join(text.split())
    return None


def addf_rights(*values) -> list[dict]:
    """Rights entries in the AI-READI dataset_description shape.

    A known license gives ``rightsName`` (its full title), ``rightsURI`` and,
    for SPDX licenses, ``rightsIdentifier`` with the SPDX scheme. Unknown
    license text is kept as ``rightsName`` alone. Values that are not a license
    ("No license available") give nothing, so a record without a license has an
    empty list."""
    entries = []
    for v in values:
        entries.extend(_rights_candidates(v))
    out, seen = [], set()
    for e in normalize_rights_list(entries):
        name = e.get("rights") or e.get("rightsName")
        if not isinstance(name, str) or not name.strip():
            continue
        item = {"rightsName": " ".join(name.split())}
        uri = e.get("rightsUri") or e.get("rightsURI")
        if uri:
            item["rightsURI"] = uri
        if e.get("rightsIdentifierScheme") == "SPDX":
            item["rightsIdentifier"] = {
                "rightsIdentifierValue": e["rightsIdentifier"],
                "rightsIdentifierScheme": "SPDX",
                "schemeURI": e.get("schemeUri") or "https://spdx.org/licenses/",
            }
        key = e.get("rightsIdentifier") or fold_key(item["rightsName"])
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def license_is_known(value) -> bool:
    """True when ``value`` resolves to a license in the shared vocabulary."""
    canon = normalize(value) if isinstance(value, str) else None
    canon = canon or (license_from_uri(value) if isinstance(value, str) else None)
    return bool(canon and license_info(canon))


# ---------------------------------------------------------------------------
# Text values
# ---------------------------------------------------------------------------

_TRAILING_MARKS_RE = re.compile(r"[\*†‡\s]+$")
_ON_BEHALF_RE = re.compile(r"\s+on behalf of\b.*$", re.I)


def clean_text(value) -> str:
    """NFKC, one space between words, no outer spaces."""
    if not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFKC", value).split())


def clean_affiliation(value) -> str | None:
    """An affiliation name through the shared organization cleaner, or None when
    it is junk (placeholder, URL, a bare generic like "University")."""
    text = clean_text(value)
    if not text or is_placeholder(text):
        return None
    return ORG_CLEANER.clean(text)


# ---------------------------------------------------------------------------
# Creators
# ---------------------------------------------------------------------------

_ORCID_RE = re.compile(r"(\d{4}-\d{4}-\d{4}-\d{3}[\dX])", re.I)


def _orcid_checksum_ok(orcid: str) -> bool:
    """ISO 7064 11,2 check digit, as ORCID defines it."""
    digits = orcid.replace("-", "")
    total = 0
    for ch in digits[:-1]:
        total = (total + int(ch)) * 2
    check = (12 - total % 11) % 11
    return digits[-1].upper() == ("X" if check == 10 else str(check))


def orcid_url(value) -> str | None:
    """``https://orcid.org/0000-...`` for a valid ORCID given bare or as a URL,
    else None (a wrong check digit gives None)."""
    m = _ORCID_RE.search(value) if isinstance(value, str) else None
    if not m or not _orcid_checksum_ok(m.group(1)):
        return None
    return f"https://orcid.org/{m.group(1).upper()}"


def _orcids(ids) -> set:
    return {i["nameIdentifierValue"] for i in ids if i.get("nameIdentifierScheme") == "ORCID"}


def _one_person(a: dict, b: dict) -> bool:
    """Two creator entries are one person only when their names are the same
    words in another case, order or accent form (``Milani, Paolo`` and ``paolo
    milani``) and they do not carry two different ORCIDs. An initial is not
    enough (``Zhang, J.`` may be another Zhang)."""
    if not (a["nameType"] == b["nameType"] == "Personal"):
        return False
    oa, ob = _orcids(a.get("nameIdentifier") or []), _orcids(b.get("nameIdentifier") or [])
    if oa and ob:
        return bool(oa & ob)
    if not same_author(a["creatorName"], b["creatorName"]):
        return False
    words = lambda n: sorted(fold_name(n).replace(",", " ").split())  # noqa: E731
    return words(a["creatorName"]) == words(b["creatorName"])



def _affiliation_names(affiliation) -> list[str]:
    if affiliation is None:
        return []
    items = affiliation if isinstance(affiliation, list) else [affiliation]
    names = []
    for a in items:
        if isinstance(a, dict):
            a = a.get("affiliationName") or a.get("name") or a.get("affiliation")
        if isinstance(a, str):
            names.append(a)
    return names


def _dedup_affiliations(names) -> list[str]:
    out, seen = [], set()
    for n in names:
        c = clean_affiliation(n)
        if not c:
            continue
        k = fold_key(c)
        if k in seen:
            continue
        seen.add(k)
        out.append(c)
    return out


def clean_creators(creators) -> list[dict]:
    """Clean a creator list in the AI-READI shape (``creatorName``, ``nameType``,
    ``affiliation`` as ``[{"affiliationName": ...}]``, optional ``nameIdentifier``).

    Junk names are dropped, affiliation text that bled into a name is moved to
    the affiliation, affiliations go through the organization cleaner, and two
    entries for one person (``Milani, Paolo`` and ``MILANI PAOLO``, or the same
    ORCID) become one, keeping the first name form and both sets of affiliations
    and identifiers. Order is kept."""
    out: list[dict] = []
    for c in creators or []:
        if isinstance(c, str):
            c = {"creatorName": c}
        if not isinstance(c, dict):
            continue
        name = clean_text(c.get("creatorName") or c.get("name") or "")
        name = _TRAILING_MARKS_RE.sub("", _ON_BEHALF_RE.sub("", name)).strip()
        if creator_name_is_junk(name):
            continue
        name, bled = split_name_affiliation(name)
        affs = _affiliation_names(c.get("affiliation"))
        if bled:
            affs.append(bled)
        name_type = c.get("nameType") if c.get("nameType") in ("Personal", "Organizational") else "Personal"
        entry = {"creatorName": name, "nameType": name_type}
        ids = [i for i in c.get("nameIdentifier") or [] if isinstance(i, dict) and i.get("nameIdentifierValue")]
        orcid = orcid_url(c.get("orcid"))
        if orcid and not any(i.get("nameIdentifierScheme") == "ORCID" for i in ids):
            ids.append({"nameIdentifierValue": orcid, "nameIdentifierScheme": "ORCID",
                        "schemeURI": "https://orcid.org"})
        if ids:
            entry["nameIdentifier"] = ids
        entry["affiliation"] = [{"affiliationName": a} for a in _dedup_affiliations(affs)]

        twin = next((o for o in out if _one_person(o, entry)), None)
        if twin is None:
            out.append(entry)
            continue
        merged = [a["affiliationName"] for a in twin["affiliation"]] + [a["affiliationName"] for a in entry["affiliation"]]
        twin["affiliation"] = [{"affiliationName": a} for a in _dedup_affiliations(merged)]
        have = {i["nameIdentifierValue"] for i in twin.get("nameIdentifier") or []}
        extra = [i for i in ids if i["nameIdentifierValue"] not in have]
        if extra:
            twin["nameIdentifier"] = (twin.get("nameIdentifier") or []) + extra
    return out


# ---------------------------------------------------------------------------
# Keywords
# ---------------------------------------------------------------------------


# sentence periods after a word ("Numerical model.", "Classification.."), not
# the dot of an abbreviation ("U.S.", "Spp.")
_TRAILING_DOTS_RE = re.compile(r"(?<=[^\W\d_]{4})\.+$")


def clean_keywords(keywords) -> list[str]:
    """Split lumped keyword strings ("OCT; fundus, retina"), drop junk and
    placeholders, and drop repeats (case and spacing aside). Order is kept."""
    if isinstance(keywords, str):
        keywords = [keywords]
    out, seen = [], set()
    for kw in keywords or []:
        if not isinstance(kw, str):
            continue
        for part in split_subject(clean_text(kw)):
            if is_placeholder(part):
                continue
            c = SUBJECT_CLEANER.clean(_TRAILING_DOTS_RE.sub("", part))
            if not c:
                continue
            k = subject_key(c)
            if k in seen:
                continue
            seen.add(k)
            out.append(c)
    return out


# ---------------------------------------------------------------------------
# Across a whole export
# ---------------------------------------------------------------------------


def _pick_spelling(counts: Counter) -> str:
    """The spelling to keep for one group of variants: the most common; among
    equals one that is not all capitals or all lowercase, then the one with the
    least punctuation ("Deep Learning" over "Deep-Learning")."""
    def rank(s):
        mixed = not (s.isupper() or s.islower())
        punct = sum(1 for ch in s if not (ch.isalnum() or ch.isspace()))
        return (counts[s], mixed, -punct, -len(s), s)
    return max(counts, key=rank)


def harmonize_corpus(dataset_descriptions: list[dict]) -> int:
    """Give values that differ only in case, accents, spacing or punctuation one
    spelling across all records (``IRCCS ISTITUTO AUXOLOGICO ITALIANO`` and
    ``IRCCS Istituto Auxologico Italiano``). Works in place on AI-READI
    ``dataset_description`` dicts: affiliation names and subject values.
    Returns the number of values changed."""
    groups: dict[tuple, Counter] = defaultdict(Counter)

    def affs(dd):
        for c in dd.get("creator") or []:
            for a in c.get("affiliation") or []:
                if isinstance(a, dict) and isinstance(a.get("affiliationName"), str):
                    yield a, "affiliationName", "aff"

    def subs(dd):
        for s in dd.get("subject") or []:
            if isinstance(s, dict) and isinstance(s.get("subjectValue"), str):
                yield s, "subjectValue", "subj"

    for dd in dataset_descriptions:
        for gen in (affs, subs):
            for obj, key, kind in gen(dd):
                groups[(kind, fold_key(obj[key]))][obj[key]] += 1
    choice = {g: _pick_spelling(c) for g, c in groups.items() if len(c) > 1}
    changed = 0
    for dd in dataset_descriptions:
        for gen in (affs, subs):
            for obj, key, kind in gen(dd):
                new = choice.get((kind, fold_key(obj[key])))
                if new and new != obj[key]:
                    obj[key] = new
                    changed += 1
        # two values that became one spelling are now repeats
        for c in dd.get("creator") or []:
            if c.get("affiliation"):
                c["affiliation"] = _unique(c["affiliation"], "affiliationName")
        if dd.get("subject"):
            dd["subject"] = _unique(dd["subject"], "subjectValue")
    return changed


def _unique(items: list, key: str) -> list:
    out, seen = [], set()
    for it in items:
        k = it.get(key) if isinstance(it, dict) else it
        if k in seen:
            continue
        seen.add(k)
        out.append(it)
    return out
