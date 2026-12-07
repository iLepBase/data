# Taxonomic name reconciliation

Reconcile Lepidoptera source names with NCBI, GBIF and iNaturalist. Resolve explicit synonyms, retain name provenance, and separate confirmed assignments from review candidates.

## Inputs and outputs

Input: source species lists or workbooks. Output: standardized taxonomy and review tables.

## Usage

Run from the repository root. Review file paths and required dependencies before executing a data-processing job. Inspect the command-line interface first:

```bash
python script/taxonomy/clean_species.py --help
```

For a release reconciliation, use a new output prefix and cache, and compare all three sources:

```powershell
python script/taxonomy/clean_species.py --input-file data/taxo/lep_taxo_20260518.tsv --output-prefix outputs/taxonomy-review/lep --cache-db outputs/taxonomy-review/cache.sqlite --overwrite-existing --cross-validate
```

Create the output/cache directory first. The command writes new files; it does not update the input table or the live database. A complete release reconciliation makes many external requests. The small validated example is under `outputs/taxonomy-synonym-20261201/`.

## Name resolution policy

1. Prefer a unique exact scientific-name or explicit synonym match in **NCBI Taxonomy**, restricted to Lepidoptera. Search the all-names index, then verify the returned primary name and structured `OtherNames` entries. Retain the provider's name-relation labels. Common names, misapplied names and arbitrary search hits are not accepted as synonyms.
2. If NCBI does not resolve the name, query **GBIF's v1 backbone match API** with Animalia/Lepidoptera context. Require an exact match, confidence at least 95 and no exact alternative leading to a different accepted taxon. Fuzzy alternatives in a verbose response do not invalidate a unique exact match. Follow explicit `acceptedKey`/`acceptedUsageKey` links and require the terminal record to be accepted and within Lepidoptera. Missing links, cycles and chains longer than 20 links require review.
3. If neither source resolves the name, accept only a unique exact active **iNaturalist** species/subspecies result with a verified Lepidoptera lineage. iNaturalist is a fallback/validation source; this script does not infer synonymy from autocomplete similarity.
4. Ignore authorship and recognized infraspecific rank markers only for the lookup. Preserve the original input. A subspecies is accepted only when its complete name or explicit synonym resolves; record its rank and accepted name/ID and use its provider's species parent for the species-centered entry. Do not silently reduce an unmatched trinomial to a binomial.
5. Spelling similarity generates review candidates only. It never establishes synonymy or a confirmed species assignment. Provisional names (`sp.`, `cf.`, `aff.`, etc.) and qualified usages (`sensu`, `auct.`, etc.) remain unresolved. Periods in author abbreviations do not by themselves cause exclusion.

NCBI's current name is the preferred operational backbone name, not a claim to independently adjudicate nomenclature. Without `--cross-validate`, successful matching stops at the first source. With it, all three sources are queried. Different resolved species/accepted names are marked `conflict`; the preferred proposal remains visible in the audit but is excluded from the confirmed species output. An ambiguous NCBI result with a lower-priority proposal also requires review. Failed validation requests are recorded as `validation_incomplete`, not as agreement. A source with no matching name is recorded as such and is not, by itself, a disagreement.

This resolves name variants supported by the queried providers. It cannot guarantee coverage of every historical usage, misidentification, taxonomic split or lump. A basionym is stored where available and is not treated as a complete synonym list.

## Outputs and provenance

The legacy columns remain, including `origin Species`, `species`, `sid`, `source`, `source link`, `basionym` and `note`. Added fields are:

| Field | Meaning |
| --- | --- |
| `resolution_status` | `resolved`, `genus_only`, `ambiguous`, `unresolved`, `conflict`, `validation_incomplete` or `existing_assignment_conflict`. |
| `match_type` | `exact` or `synonym` for confirmed provider matches. |
| `matched_name`, `matched_rank`, `matched_id` | Provider name usage/rank/ID matched by the input. |
| `accepted_name`, `accepted_id` | Current/accepted provider taxon, including subspecies where applicable. `species`/`sid` identify the species parent for aggregation. IDs must always be interpreted with `source`. |
| `synonyms` | JSON array of explicit provider name relations; NCBI entries retain their original relation labels, and a GBIF matched synonym records its accepted target. This is not a complete global synonym catalogue. |
| `name_evidence` | JSON array recording source mappings, cross-validation results or unresolved candidate responses. |
| `resolved_at` | UTC decision timestamp for this run, **not** the original retrieval date of a cached response. |

`*.name_audit.tsv` retains every processed original name, including unresolved names. `*.clean.sp.csv` contains confirmed species assignments. `*.clean.genus.csv` contains genus-only results with unresolved species status. `*.review.*.csv` preserves review status and keeps proposed names/links in separate recommendation columns. Candidates are never automatically promoted to confirmed results. The legacy `*.drop.dot.csv` filename is retained for provisional names; it no longer means that every name containing a period was dropped.

`*.run.json` records source priority, settings, input/script SHA-256 hashes and counts. Keep it together with the SQLite HTTP-response cache, which records each response's cache creation time, and the final manual-review decisions. A fresh cache is required to obtain a new retrieval snapshot. Reusing a cache reproduces the stored responses rather than rechecking current taxonomy.

Use `--overwrite-existing` to reconcile a prefilled table, including clearing outdated assignments when unresolved. Without it, incompatible pre-existing species/source assignments are marked for review. `--skip-filled` deliberately skips rechecking filled records and should not be used to certify a new release.

## Downstream integration

`script/integration/lep_taxo_to_species_json.py` can read the audit TSV. It excludes explicit non-resolved statuses and writes `original_names` and complete `name_mappings` into each species document. Records from old tables without the new status remain supported but their mapping is labelled `legacy_unverified`; exporting them does not certify synonym resolution.

The SRA integrator uses explicit original/current names and stored synonym relations. Conflicting aliases are removed from its lookup. It retains each record's `Organism Name` and no longer guesses a match by dropping a third name component. Genome records retain the input organism name in `original_name`. Distribution and hostplant taxonomy loaders also exclude explicitly unresolved/conflicting new assignments. Other data-specific integration paths have their own matching rules and must be checked during a release rebuild. Existing server importers/UI may not expose the new JSON fields automatically; the audit and species JSON provide the provenance artifacts independently of deployment.

## Validation

```powershell
python -m unittest discover -s script/taxonomy -p test_name_resolution.py
```

Tests cover explicit synonyms, homonymous targets, non-Lepidoptera exclusion, GBIF accepted-name chains and cycles, infraspecific parents, spelling candidates, source disagreement, original-name retention and prevention of candidate promotion.

Provider documentation: [NCBI Taxonomy overview](https://www.ncbi.nlm.nih.gov/datasets/docs/v2/data-processing/taxonomy-processing/taxonomy/), [NCBI taxonomy names](https://www.ncbi.nlm.nih.gov/datasets/docs/v2/reference-docs/data-reports/taxonomy-names/), [GBIF species API](https://techdocs.gbif.org/en/openapi/v1/species), [GBIF match model](https://gbif.github.io/gbif-api/apidocs/org/gbif/api/model/checklistbank/NameUsageMatch.html).

## Script inventory

| Script | Interface / role |
| --- | --- |
| `0.species_name_clean.R` | R processing script; inspect input paths and package imports before execution. |
| `clean_species.py` | CLI options: `--input-file`, `--input-xlsx`, `--sheet-name`, `--output-prefix`, `--cache-db`, `--limit`, `--overwrite-existing`, `--skip-filled`, `--progress-every`, `--workers`, `--fuzzy-max-dist`, `--cross-validate` |

## Reproducibility

Original defaults may refer to project-specific files or absolute server paths. Supply explicit input/output paths where supported. These are processing utilities, not a bundled copy of every upstream dataset. Live API results can differ between retrieval dates. Retain source accessions and manual-review decisions for each release.
