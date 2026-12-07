#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "httpx>=0.27.0",
#   "beautifulsoup4>=4.12.0",
# ]
# ///

from __future__ import annotations

import argparse
import csv
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import httpx
from bs4 import BeautifulSoup


UNRESOLVED_TAG = "[Unresolved: Possible nomen nudum or typo]"


def s(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def normalize_name(name: str) -> str:
    return " ".join(s(name).split()).lower()


@dataclass
class Candidate:
    name: str
    source: str
    link: str
    candidate_id: str = ""
    rank: str = ""


@dataclass
class ChainDecision:
    should_stop: bool = False
    reason: str = ""
    source: str = ""
    link: str = ""


class GhostNameResolver:
    def __init__(self, timeout_sec: float = 20.0, max_attempts: int = 3) -> None:
        self.client = httpx.Client(timeout=timeout_sec)
        self.max_attempts = max_attempts
        self.cache_lock = threading.Lock()
        self.json_cache: dict[str, dict[str, Any]] = {}
        self.text_cache: dict[str, str] = {}

    def close(self) -> None:
        self.client.close()

    def _get_json(self, url: str) -> dict[str, Any]:
        with self.cache_lock:
            cached = self.json_cache.get(url)
        if cached is not None:
            return cached

        payload: dict[str, Any] = {}
        for attempt in range(1, self.max_attempts + 1):
            try:
                resp = self.client.get(url)
                resp.raise_for_status()
                payload = resp.json()
                break
            except Exception:  # noqa: BLE001
                if attempt == self.max_attempts:
                    return {}
                time.sleep(0.3 * attempt)

        with self.cache_lock:
            self.json_cache[url] = payload
        return payload

    def _get_text(self, url: str) -> str:
        with self.cache_lock:
            cached = self.text_cache.get(url)
        if cached is not None:
            return cached

        text = ""
        for attempt in range(1, self.max_attempts + 1):
            try:
                resp = self.client.get(url)
                resp.raise_for_status()
                text = resp.text
                break
            except Exception:  # noqa: BLE001
                if attempt == self.max_attempts:
                    return ""
                time.sleep(0.3 * attempt)

        with self.cache_lock:
            self.text_cache[url] = text
        return text

    @staticmethod
    def gnr_url(name: str) -> str:
        return f"https://verifier.globalnames.org/api/v1/verifications/{quote_plus(name)}"

    @staticmethod
    def bold_url(name: str) -> str:
        return "https://portal.boldsystems.org/api/counts?query=" + quote_plus(f"tax:species:{name}")

    @staticmethod
    def lepindex_url(epithet: str) -> str:
        return (
            "https://www.nhm.ac.uk/our-science/data/lepindex/search/list"
            f"?indexed_from=1&page_no=1&page_size=30&search_type=equals&snoc={quote_plus(epithet)}"
        )

    def gnr_lookup(self, name: str) -> dict[str, str]:
        payload = self._get_json(self.gnr_url(name))
        first = ((payload.get("names") or [{}])[0]) if isinstance(payload, dict) else {}
        best = first.get("bestResult") if isinstance(first, dict) else {}
        best = best if isinstance(best, dict) else {}
        return {
            "match_type": s(first.get("matchType")).upper(),
            "canonical": s(best.get("currentCanonicalSimple")) or s(best.get("matchedCanonicalSimple")),
            "classification_path": s(best.get("classificationPath")),
        }

    def bold_count(self, name: str) -> int:
        payload = self._get_json(self.bold_url(name))
        try:
            return int(payload.get("records", 0) or 0)
        except Exception:  # noqa: BLE001
            return 0

    def lepindex_lookup(self, epithet: str) -> dict[str, Any]:
        url = self.lepindex_url(epithet)
        html = self._get_text(url)
        if not html:
            return {"records": 0, "genera": set(), "families": set(), "url": url}

        text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
        m = re.search(r"Records\s+\d+\s*-\s*\d+\s+of\s+(\d+)", text, flags=re.IGNORECASE)
        records = int(m.group(1)) if m else 0

        soup = BeautifulSoup(html, "html.parser")
        genera: set[str] = set()
        families: set[str] = set()
        data_table = soup.find("table", class_=lambda c: c and "dataTable_ms" in c)
        if data_table:
            for tr in data_table.find_all("tr"):
                tds = tr.find_all("td")
                if len(tds) < 6:
                    continue
                genus = s(tds[3].get_text(" ", strip=True)).upper()
                family = s(tds[5].get_text(" ", strip=True))
                if genus:
                    genera.add(genus)
                if family:
                    families.add(family)

        return {"records": records, "genera": genera, "families": families, "url": url}

    def decide(self, origin_name: str) -> ChainDecision:
        origin_name = s(origin_name)
        tokens = origin_name.split()
        if len(tokens) < 2:
            return ChainDecision()

        query_genus = normalize_name(tokens[0]).upper()
        epithet = tokens[-1]

        gnr = self.gnr_lookup(origin_name)
        gnr_mt = s(gnr.get("match_type")).upper()
        gnr_canonical = s(gnr.get("canonical"))
        gnr_path = normalize_name(s(gnr.get("classification_path")))
        gnr_is_species = len(gnr_canonical.split()) >= 2
        gnr_in_lepi = "lepidoptera" in gnr_path
        gnr_strict_ok = gnr_mt == "EXACT" and gnr_is_species and gnr_in_lepi
        if gnr_strict_ok:
            return ChainDecision()

        fuzzy_like = gnr_mt in {
            "NOMATCH",
            "FUZZY",
            "PARTIALEXACT",
            "PARTIALFUZZY",
            "PARTIALNOMATCH",
        } or (not gnr_is_species)
        if not fuzzy_like:
            return ChainDecision()

        bold_records = self.bold_count(origin_name)
        if bold_records > 0:
            return ChainDecision()

        lep = self.lepindex_lookup(epithet)
        records = int(lep.get("records", 0) or 0)
        genera = {normalize_name(x).upper() for x in lep.get("genera", set()) if s(x)}
        families = {s(x) for x in lep.get("families", set()) if s(x)}
        if records <= 0 or not genera:
            return ChainDecision()

        same_genus_found = query_genus in genera
        cross_family = len(families) >= 2
        if same_genus_found:
            return ChainDecision()

        detail = "LepIndex returned records with the same specific epithet in a different genus"
        if cross_family:
            detail += " and across multiple families"
        reason = (
            "GNR fuzzy and partial matches returned no usable Lepidoptera species. "
            "BOLD returned no records. "
            f"{detail}. The lookup was stopped and the name flagged for review."
        )
        return ChainDecision(
            should_stop=True,
            reason=reason,
            source="GNR->BOLD->LepIndex",
            link=";".join(
                [
                    self.gnr_url(origin_name),
                    self.bold_url(origin_name),
                    s(lep.get("url")),
                ]
            ),
        )


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def write_csv(path: Path, rows: list[dict[str, str]], fieldnames: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Excel on Windows often needs UTF-8 BOM to avoid garbled Chinese text.
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fieldnames})


def source_from_stage(stage: str) -> str:
    stage = s(stage)
    if stage.startswith("gbif_subfamily_backfill"):
        return "GBIF/NCBI"
    if stage.startswith("gbif"):
        return "GBIF"
    if stage.startswith("ncbi"):
        return "NCBI"
    return "Unknown"


def format_source(source: str) -> str:
    source_raw = s(source)
    if source_raw == "GNR->BOLD->LepIndex":
        return source_raw
    source = source_raw.upper()
    if source == "GBIF":
        return "GBIF"
    if source == "NCBI":
        return "NCBI"
    return "Unknown"


def reason_to_zh(reason: str) -> str:
    reason = s(reason)
    if reason.startswith("ambiguous_gbif_match"):
        if "HIGHERRANK" in reason:
            return "GBIF matched a higher rank without identifying a species."
        if "FUZZY" in reason:
            return "GBIF returned a fuzzy match, possibly due to a spelling difference."
        return "GBIF returned multiple or conflicting matches."
    if reason == "ambiguous_genus_when_backfilling_subfamily":
        return "NCBI returned multiple genus homonyms during the subfamily lookup."
    if reason == "ambiguous_genus_candidates":
        return "NCBI returned multiple genus candidates, so automatic selection was inconclusive."
    if reason.startswith("exception:"):
        return "The lookup failed and requires manual review."
    return f"Automatic resolution was inconclusive ({reason})."


def parse_recommended_name(rec: str) -> str:
    rec = s(rec)
    if not rec:
        return ""
    parts = rec.split("|")
    if len(parts) >= 2:
        return s(parts[1])
    return rec


def parse_recommended_id(rec: str) -> str:
    rec = s(rec)
    if not rec:
        return ""
    parts = rec.split("|")
    if len(parts) >= 1:
        return s(parts[0])
    return ""


def gbif_link(gbif_id: str) -> str:
    gbif_id = s(gbif_id)
    if not gbif_id:
        return ""
    return f"https://www.gbif.org/species/{gbif_id}"


def ncbi_link(taxid: str) -> str:
    taxid = s(taxid)
    if not taxid:
        return ""
    return f"https://www.ncbi.nlm.nih.gov/Taxonomy/Browser/wwwtax.cgi?id={taxid}"


def is_too_broad_name(name: str) -> bool:
    broad = {
        "animalia",
        "arthropoda",
        "insecta",
        "lepidoptera",
        "eukaryota",
        "metazoa",
        "viridiplantae",
        "chordata",
    }
    return normalize_name(name) in broad


def parse_candidates(candidates_json: str) -> list[Candidate]:
    text = s(candidates_json)
    if not text:
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []

    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []

    candidates: list[Candidate] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        rank = s(item.get("rank")).upper()
        source = "GBIF" if any(k in item for k in ["usageKey", "speciesKey", "nubKey"]) else "NCBI"
        candidate_id = ""
        link = ""
        if source == "GBIF":
            gbif_id = s(item.get("usageKey")) or s(item.get("speciesKey")) or s(item.get("key"))
            candidate_id = gbif_id
            link = gbif_link(gbif_id)
        else:
            taxid = s(item.get("taxid")) or s(item.get("TaxId"))
            candidate_id = taxid
            link = ncbi_link(taxid)
            # NCBI can return genus homonyms across kingdoms. Exclude records known to fall outside Lepidoptera.
            lineage = item.get("lineage") or []
            order_names = [
                s(n.get("scientific_name"))
                for n in lineage
                if isinstance(n, dict) and s(n.get("rank")).lower() == "order"
            ]
            if order_names and all(normalize_name(x) != "lepidoptera" for x in order_names):
                continue

        name = (
            s(item.get("scientificName"))
            or s(item.get("scientific_name"))
            or s(item.get("canonicalName"))
            or s(item.get("species"))
        )
        if rank in {"KINGDOM", "PHYLUM", "CLASS", "ORDER", "CLADE"}:
            # Discard higher-rank candidates that are unlikely to help identify the species.
            continue
        if name:
            candidates.append(
                Candidate(
                    name=name,
                    source=source,
                    link=link,
                    candidate_id=candidate_id,
                    rank=rank,
                )
            )
    return candidates


def extract_gbif_metrics(group: list[dict[str, str]]) -> tuple[str, str, str, str]:
    confidences: set[str] = set()
    match_types: set[str] = set()
    statuses: set[str] = set()
    homonym_notes: set[str] = set()

    for row in group:
        stage = s(row.get("stage")).lower()
        if not stage.startswith("gbif"):
            continue
        text = s(row.get("candidates_json"))
        if not text:
            continue
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list):
            continue

        for item in data:
            if not isinstance(item, dict):
                continue
            if not any(k in item for k in ["usageKey", "speciesKey", "key"]):
                continue

            conf = item.get("confidence")
            if conf is not None and s(conf):
                confidences.add(s(conf))

            mt = s(item.get("matchType")).upper()
            if mt:
                match_types.add(mt)

            st = s(item.get("status")).upper()
            if st:
                statuses.add(st)

            note = s(item.get("note"))
            if "homonym" in note.lower():
                homonym_notes.add(note)

    confidence_text = " / ".join(sorted(confidences, key=lambda x: int(x) if x.isdigit() else x))
    match_type_text = " / ".join(sorted(match_types))
    status_text = " / ".join(sorted(statuses))

    if homonym_notes:
        homonym_text = "; ".join(sorted(homonym_notes))
    elif "SYNONYM" in statuses:
        homonym_text = "SYNONYM (no homonym indicated)"
    elif match_types:
        homonym_text = "No homonym indicated"
    else:
        homonym_text = ""

    return confidence_text, match_type_text, status_text, homonym_text


def parse_recommended_candidate(rec: str, stage: str, source_links: str) -> Candidate | None:
    rec = s(rec)
    if not rec:
        return None
    parts = rec.split("|")
    if len(parts) < 2:
        return None
    cand_id = s(parts[0])
    name = s(parts[1])
    if not name:
        return None

    stage = s(stage)
    source_links = s(source_links)
    source = "Unknown"
    link = ""

    if "ncbi" in stage.lower() or "ncbi" in source_links.lower():
        source = "NCBI"
        if cand_id.isdigit():
            link = ncbi_link(cand_id)
    elif "gbif" in stage.lower() or "gbif" in source_links.lower():
        source = "GBIF"
        if cand_id.isdigit():
            link = gbif_link(cand_id)
    else:
        if cand_id.isdigit():
            # Default to GBIF because most review records originate from gbif_species.
            source = "GBIF"
            link = gbif_link(cand_id)

    return Candidate(name=name, source=source, link=link, candidate_id=cand_id)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Generate a manual review list with the original and corrected names, source, link, "
            "GBIF match type, confidence, taxonomic status, homonym status, and reason for review."
        )
    )
    parser.add_argument(
        "--review-csv",
        default="/home/iLepbase/data/raw/hostplant/Lepidoptera.review.csv",
        help="Path to the input review.csv file",
    )
    parser.add_argument(
        "--output-csv",
        default="/home/iLepbase/data/raw/hostplant/人工校正清单_简化.csv",
        help="Path to the simplified review list",
    )
    parser.add_argument(
        "--max-candidates",
        type=int,
        default=5,
        help="Maximum number of candidates per original name (default: 5)",
    )
    parser.add_argument(
        "--only-multi-candidates",
        action="store_true",
        help="Include only original names with multiple candidates requiring a manual choice.",
    )
    parser.add_argument(
        "--disable-ghost-stop",
        action="store_true",
        help="Disable the GNR -> BOLD -> LepIndex check for potentially invalid names (enabled by default).",
    )
    parser.add_argument(
        "--chain-workers",
        type=int,
        default=6,
        help="Number of concurrent online lookups (default: 6).",
    )
    parser.add_argument(
        "--chain-progress-every",
        type=int,
        default=200,
        help="Report progress every N names during online lookups (default: 200).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    review_path = Path(args.review_csv)
    out_path = Path(args.output_csv)

    if not review_path.exists():
        raise FileNotFoundError(f"review file not found: {review_path}")

    rows = read_csv(review_path)
    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        name = s(row.get("origin Species"))
        if name:
            grouped[name].append(row)

    chain_decision_by_origin: dict[str, ChainDecision] = {}
    if not args.disable_ghost_stop:
        resolver = GhostNameResolver()
        try:
            origin_names = sorted(grouped.keys(), key=lambda x: x.lower())
            total_names = len(origin_names)
            workers = max(1, int(args.chain_workers))
            if workers == 1:
                for idx, origin_name in enumerate(origin_names, 1):
                    chain_decision_by_origin[origin_name] = resolver.decide(origin_name)
                    if args.chain_progress_every and (
                        idx % args.chain_progress_every == 0 or idx == total_names
                    ):
                        print(f"[chain] {idx}/{total_names}")
            else:
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="chain") as pool:
                    future_map = {
                        pool.submit(resolver.decide, origin_name): origin_name
                        for origin_name in origin_names
                    }
                    for idx, fut in enumerate(as_completed(future_map), 1):
                        origin_name = future_map[fut]
                        try:
                            chain_decision_by_origin[origin_name] = fut.result()
                        except Exception as exc:  # noqa: BLE001
                            chain_decision_by_origin[origin_name] = ChainDecision(
                                should_stop=False,
                                reason=f"chain_error:{type(exc).__name__}",
                            )
                        if args.chain_progress_every and (
                            idx % args.chain_progress_every == 0 or idx == total_names
                        ):
                            print(f"[chain] {idx}/{total_names}")
        finally:
            resolver.close()

    out_rows: list[dict[str, str]] = []
    total_candidates = 0
    unresolved_marked = 0

    for origin_name in sorted(grouped.keys(), key=lambda x: x.lower()):
        group = grouped[origin_name]
        reason_set = {reason_to_zh(s(r.get("reason"))) for r in group if s(r.get("reason"))}
        gbif_confidence, gbif_match_type, gbif_status, gbif_homonym = extract_gbif_metrics(group)

        chain_decision = chain_decision_by_origin.get(origin_name, ChainDecision())
        if chain_decision.should_stop:
            reason_text = "; ".join(sorted(reason_set))
            if reason_text:
                reason_text = f"{reason_text}; {chain_decision.reason}"
            else:
                reason_text = chain_decision.reason
            out_rows.append(
                {
                    "Original name": origin_name,
                    "Corrected name": UNRESOLVED_TAG,
                    "Source": format_source(chain_decision.source),
                    "Link": chain_decision.link or "(No detail link available)",
                    "GBIF match type": gbif_match_type,
                    "GBIF confidence": gbif_confidence,
                    "GBIF taxonomic status": gbif_status,
                    "GBIF homonym status": gbif_homonym,
                    "Reason for review": reason_text,
                }
            )
            total_candidates += 1
            unresolved_marked += 1
            continue

        recommended_names = {
            normalize_name(parse_recommended_name(s(r.get("recommended_candidate"))))
            for r in group
            if s(r.get("recommended_candidate"))
        }
        recommended_names = {x for x in recommended_names if x}
        recommended_ids = {
            parse_recommended_id(s(r.get("recommended_candidate")))
            for r in group
            if s(r.get("recommended_candidate"))
        }
        recommended_ids = {x for x in recommended_ids if x}

        candidates: list[Candidate] = []
        for r in group:
            candidates.extend(parse_candidates(s(r.get("candidates_json"))))

        # Add the recommended match if it is missing, with a clickable link when available.
        existing_keys = {(normalize_name(c.name), c.source, c.link, c.candidate_id) for c in candidates}
        for r in group:
            rec_obj = parse_recommended_candidate(
                s(r.get("recommended_candidate")),
                s(r.get("stage")),
                s(r.get("source_links")),
            )
            if rec_obj and not is_too_broad_name(rec_obj.name):
                key = (
                    normalize_name(rec_obj.name),
                    rec_obj.source,
                    rec_obj.link,
                    rec_obj.candidate_id,
                )
                if key not in existing_keys:
                    existing_keys.add(key)
                    candidates.append(rec_obj)

        # Remove duplicates while preserving order.
        seen = set()
        dedup_candidates: list[Candidate] = []
        for cand in candidates:
            key = (normalize_name(cand.name), cand.source, cand.link, cand.candidate_id)
            if key and key not in seen:
                seen.add(key)
                dedup_candidates.append(cand)

        # Use the recommended match when no candidates remain. Otherwise, leave the name for manual lookup.
        if not dedup_candidates:
            for r in group:
                rec_name = parse_recommended_name(s(r.get("recommended_candidate")))
                if rec_name and not is_too_broad_name(rec_name):
                    dedup_candidates.append(
                        Candidate(
                            name=rec_name,
                            source=source_from_stage(s(r.get("stage"))),
                            link=s(r.get("source_links")),
                            candidate_id=parse_recommended_id(s(r.get("recommended_candidate"))),
                        )
                    )
                    break
        if not dedup_candidates:
            genus_hint = origin_name.split()[0] if origin_name.split() else ""
            if genus_hint:
                dedup_candidates = [Candidate(name=f"{genus_hint} (genus-level candidate only)", source="Unknown", link="")]
            else:
                dedup_candidates = [Candidate(name="(No candidate; look up manually)", source="Unknown", link="")]

        # Put recommended candidates first.
        def candidate_sort_key(cand: Candidate) -> tuple[int, str]:
            is_rec = 1 if normalize_name(cand.name) in recommended_names else 0
            return (-is_rec, cand.name.lower())

        dedup_candidates = sorted(dedup_candidates, key=candidate_sort_key)[: max(1, args.max_candidates)]

        if args.only_multi_candidates and len(dedup_candidates) <= 1:
            continue

        reason_text = "; ".join(sorted(reason_set))

        for cand in dedup_candidates:
            is_recommended = False
            if cand.candidate_id and cand.candidate_id in recommended_ids:
                is_recommended = True
            elif normalize_name(cand.name) in recommended_names and not recommended_ids:
                is_recommended = True
            mark = "" if is_recommended else ""
            out_rows.append(
                {
                    "Original name": origin_name,
                    "Corrected name": f"{mark}{cand.name}",
                    "Source": format_source(cand.source),
                    "Link": cand.link or "(No detail link available)",
                    "GBIF match type": gbif_match_type,
                    "GBIF confidence": gbif_confidence,
                    "GBIF taxonomic status": gbif_status,
                    "GBIF homonym status": gbif_homonym,
                    "Reason for review": reason_text,
                }
            )
            total_candidates += 1

    write_csv(
        out_path,
        out_rows,
        fieldnames=[
            "Original name",
            "Corrected name",
            "Source",
            "Link",
            "GBIF match type",
            "GBIF confidence",
            "GBIF taxonomic status",
            "GBIF homonym status",
            "Reason for review",
        ],
    )

    print(f"[done] Input species requiring review: {len(grouped)}")
    print(f"[done] Candidate rows written: {total_candidates}")
    print(f"[done] Potentially invalid names flagged: {unresolved_marked}")
    print(f"[out] {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
