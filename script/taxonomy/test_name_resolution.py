"""Run offline: python -m unittest discover -s script/taxonomy -p test_name_resolution.py"""
import contextlib
import csv
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration"))
import clean_species as cleaner
import lep_taxo_to_species_json as exporter
import transcriptome_to_species_json as sra


XML = """<TaxaSet><Taxon><TaxId>7091</TaxId><ScientificName>Bombyx mori</ScientificName>
<Rank>species</Rank><OtherNames><Synonym>Phalaena mori</Synonym>
<GenbankCommonName>silkworm</GenbankCommonName><Name><ClassCDE>basionym</ClassCDE>
<DispName>Phalaena mori Linnaeus, 1758</DispName></Name></OtherNames>
<LineageEx><Taxon><TaxId>7088</TaxId><ScientificName>Lepidoptera</ScientificName><Rank>order</Rank></Taxon>
<Taxon><TaxId>7090</TaxId><ScientificName>Bombyx</ScientificName><Rank>genus</Rank></Taxon>
</LineageEx></Taxon></TaxaSet>"""


class NameResolutionTests(unittest.TestCase):
    def ncbi(self, xml=XML):
        http = Mock()
        http.get_json.return_value = {"esearchresult": {"idlist": ["7091"], "count": "1"}}
        http.get_text.return_value = xml
        return cleaner.NCBIClient(http)

    def gbif(self, records=None, **match_changes):
        match = {"usageKey": 1, "matchType": "EXACT", "confidence": 100,
                 "canonicalName": "Phalaena mori", "alternatives": []}
        match.update(match_changes)
        records = records or {
            1: {"key": 1, "canonicalName": "Phalaena mori", "taxonomicStatus": "SYNONYM", "acceptedKey": 2},
            2: {"key": 2, "canonicalName": "Bombyx mori", "species": "Bombyx mori",
                "speciesKey": 2, "order": "Lepidoptera", "rank": "SPECIES", "taxonomicStatus": "ACCEPTED"},
        }
        client = cleaner.GBIFClient(Mock())
        client.match = Mock(return_value=match)
        client.fetch_species = Mock(side_effect=lambda key: records[int(key)])
        return client

    def test_ncbi_explicit_synonym_and_authorship(self):
        client = self.ncbi()
        status, taxon, _, _ = client.resolve_species("Phalaena mori Linnaeus, 1758")
        self.assertEqual(status, "matched")
        self.assertEqual(taxon["match_type"], "synonym")
        self.assertEqual(taxon["scientific_name"], "Bombyx mori")
        self.assertNotIn("silkworm", [x["name"] for x in taxon["synonyms"]])
        self.assertIn("[All Names]", client.http.get_json.call_args.kwargs["params"]["term"])

    def test_common_name_and_wrong_order_not_accepted(self):
        self.assertNotEqual(self.ncbi().resolve_species("silkworm")[0], "matched")
        self.assertEqual(self.ncbi(XML.replace("Lepidoptera", "Diptera")).resolve_species("Bombyx mori")[0], "no_match")

    def test_fuzzy_candidate_is_not_an_accepted_name(self):
        self.assertEqual(self.ncbi().resolve_species("Bombyx morii", fuzzy_max_dist=2)[0], "ambiguous")
        self.assertFalse(cleaner.NCBIClient.species_name_match("Papilio machaon britannicus", "Papilio machaon")[0])

    def test_ncbi_multiple_alias_targets_remain_ambiguous(self):
        taxa = XML.replace("</TaxaSet>", XML.split("<TaxaSet>")[1].replace("7091", "9999"))
        self.assertEqual(self.ncbi(taxa).resolve_species("Phalaena mori")[0], "ambiguous")

    def test_gbif_follows_explicit_accepted_key(self):
        client = self.gbif()
        status, taxon, *_ = client.resolve_species("Phalaena mori")
        self.assertEqual(status, "matched")
        self.assertEqual(taxon["key"], 2)
        resolver = cleaner.TaxonomyResolver(Mock(), client, Mock())
        fill = resolver._build_from_gbif(taxon)
        self.assertEqual((fill["species"], fill["matched_id"], fill["accepted_id"]), ("Bombyx mori", "1", "2"))
        self.assertEqual(json.loads(fill["synonyms"])[0]["name"], "Phalaena mori")

    def test_gbif_ignores_fuzzy_alternatives_but_keeps_exact_ambiguity(self):
        fuzzy = {"usageKey": 9, "canonicalName": "Phalaena maia", "matchType": "FUZZY"}
        exact = {"usageKey": 9, "canonicalName": "Phalaena mori", "matchType": "EXACT", "order": "Lepidoptera"}
        self.assertEqual(self.gbif(alternatives=[fuzzy]).resolve_species("Phalaena mori")[0], "matched")
        self.assertEqual(self.gbif(alternatives=[exact]).resolve_species("Phalaena mori")[0], "ambiguous")

    def test_gbif_rejects_cycles_unaccepted_status_and_wrong_order(self):
        for records in [
            {1: {"key": 1, "canonicalName": "Phalaena mori", "synonym": True, "acceptedKey": 1}},
            {1: {"key": 1, "canonicalName": "Phalaena mori", "taxonomicStatus": "DOUBTFUL"}},
            {1: {"key": 1, "canonicalName": "Phalaena mori", "taxonomicStatus": "ACCEPTED", "order": "Diptera", "rank": "SPECIES"}},
        ]:
            self.assertEqual(self.gbif(records).resolve_species("Phalaena mori")[0], "ambiguous")
        self.assertEqual(self.gbif(confidence=80).resolve_species("Phalaena mori")[0], "ambiguous")
        self.assertEqual(self.gbif(matchType="FUZZY").resolve_species("Phalaena mori", 2)[0], "ambiguous")

    def test_subspecies_keeps_rank_and_maps_to_species_parent(self):
        xml = XML.replace("<TaxId>7091</TaxId>", "<TaxId>999</TaxId>", 1).replace(
            "<ScientificName>Bombyx mori</ScientificName>", "<ScientificName>Bombyx mori testensis</ScientificName>", 1
        ).replace("<Rank>species</Rank>", "<Rank>subspecies</Rank>", 1).replace(
            "</LineageEx>", "<Taxon><TaxId>7091</TaxId><ScientificName>Bombyx mori</ScientificName><Rank>species</Rank></Taxon></LineageEx>"
        )
        client = self.ncbi(xml)
        status, taxon, *_ = client.resolve_species("Bombyx mori subsp. testensis")
        self.assertEqual(status, "matched")
        fill = cleaner.TaxonomyResolver(client, Mock(), Mock())._build_from_ncbi_species(taxon)
        self.assertEqual((fill["species"], fill["sid"]), ("Bombyx mori", "7091"))
        self.assertEqual((fill["matched_rank"], fill["accepted_id"]), ("subspecies", "999"))

    def test_cross_source_conflict_is_quarantined(self):
        ncbi = self.ncbi()
        gbif = self.gbif()
        result = list(gbif.resolve_species("Phalaena mori"))
        result[1]["species"] = "Bombyx mandarina"
        result[1]["canonicalName"] = "Bombyx mandarina"
        gbif.resolve_species = Mock(return_value=tuple(result))
        inat = Mock()
        inat.resolve_species.return_value = ("no_match", None, [], "")
        fill = cleaner.TaxonomyResolver(ncbi, gbif, inat, cross_validate=True).resolve("Phalaena mori").fill
        self.assertEqual(fill["species"], "Bombyx mori")
        self.assertEqual(fill["resolution_status"], "conflict")
        self.assertIn("review_needed", fill["note"])
        self.assertEqual(len(json.loads(fill["name_evidence"])), 3)

    def test_provisional_names_do_not_block_author_or_rank_punctuation(self):
        for name in ["Bombyx sp.", "Bombyx cf. mori", "Bombyx mori sensu Smith"]:
            self.assertTrue(cleaner.has_dotted_species_marker(name))
        self.assertFalse(cleaner.has_dotted_species_marker("Bombyx mori L."))
        self.assertFalse(cleaner.has_dotted_species_marker("Bombyx mori subsp. testensis"))

    def test_existing_assignment_requires_reconciliation(self):
        row = {"species": "Old name", "source": "gbif"}
        fill = {"species": "Bombyx mori", "source": "ncbi", "resolution_status": "resolved"}
        self.assertEqual(cleaner.apply_fill(row, fill, False)["resolution_status"], "existing_assignment_conflict")
        self.assertEqual(cleaner.apply_fill(row, fill, True)["species"], "Bombyx mori")
        self.assertEqual(cleaner.apply_fill(row, cleaner.TaxonomyResolver.blank_fill(), True)["species"], "")

    def test_export_and_sra_preserve_names_without_unverified_truncation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "names.tsv"
            rows = [
                {"origin Species": "Phalaena mori", "species": "Bombyx mori", "resolution_status": "resolved",
                 "synonyms": json.dumps([{"name": "Sericaria mori"}])},
                {"origin Species": "Papilio test", "species": "Papilio machaon", "resolution_status": "ambiguous"},
            ]
            cleaner.write_csv(path, rows, list(rows[0]), delimiter="\t")
            groups, skipped = exporter.load_species_groups(path)
            self.assertEqual(skipped, 1)
            doc = exporter.build_species_document("Bombyx mori", groups["Bombyx mori"])
            self.assertEqual(doc["original_names"], ["Phalaena mori"])
            self.assertEqual(doc["name_mappings"][0]["synonyms"][0]["name"], "Sericaria mori")
            mapping = sra.load_taxo_species_map(path)
            self.assertEqual(mapping["Sericaria mori"], "Bombyx mori")
            self.assertNotIn("Papilio test", mapping)
            self.assertIsNone(sra.resolve_taxo_species("Bombyx mori unverified", mapping))
            record = sra.build_transcriptome_record({"Organism Name": "Phalaena mori"}, ["Organism Name"])
            self.assertEqual(record["Organism Name"], "Phalaena mori")

    def test_cli_never_promotes_recommended_candidates(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "input.tsv"
            source.write_text("origin Species\nPapilio unknown\n", encoding="utf-8")
            result = cleaner.Resolution(
                fill={**cleaner.TaxonomyResolver.blank_fill(), "resolution_status": "ambiguous", "note": "review_needed"},
                reviews=[cleaner.ReviewItem("Papilio unknown", "inat_species", "ambiguous_inat_match", "42|Papilio machaon|species|1")],
                status="unresolved_with_review",
            )
            args = ["clean_species.py", "--input-file", str(source), "--output-prefix", str(root / "out"), "--cache-db", str(root / "cache.sqlite")]
            with patch.object(sys, "argv", args), patch.object(cleaner.TaxonomyResolver, "resolve", return_value=result), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cleaner.main(), 0)
            with (root / "out.clean.sp.csv").open(newline="", encoding="utf-8") as handle:
                self.assertEqual(list(csv.DictReader(handle)), [])
            with (root / "out.review.none.csv").open(newline="", encoding="utf-8-sig") as handle:
                review = next(csv.DictReader(handle))
            self.assertEqual(review["species"], "")
            self.assertEqual(review["recommended_candidate"], "Papilio machaon")
            self.assertEqual(review["resolution_status"], "ambiguous")
            self.assertTrue((root / "out.name_audit.tsv").exists())
            self.assertTrue((root / "out.run.json").exists())


if __name__ == "__main__":
    unittest.main()
