from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Iterable

import httpx
from tqdm import tqdm

BASE_URL = "https://www.insect-genome.com"
DETAIL_PAGE_TEMPLATE = f"{BASE_URL}/genome/{{ibg_id}}"
DETAIL_API_TEMPLATE = f"{BASE_URL}/api/genome/genomes/{{ibg_id}}/?format=json"
GENOME_FILE_SUFFIX = ".genome.fa.tar.bz2"
GENOME_URL_TEMPLATE = f"{BASE_URL}/data/genome/{{species_filename}}/{{species_filename}}{GENOME_FILE_SUFFIX}"
IBG_ID_PATTERN = re.compile(r"(IBG_\d+)", re.IGNORECASE)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download whole-genome files from InsectBase genome detail URLs or IBG IDs"
    )
    parser.add_argument(
        "targets",
        nargs="*",
        help="One or more IBG IDs or URLs of the form https://www.insect-genome.com/genome/IBG_xxxxx",
    )
    parser.add_argument(
        "--input-file",
        help="Optional text file with one IBG ID or detail page URL per line. Blank lines and # comments are allowed.",
    )
    parser.add_argument(
        "--output-dir",
        default="data/genome_whole",
        help="Output directory (default: data/genome_whole)",
    )
    parser.add_argument(
        "--proxy",
        help="HTTP or SOCKS proxy, for example http://127.0.0.1:7890 or socks5://127.0.0.1:1080",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Download again and overwrite an existing destination file",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve species metadata, download URLs, and output filenames without downloading files",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=180.0,
        help="Timeout per request in seconds (default: 180)",
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=1024 * 1024,
        help="Streaming download chunk size in bytes (default: 1048576)",
    )
    parser.add_argument(
        "--min-bytes",
        type=int,
        default=1024,
        help="Minimum valid file size in bytes after download (default: 1024)",
    )
    return parser.parse_args()


def normalize_species_filename(species_name: str) -> str:
    return species_name.strip().replace(" ", "_")


def extract_ibg_id(raw_value: str) -> str:
    match = IBG_ID_PATTERN.search(raw_value.strip())
    if not match:
        raise ValueError(f"Could not parse an IBG ID from the input: {raw_value}")
    return match.group(1).upper()


def load_targets(cli_targets: list[str], input_file: str | None) -> list[str]:
    raw_targets = list(cli_targets)
    if input_file:
        path = Path(input_file)
        if not path.exists():
            raise FileNotFoundError(f"Input file not found: {path}")
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            raw_targets.append(line)

    if not raw_targets:
        raise ValueError("Provide at least one IBG ID or detail page URL, or use --input-file")

    seen: set[str] = set()
    normalized_targets: list[str] = []
    for raw in raw_targets:
        ibg_id = extract_ibg_id(raw)
        if ibg_id in seen:
            continue
        seen.add(ibg_id)
        normalized_targets.append(ibg_id)
    return normalized_targets


def ensure_valid_detail_page(client: httpx.Client, ibg_id: str) -> str:
    url = DETAIL_PAGE_TEMPLATE.format(ibg_id=ibg_id)
    response = client.get(url)
    response.raise_for_status()
    return url


def fetch_species_name(client: httpx.Client, ibg_id: str) -> str:
    response = client.get(DETAIL_API_TEMPLATE.format(ibg_id=ibg_id))
    response.raise_for_status()
    data = response.json()
    species_name = str(data.get("species") or "").strip()
    if not species_name:
        raise ValueError(f"The detail response for {ibg_id} is missing the species field")
    return species_name


def build_genome_url(species_name: str) -> str:
    species_filename = normalize_species_filename(species_name)
    return GENOME_URL_TEMPLATE.format(species_filename=species_filename)


def validate_downloaded_file(path: Path, min_bytes: int) -> tuple[bool, str]:
    if not path.exists():
        return False, "file_missing"

    size_bytes = path.stat().st_size
    if size_bytes < min_bytes:
        return False, f"size<{min_bytes}"

    try:
        header = path.read_bytes()[:2048]
    except OSError as exc:
        return False, f"read_error:{type(exc).__name__}"

    text_header = header.decode("utf-8", errors="ignore").strip().lower()
    if text_header.startswith("<html") or text_header.startswith("<!doctype") or "<html" in text_header:
        return False, "html_response"

    if header[:3] != b"BZh":
        return False, "unexpected_archive_header"

    return True, "ok"


def stream_download(
    client: httpx.Client,
    url: str,
    output_path: Path,
    chunk_size: int,
) -> None:
    tmp_path = output_path.with_suffix(output_path.suffix + ".part")
    if tmp_path.exists():
        tmp_path.unlink()

    with client.stream("GET", url) as response:
        response.raise_for_status()
        total_bytes = int(response.headers.get("content-length") or 0)
        progress = tqdm(
            total=total_bytes if total_bytes > 0 else None,
            unit="B",
            unit_scale=True,
            desc=output_path.name,
        )
        try:
            with tmp_path.open("wb") as handle:
                for chunk in response.iter_bytes(chunk_size=chunk_size):
                    if not chunk:
                        continue
                    handle.write(chunk)
                    progress.update(len(chunk))
        finally:
            progress.close()

    tmp_path.replace(output_path)


def iter_download_jobs(client: httpx.Client, ibg_ids: Iterable[str]) -> list[dict[str, str]]:
    jobs: list[dict[str, str]] = []
    for ibg_id in ibg_ids:
        detail_page_url = ensure_valid_detail_page(client, ibg_id)
        species_name = fetch_species_name(client, ibg_id)
        species_filename = normalize_species_filename(species_name)
        jobs.append(
            {
                "ibg_id": ibg_id,
                "species_name": species_name,
                "species_filename": species_filename,
                "detail_page_url": detail_page_url,
                "download_url": build_genome_url(species_name),
                "filename": f"{ibg_id}{GENOME_FILE_SUFFIX}",
            }
        )
    return jobs


def main() -> int:
    args = parse_args()

    try:
        ibg_ids = load_targets(args.targets, args.input_file)
    except Exception as exc:
        print(f"Argument error: {exc}", file=sys.stderr)
        return 2

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    client = httpx.Client(
        timeout=args.timeout,
        follow_redirects=True,
        proxy=args.proxy if args.proxy else None,
    )

    try:
        jobs = iter_download_jobs(client, ibg_ids)
        print(f"Resolved {len(jobs)} download targets")
        for job in jobs:
            print(
                f"- {job['ibg_id']} -> {job['species_name']} -> {job['download_url']} -> {job['filename']}"
            )

        if args.dry_run:
            print("\nDry run enabled. No files will be downloaded.")
            return 0

        failed = 0
        for index, job in enumerate(jobs, start=1):
            output_path = output_dir / job["filename"]
            print(f"\n[{index}/{len(jobs)}] {job['ibg_id']} | {job['species_name']}")
            print(f"Detail page: {job['detail_page_url']}")
            print(f"Download URL: {job['download_url']}")
            print(f"Output file: {output_path}")

            if output_path.exists() and not args.overwrite:
                is_valid, reason = validate_downloaded_file(output_path, args.min_bytes)
                if is_valid:
                    print("Skipping existing file that passed validation.")
                    continue
                print(f"Existing file failed validation ({reason}); downloading again.")
                output_path.unlink()

            try:
                stream_download(
                    client=client,
                    url=job["download_url"],
                    output_path=output_path,
                    chunk_size=args.chunk_size,
                )
                is_valid, reason = validate_downloaded_file(output_path, args.min_bytes)
                if not is_valid:
                    output_path.unlink(missing_ok=True)
                    raise RuntimeError(f"Download completed but validation failed: {reason}")
                print("Download succeeded.")
            except Exception as exc:
                failed += 1
                print(f"Download failed: {exc}", file=sys.stderr)

        if failed:
            print(f"\nFinished with {failed} failed downloads.", file=sys.stderr)
            return 1

        print(f"\nAll downloads finished. Files saved to: {output_dir.resolve()}")
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())