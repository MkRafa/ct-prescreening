"""RxNorm ingredient normalization for medication matching.

The matcher's job is to decide whether a drug in a patient's medication list is
the same substance as a row in a protocol's eligible-medication appendix. Doing
that on the strings alone is fragile: protocols write `Tralokinumab-ldrm` while a
note writes `tralokinumab (Adbry)`, and `Xeljanz XR` and `tofacitinib` share no
tokens at all.

RxNorm (NIH, free, public) resolves both sides to an **ingredient** concept, so
comparison happens on a stable identifier instead of on spelling:

    dupilumab            -> rxcui 1876376  ┐
    Dupixent             -> rxcui 1876402  ┘ both ingredient 1876376
    Xeljanz XR           -> (clean) Xeljanz -> ingredient 1357536 tofacitinib
    tralokinumab-ldrm    -> PIN 2589374    -> ingredient 2589225 tralokinumab

Three properties this module is built around:

- **Cached to disk.** Screening runs thousands of comparisons a week; the network
  is hit once per distinct drug name, ever. The cache also makes runs
  reproducible, which matters more here than the latency saving.
- **Never raises.** A network failure returns None and the caller falls back to
  string matching. An eligibility pipeline must not stop because NIH is down.
- **Identity only, not route.** An ingredient concept carries no route, and the
  notes state route in plain language ("ointment topical", "subcutaneous
  injection"), so route inference stays text-based in `medications.py`. RxNorm
  answers *which substance*; the text answers *how it is given*.

Only drug names are sent to RxNorm -- never patient identifiers.
"""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import config

BASE = "https://rxnav.nlm.nih.gov/REST"
TIMEOUT = 8.0

# approximateTerm returns scored candidates; below this the match is noise.
MIN_APPROXIMATE_SCORE = 10.0

_CACHE_PATH = config.DATA_DIR / "rxnorm_cache.json"
_lock = threading.Lock()
_cache: dict[str, dict | None] | None = None
_offline = False  # set once a lookup fails, to stop retrying on every drug


@dataclass(frozen=True)
class Ingredient:
    rxcui: str
    name: str
    matched_via: str  # "exact" or "approximate"


# --- name cleaning -----------------------------------------------------------

_DOSE = re.compile(
    r"\b\d+(\.\d+)?\s*(mg|mcg|g|ml|l|%|units?|iu)\b|\b\d+\s*-\s*\d+(\.\d+)?\b|\d+(\.\d+)?\s*%",
    re.I,
)
_FORM_WORDS = re.compile(
    r"\b(oral|topical|injection|injectable|subcutaneous|subcut|intravenous|iv|im|"
    r"intralesional|tablet|tablets|tabs|capsule|capsules|caps|cream|ointment|gel|"
    r"lotion|foam|solution|soln|emulsion|emul|suspension|susp|drops?|spray|"
    r"ophthalmic|nasal|patch|powder|pwdr|syringe|pen|vial|infusion|shampoo|"
    r"loading|dose|maintenance|weekly|daily|nightly)\b",
    re.I,
)
# Modified-release suffixes are part of a pack name, not the ingredient.
_RELEASE = re.compile(r"\b(xr|er|sr|xl|cr|dr|la|odt)\b", re.I)
_FREQ = re.compile(r"\b(qd|bid|tid|qid|qhs|qpm|qam|prn|q\d+w|q\d+h|otc)\b", re.I)


def clean_name(text: str) -> str:
    """Reduce a free-text medication string to something RxNorm can resolve.

    'dupilumab (Dupixent) 300 mg/2 mL subcutaneous injection (Q2W)' -> 'dupilumab'
    'tacrolimus 0.1 % ointment topical'                             -> 'tacrolimus'
    'Xeljanz XR'                                                    -> 'Xeljanz'
    """
    # Text before the first parenthesis is normally the substance itself; the
    # parenthetical is usually a brand name, handled as a separate candidate.
    head = re.split(r"[(\[]", text, maxsplit=1)[0]
    head = _DOSE.sub(" ", head)
    head = _FREQ.sub(" ", head)
    head = _FORM_WORDS.sub(" ", head)
    head = _RELEASE.sub(" ", head)
    head = re.sub(r"[^A-Za-z\- ]+", " ", head)
    return re.sub(r"\s{2,}", " ", head).strip(" -")


def candidates(text: str) -> list[str]:
    """Lookup candidates for one medication string, best first.

    A note writes 'dupilumab (Dupixent) 300 mg', so both the leading substance and
    the bracketed brand are worth trying; either resolves to the same ingredient.
    """
    out = [clean_name(text)]
    for bracketed in re.findall(r"[(\[]([^)\]]+)[)\]]", text):
        cleaned = clean_name(bracketed)
        if cleaned and cleaned.lower() not in {c.lower() for c in out}:
            out.append(cleaned)
    return [c for c in out if len(c) > 2]


# --- cache -------------------------------------------------------------------


def _load_cache() -> dict[str, dict | None]:
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(_CACHE_PATH.read_text())
        except (OSError, json.JSONDecodeError):
            _cache = {}
    return _cache


def _save_cache() -> None:
    if _cache is None:
        return
    _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    _CACHE_PATH.write_text(json.dumps(_cache, indent=2, sort_keys=True) + "\n")


def cache_stats() -> dict[str, int]:
    cache = _load_cache()
    return {
        "entries": len(cache),
        "resolved": sum(1 for v in cache.values() if v),
        "unresolved": sum(1 for v in cache.values() if not v),
    }


# --- RxNorm calls ------------------------------------------------------------


def _get(path: str, **params: str) -> dict | None:
    """One GET against RxNav. Returns None on any failure -- never raises."""
    global _offline
    if _offline:
        return None
    url = f"{BASE}/{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as response:
            return json.loads(response.read().decode())
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        _offline = True  # one failure is enough; don't stall every later lookup
        return None


def _ingredient_of(rxcui: str) -> tuple[str, str] | None:
    """Resolve any RxCUI to its base ingredient (TTY=IN)."""
    data = _get(f"rxcui/{rxcui}/related.json", tty="IN")
    if not data:
        return None
    groups = (data.get("relatedGroup") or {}).get("conceptGroup") or []
    for group in groups:
        for concept in group.get("conceptProperties") or []:
            if concept.get("tty") == "IN":
                return concept["rxcui"], concept["name"]
    return None


def _lookup(name: str) -> dict | None:
    """Exact match first, then approximate. Returns a cacheable dict or None."""
    exact = _get("rxcui.json", name=name)
    if exact is None:
        return None  # network failure, distinct from "no such drug"
    ids = (exact.get("idGroup") or {}).get("rxnormId") or []
    if ids:
        resolved = _ingredient_of(ids[0])
        if resolved:
            return {"rxcui": resolved[0], "name": resolved[1], "matched_via": "exact"}

    approx = _get("approximateTerm.json", term=name, maxEntries="4")
    if not approx:
        return None
    for candidate in (approx.get("approximateGroup") or {}).get("candidate") or []:
        try:
            score = float(candidate.get("score", 0))
        except (TypeError, ValueError):
            continue
        if score < MIN_APPROXIMATE_SCORE or not candidate.get("rxcui"):
            continue
        resolved = _ingredient_of(candidate["rxcui"])
        if resolved:
            return {
                "rxcui": resolved[0],
                "name": resolved[1],
                "matched_via": "approximate",
            }
    return {}  # looked up successfully, genuinely no ingredient -- cache the miss


def ingredient(text: str) -> Ingredient | None:
    """Ingredient for a free-text medication string, or None if unresolvable."""
    for candidate in candidates(text):
        key = candidate.lower()
        cache = _load_cache()

        with _lock:
            if key in cache:
                hit = cache[key]
                if hit:
                    return Ingredient(hit["rxcui"], hit["name"], hit["matched_via"])
                continue  # cached miss; try the next candidate

        found = _lookup(candidate)
        if found is None:
            return None  # offline: don't poison the cache with a network failure

        with _lock:
            cache[key] = found or None
            _save_cache()

        if found:
            return Ingredient(found["rxcui"], found["name"], found["matched_via"])
    return None


def warm(texts: list[str]) -> dict[str, int]:
    """Pre-resolve a batch of names so screening runs hit cache only.

    Run this after extracting a trial's medication table -- it means the hot path
    never depends on RxNav being reachable.
    """
    resolved = unresolved = 0
    for text in texts:
        if ingredient(text):
            resolved += 1
        else:
            unresolved += 1
    return {"resolved": resolved, "unresolved": unresolved, "offline": _offline}


def is_offline() -> bool:
    return _offline
