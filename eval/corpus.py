# /eval/corpus.py
"""The frozen eval corpus and its manifest (`evaluation.md` §3.6, §7.1).

    uv run --project src python -m eval.corpus            # check: exit 1 on any drift
    uv run --project src python -m eval.corpus --write    # re-hash after a deliberate change

From the repo root, not `src/`: `eval/` sits beside `src/`, and `-m` resolves it from
the working directory (pytest reaches it through `pythonpath = [".", ".."]` instead).

Comparing two configs against different corpora measures nothing, so the corpus is
pinned by content: `manifest.json` records every file's SHA-256, and `corpus_version` is
one hash over all of them. Every result file carries that version (§8.2), which is what
lets a reader tell "the system changed" from "the documents changed".

The manifest mixes two kinds of field, and only one of them is ever typed by hand:

- **authored** — `filename`, `source_type`, `url`, `license`, `attribution`, `note`.
  The note says which weakness the document is in the corpus to expose; without it the
  set reads as "whatever was on the Desktop" rather than a design.
- **derived** — `sha256`, `bytes`, `source_id`, `corpus_version`. Written only by
  `--write`. A hand-transcribed hash is precisely the step that silently breaks the one
  property this file exists to guarantee, so there is no reason to ever edit one.

`tests/unit/eval/test_corpus.py` runs `verify()` in the unit suite, so editing a corpus
file without re-running `--write` fails CI instead of quietly moving every number.
Re-running `--write` *is* the version bump: the version is derived, never chosen.

What this does **not** pin is the loader. Evidence spans index `LoadedDocument.canonical()`
(§3.1), and a pymupdf4llm or trafilatura upgrade can change that string from identical
bytes. The hashes here prove the documents did not move; they cannot prove the offsets
did not.
"""

import argparse
import hashlib
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

CORPUS_DIR = Path(__file__).resolve().parent / "dataset" / "corpus"
MANIFEST_NAME = "manifest.json"

# Fixed forever: `source_id`s derive from it, and qa_pairs.jsonl evidence spans name
# sources by those ids (§3.2). A new namespace would orphan every label in the dataset.
SOURCE_ID_NAMESPACE = uuid.UUID("bd435d48-b7ba-443b-b72c-dfdae63ead67")


class CorpusFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # --- authored ---
    filename: str
    source_type: Literal["pdf", "text", "web"]
    # The page's URL for a web archive (the loader sets `document.url` from it); the
    # download location otherwise, so the bytes can be traced back to where they came from.
    url: str
    license: str
    attribution: str
    note: str

    # --- derived (`--write`) ---
    source_id: str = ""
    sha256: str = ""
    bytes: int = 0


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    corpus_version: str = ""
    files: list[CorpusFile]


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def corpus_version(file_hashes: Mapping[str, str]) -> str:
    """One hash over the sorted `filename:sha256` pairs, prefixed like §8.2's example.

    Over the pairs rather than the concatenated bytes, so a rename is a version change
    too — `source_id` derives from the filename, so a renamed file is a different source.
    Sorted, so the order the manifest happens to list files in is not part of the version.
    """
    pairs = "\n".join(sorted(f"{name}:{digest}" for name, digest in file_hashes.items()))
    return "sha256:" + hashlib.sha256(pairs.encode()).hexdigest()


def source_id_for(filename: str) -> str:
    """Deterministic, so the harness and a hand-written evidence span agree on the id
    without a database having assigned one. From the name, not the content: fixing a
    byte in a document must not orphan labels whose spans are still correct — whether
    they are is what the version bump forces someone to check."""
    return str(uuid.uuid5(SOURCE_ID_NAMESPACE, filename))


def corpus_files(corpus_dir: Path = CORPUS_DIR) -> list[Path]:
    """Every file that is part of the corpus: everything in the directory but the manifest.

    Deliberately not a glob on known suffixes — a stray file dropped in here must fail
    verification rather than be silently outside the corpus it sits in.
    """
    return sorted(
        p for p in corpus_dir.iterdir() if p.is_file() and p.name != MANIFEST_NAME
    )


def load_manifest(corpus_dir: Path = CORPUS_DIR) -> Manifest:
    return Manifest.model_validate_json((corpus_dir / MANIFEST_NAME).read_text("utf-8"))


def verify(corpus_dir: Path = CORPUS_DIR) -> list[str]:
    """Every way the directory disagrees with its manifest; empty means frozen."""
    manifest = load_manifest(corpus_dir)
    on_disk = {p.name: p for p in corpus_files(corpus_dir)}
    listed = [f.filename for f in manifest.files]
    problems: list[str] = []

    for name in sorted(set(on_disk) - set(listed)):
        problems.append(f"{name}: on disk but not in the manifest")
    for name in sorted(set(listed) - set(on_disk)):
        problems.append(f"{name}: in the manifest but missing on disk")
    if len(listed) != len(set(listed)):
        problems.append("manifest lists a filename more than once")

    hashes: dict[str, str] = {}
    for entry in manifest.files:
        if entry.filename not in on_disk:
            continue
        actual = sha256_file(on_disk[entry.filename])
        hashes[entry.filename] = actual
        if entry.sha256 != actual:
            problems.append(f"{entry.filename}: sha256 {actual}, manifest says {entry.sha256}")
        if entry.source_id != source_id_for(entry.filename):
            problems.append(f"{entry.filename}: source_id does not derive from the filename")

    # Recomputed from the files on disk, not from the manifest's own per-file hashes:
    # a manifest whose hashes and version were edited together must still fail.
    expected = corpus_version(hashes) if not problems else None
    if expected is not None and manifest.corpus_version != expected:
        problems.append(
            f"corpus_version is {manifest.corpus_version}, the files hash to {expected}"
        )
    return problems


def refresh(corpus_dir: Path = CORPUS_DIR) -> Manifest:
    """Recompute every derived field; the authored ones are kept as written.

    Refuses a file with no authored entry rather than inventing one: a document nobody
    wrote a `note` for has no stated reason to be in the corpus.
    """
    manifest = load_manifest(corpus_dir)
    on_disk = {p.name: p for p in corpus_files(corpus_dir)}
    listed = {f.filename for f in manifest.files}
    if missing := sorted(set(on_disk) - listed):
        raise SystemExit(f"add a manifest entry (note, license, ...) first for: {missing}")
    if absent := sorted(listed - set(on_disk)):
        raise SystemExit(f"manifest lists files that are not on disk: {absent}")

    files = [
        entry.model_copy(
            update={
                "source_id": source_id_for(entry.filename),
                "sha256": sha256_file(on_disk[entry.filename]),
                "bytes": on_disk[entry.filename].stat().st_size,
            }
        )
        for entry in sorted(manifest.files, key=lambda f: f.filename)
    ]
    version = corpus_version({f.filename: f.sha256 for f in files})
    return Manifest(corpus_version=version, files=files)


def main() -> int:
    parser = argparse.ArgumentParser(description="Check or re-hash the frozen eval corpus.")
    parser.add_argument("--write", action="store_true", help="recompute derived fields")
    args = parser.parse_args()

    if args.write:
        manifest = refresh()
        (CORPUS_DIR / MANIFEST_NAME).write_text(
            manifest.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        print(f"wrote {len(manifest.files)} files, corpus_version {manifest.corpus_version}")
        return 0

    problems = verify()
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems:
        print(f"frozen: {load_manifest().corpus_version}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
