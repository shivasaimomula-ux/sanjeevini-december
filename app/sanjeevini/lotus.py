"""
LOTUS (via Wikidata SPARQL) plant -> compound occurrences.

This is the app-layer Stage-1 source. The repo's `pipeline.library --plant` only
knows hardcoded worked-example plants; the live LOTUS-by-taxon pull is orchestration
that belongs in the app. Mirrors the reference site's SPARQL (P703 found-in-taxon,
P662 PubChem CID, P235 InChIKey, P225 taxon name), ranked by distinct reference
count, deduped on the InChIKey connectivity block. Responses cached under WORKSPACE.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass

import requests

from . import config


@dataclass
class LotusCompound:
    name: str
    cid: int | None
    inchikey: str | None
    refs: int
    smiles: str | None = None  # from Wikidata P2017 (isomeric) / P233 (canonical)


def _cache_path(key: str):
    h = hashlib.sha256(key.encode()).hexdigest()[:16]
    return config.CACHE_DIR / "lotus" / f"{h}.json"


def _sparql(query: str, timeout: int = 45) -> dict:
    url = f"{config.LOTUS_SPARQL_ENDPOINT}?format=json&query={requests.utils.quote(query)}"
    headers = {
        "Accept": "application/sparql-results+json",
        "User-Agent": config.PUBCHEM_UA,
    }
    last = None
    for attempt in range(4):
        try:
            r = requests.get(url, headers=headers, timeout=timeout, verify=config.REQUESTS_VERIFY)
            if r.status_code == 200:
                return r.json()
            last = f"HTTP {r.status_code}"
        except Exception as e:  # noqa: BLE001
            last = str(e)
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"LOTUS SPARQL failed: {last}")


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _inchi_block(inchikey: str | None) -> str | None:
    if not inchikey:
        return None
    return inchikey.split("-")[0] if "-" in inchikey else inchikey


def occurrences(scientific: str, *, limit: int = 250, min_refs: int | None = None,
                use_cache: bool = True) -> list[LotusCompound]:
    """Compounds recorded in a taxon, ranked by distinct reference count.

    Keeps only compounds carrying a PubChem CID or an InChIKey (needed downstream),
    deduped on the InChIKey connectivity block. `min_refs` applies the occurrence-
    confidence filter (Hurdle 5) when set.
    """
    min_refs = config.MIN_OCCURRENCE_REFS if min_refs is None else min_refs
    ck = f"occ:{scientific.lower()}:{limit}"
    cp = _cache_path(ck)
    if use_cache and cp.exists():
        raw = json.loads(cp.read_text())
    else:
        # Pull the structure (isomeric/canonical SMILES) straight from Wikidata, where
        # LOTUS stores it — so the common case needs no PubChem call at all.
        ranked = f"""SELECT ?cLabel ?cid ?inchikey ?iso ?can (COUNT(DISTINCT ?ref) AS ?refs) WHERE {{
  ?taxon wdt:P225 "{_esc(scientific)}".
  ?c wdt:P703 ?taxon ; p:P703 ?stmt .
  ?stmt prov:wasDerivedFrom ?ref .
  OPTIONAL {{ ?c wdt:P662 ?cid. }}
  OPTIONAL {{ ?c wdt:P235 ?inchikey. }}
  OPTIONAL {{ ?c wdt:P2017 ?iso. }}
  OPTIONAL {{ ?c wdt:P233 ?can. }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
}} GROUP BY ?cLabel ?cid ?inchikey ?iso ?can ORDER BY DESC(?refs) LIMIT {limit}"""
        rows = _sparql(ranked).get("results", {}).get("bindings", [])
        if not rows:
            plain = f"""SELECT ?cLabel ?cid ?inchikey ?iso ?can WHERE {{
  ?taxon wdt:P225 "{_esc(scientific)}".
  ?c wdt:P703 ?taxon.
  OPTIONAL {{ ?c wdt:P662 ?cid. }}
  OPTIONAL {{ ?c wdt:P235 ?inchikey. }}
  OPTIONAL {{ ?c wdt:P2017 ?iso. }}
  OPTIONAL {{ ?c wdt:P233 ?can. }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
}} LIMIT {limit}"""
            rows = _sparql(plain).get("results", {}).get("bindings", [])
        raw = rows
        cp.write_text(json.dumps(raw))

    seen: set[str] = set()
    out: list[LotusCompound] = []
    for b in raw:
        name = (b.get("cLabel", {}) or {}).get("value", "").strip()
        cid = b.get("cid", {}).get("value") if b.get("cid") else None
        inchikey = b.get("inchikey", {}).get("value") if b.get("inchikey") else None
        smiles = ((b.get("iso", {}) or {}).get("value") or (b.get("can", {}) or {}).get("value")) or None
        refs = int(b.get("refs", {}).get("value", 0)) if b.get("refs") else 0
        if not name or (not cid and not inchikey):
            continue
        if name.startswith("Q") and name[1:].isdigit():
            continue  # unlabelled Wikidata item
        if refs < min_refs:
            continue
        key = _inchi_block(inchikey) or (f"cid:{cid}" if cid else f"nm:{name.lower()}")
        if key in seen:
            continue
        seen.add(key)
        out.append(LotusCompound(name=name, cid=int(cid) if cid else None, inchikey=inchikey,
                                 refs=refs, smiles=smiles))
    out.sort(key=lambda c: (-c.refs, c.name.lower()))
    return out


def as_dicts(cs: list[LotusCompound]) -> list[dict]:
    return [asdict(c) for c in cs]
