"""Export Wiki taxonomy fields and readable references, keyed by verified LepID."""
import csv
import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from lxml import html

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "frontend/src/lib/data"


def web_url(url):
    try:
        parsed = urlsplit(url)
        return parsed.scheme in ('http', 'https') and bool(parsed.hostname)
    except ValueError:
        return False


def extract_authority(name, rank, binomial, classification):
    if rank == 'species':
        candidates = [binomial or '']
    else:
        candidates = [part.split(':', 1)[1] for part in (classification or '').split('|')
                      if ':' in part and part.split(':', 1)[0].strip().lower() == rank]
    for candidate in candidates:
        text = ' '.join(candidate.split())
        match = re.match(re.escape(name) + r'\s+(.+)$', text, re.I)
        if not match:
            continue
        authority = re.sub(r'(?:\s*\[\s*\d{1,3}\s*\])+$', '', match[1]).strip()
        authority = re.sub(r'\s+([,\)\]])', r'\1', authority)
        authority = re.sub(r'([\(\[])\s+', r'\1', authority)
        first = authority.lstrip('(').split(' ', 1)[0]
        if first[:1].islower() and first not in {'de', 'van', 'von', 'di', 'da', 'del', 'della'}:
            continue
        # Only a complete authorship is accepted; keep the recorded parentheses.
        if re.fullmatch(r'\(?[^\d]+?[,\s]+\[?(?:1[5-9]\d{2}|20\d{2})\]?[a-z]?\)?', authority) and any(c.isalpha() for c in authority):
            return authority
    return ''


def reference_entries(raw):
    if not raw or not raw.strip():
        return []
    root = html.fragment_fromstring(raw, create_parent="div")
    for element in root.xpath('.//style|.//script|.//*[contains(concat(" ", normalize-space(@class), " "), " mw-cite-backlink ")]'):
        element.drop_tree()
    entries = root.xpath('.//li[not(ancestor::li)]|.//p[not(ancestor::li)]')
    result = []
    seen = set()
    for entry in entries:
        text = " ".join(entry.text_content().split())
        if not text or text in seen:
            continue
        links = [url for url in entry.xpath('.//a[@href]/@href') if web_url(url)]
        url = next((url for url in links if urlsplit(url).hostname in ('doi.org', 'pubmed.ncbi.nlm.nih.gov')), links[0] if links else '')
        result.append([text, url])
        seen.add(text)
    return result


def main():
    with (ROOT / 'data/taxo/lep_tree_table_20260518.tsv').open(encoding='utf-8-sig', newline='') as f:
        tree = {int(row['lepid']): (row['name'], row['rank']) for row in csv.DictReader(f, delimiter='\t')}
    conn = sqlite3.connect((ROOT / 'data/taxo/wiki/out/wiki_taxa.db').as_uri() + '?mode=ro', uri=True)
    metadata, references = {}, {}
    for lepid, name, rank, url, synonyms, raw, binomial, classification in conn.execute('SELECT lepid,name,rank,url,synonyms,reference,binomial_name,scientific_classification FROM wiki_taxa WHERE status IN (\'ok\',\'no_infobox\') ORDER BY lepid'):
        if tree.get(lepid) != (name, rank) or urlsplit(url or '').hostname != 'en.wikipedia.org' or not url.startswith('https://'):
            continue
        # An unresolved one-word species label may point to a genus article instead.
        if rank == 'species' and len(name.split()) < 2:
            continue
        metadata[str(lepid)] = [name, rank, url, (synonyms or '').strip(), extract_authority(name, rank, binomial, classification)]
        entries = reference_entries(raw)
        if entries:
            references[str(lepid)] = entries
    conn.close()
    shards = {}
    for key, record in metadata.items():
        shards.setdefault(int(key) // 1000, {})[key] = [*record[:4], references.get(key, []), record[4]]
    directory = OUT / 'wiki-taxonomy'
    directory.mkdir(exist_ok=True)
    for shard, data in shards.items():
        (directory / f'{shard}.json').write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
    print(f'{len(metadata):,} matched Wiki pages; {sum(bool(row[3]) for row in metadata.values()):,} with synonyms; {sum(bool(row[4]) for row in metadata.values()):,} with matched authority; {len(references):,} with {sum(map(len, references.values())):,} references')


if __name__ == '__main__':
    main()
