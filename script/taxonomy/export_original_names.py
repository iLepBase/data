"""Build the website's original-name lookup from the published reconciliation TSV."""
import argparse
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def build_mapping(path):
    names = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        if not {"origin Species", "species"}.issubset(reader.fieldnames or []):
            raise ValueError("Expected origin Species and species columns")
        for row in reader:
            if row.get("resolution_status") and row["resolution_status"] != "resolved":
                continue
            original, current = row["origin Species"].strip(), row["species"].strip()
            if not current and row.get("note") == "genus_fallback":
                current = original  # Preserve the input label without asserting a species-level match.
            if not original or not current:
                continue
            values = names.setdefault(current, [])
            if original not in values:
                values.append(original)
    return names


def build_authorities(path):
    records = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle, delimiter="\t"):
            if row.get("resolution_status") and row["resolution_status"] != "resolved":
                continue
            current, original, authority = (row.get(key, "").strip() for key in ["species", "origin Species", "authority"])
            if current and original and authority:
                values = records.setdefault(current, {}).setdefault(original, [])
                if authority not in values:
                    values.append(authority)
    # Conflicting recorded authorships remain unset rather than choosing one arbitrarily.
    return {current: {name: values[0] for name, values in names.items() if len(values) == 1} for current, names in records.items()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "data/taxo/lep_taxo_20260518.tsv")
    parser.add_argument("--output", type=Path, default=ROOT / "frontend/src/lib/data/original-taxonomy-names.json")
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(build_mapping(args.input), ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    args.output.with_name("original-taxonomy-authors.json").write_text(json.dumps(build_authorities(args.input), ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
