# /tests/unit/eval/test_corpus.py
"""The eval corpus is frozen, and the check that says so actually catches drift.

Two halves. The first runs `verify()` against the committed `eval/dataset/corpus/`, so
editing, adding or removing a corpus file without re-running `python -m eval.corpus
--write` fails the unit suite — "never changes without a version bump" as a CI failure
rather than a sentence in a doc (`evaluation.md` §3.6).

The second builds throwaway corpora in `tmp_path` and breaks them one way at a time.
A verifier that returns `[]` for everything would pass the first half forever; these are
what prove it can fail.

Pure filesystem and hashlib: no Docker, no network, no loader.
"""

import hashlib
import json
from pathlib import Path

import pytest

from eval.corpus import (
    CORPUS_DIR,
    MANIFEST_NAME,
    corpus_version,
    load_manifest,
    refresh,
    source_id_for,
    verify,
)

# ---------------------------------------------------------------------------
# The committed corpus
# ---------------------------------------------------------------------------


def test_committed_corpus_matches_its_manifest():
    problems = verify(CORPUS_DIR)
    assert problems == [], (
        "eval corpus drifted from manifest.json. If the change is deliberate, run "
        "`uv run --project src python -m eval.corpus --write` from the repo root and "
        "re-check every qa_pairs.jsonl evidence span against the new files:\n  "
        + "\n  ".join(problems)
    )


def test_committed_corpus_covers_every_source_type():
    """The three loaders are what the corpus exists to exercise (§3.6)."""
    types = {f.source_type for f in load_manifest(CORPUS_DIR).files}
    assert types == {"pdf", "text", "web"}


def test_every_committed_file_says_why_it_is_there():
    for entry in load_manifest(CORPUS_DIR).files:
        assert entry.note.strip(), f"{entry.filename}: no note"
        assert entry.license.strip(), f"{entry.filename}: no license"


# ---------------------------------------------------------------------------
# corpus_version
# ---------------------------------------------------------------------------


def test_corpus_version_is_sha256_of_sorted_name_hash_pairs():
    # Written out rather than calling the function's own logic back at it.
    expected = hashlib.sha256(b"a.txt:11\nb.txt:22").hexdigest()
    assert corpus_version({"b.txt": "22", "a.txt": "11"}) == f"sha256:{expected}"


def test_corpus_version_ignores_listing_order():
    assert corpus_version({"a": "1", "b": "2"}) == corpus_version({"b": "2", "a": "1"})


@pytest.mark.parametrize(
    "changed",
    [
        {"a": "1", "b": "3"},  # one file's content
        {"a": "1", "c": "2"},  # a rename
        {"a": "1", "b": "2", "c": "3"},  # an addition
        {"a": "1"},  # a removal
    ],
)
def test_corpus_version_changes_with_any_file(changed):
    assert corpus_version(changed) != corpus_version({"a": "1", "b": "2"})


def test_source_id_depends_on_filename_only():
    assert source_id_for("x.pdf") == source_id_for("x.pdf")
    assert source_id_for("x.pdf") != source_id_for("y.pdf")


# ---------------------------------------------------------------------------
# verify() on corpora broken on purpose
# ---------------------------------------------------------------------------


def _entry(filename: str, source_type: str = "text") -> dict:
    return {
        "filename": filename,
        "source_type": source_type,
        "url": f"https://example.com/{filename}",
        "license": "CC0",
        "attribution": "test",
        "note": "test",
    }


@pytest.fixture
def corpus(tmp_path: Path) -> Path:
    """A two-file corpus, hashed by `refresh()` the way `--write` would."""
    (tmp_path / "a.txt").write_bytes(b"alpha\n")
    (tmp_path / "b.txt").write_bytes(b"beta\n")
    manifest = {"files": [_entry("a.txt"), _entry("b.txt")]}
    (tmp_path / MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")
    _write(tmp_path, refresh(tmp_path).model_dump())
    return tmp_path


def _write(corpus_dir: Path, manifest: dict) -> None:
    (corpus_dir / MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")


def _manifest(corpus_dir: Path) -> dict:
    return json.loads((corpus_dir / MANIFEST_NAME).read_text(encoding="utf-8"))


def test_freshly_refreshed_corpus_verifies(corpus):
    assert verify(corpus) == []


def test_edited_file_is_caught(corpus):
    (corpus / "a.txt").write_bytes(b"alpha, edited\n")
    problems = verify(corpus)
    assert any(p.startswith("a.txt: sha256") for p in problems)


def test_single_flipped_byte_is_caught(corpus):
    data = bytearray((corpus / "b.txt").read_bytes())
    data[0] ^= 0x01
    (corpus / "b.txt").write_bytes(bytes(data))
    assert verify(corpus) != []


def test_unlisted_file_is_caught(corpus):
    (corpus / "stray.pdf").write_bytes(b"%PDF")
    assert "stray.pdf: on disk but not in the manifest" in verify(corpus)


def test_missing_file_is_caught(corpus):
    (corpus / "b.txt").unlink()
    assert "b.txt: in the manifest but missing on disk" in verify(corpus)


def test_stale_corpus_version_is_caught(corpus):
    manifest = _manifest(corpus)
    manifest["corpus_version"] = "sha256:" + "0" * 64
    _write(corpus, manifest)
    assert any(p.startswith("corpus_version is") for p in verify(corpus))


def test_hash_and_version_edited_together_still_fail(corpus):
    """Someone "fixes" the manifest by hand: new file hash typed in, version left alone.

    The version must be recomputed from the files, not trusted from the manifest.
    """
    (corpus / "a.txt").write_bytes(b"alpha, edited\n")
    manifest = _manifest(corpus)
    manifest["files"][0]["sha256"] = hashlib.sha256(b"alpha, edited\n").hexdigest()
    _write(corpus, manifest)
    assert any(p.startswith("corpus_version is") for p in verify(corpus))


def test_tampered_source_id_is_caught(corpus):
    manifest = _manifest(corpus)
    manifest["files"][0]["source_id"] = source_id_for("something-else.txt")
    _write(corpus, manifest)
    assert "a.txt: source_id does not derive from the filename" in verify(corpus)


def test_refresh_refuses_a_file_nobody_described(corpus):
    (corpus / "c.txt").write_bytes(b"gamma\n")
    with pytest.raises(SystemExit, match="c.txt"):
        refresh(corpus)


def test_refresh_keeps_authored_fields(corpus):
    manifest = _manifest(corpus)
    manifest["files"][0]["note"] = "tables in a two-column layout"
    _write(corpus, manifest)
    refreshed = refresh(corpus)
    assert refreshed.files[0].note == "tables in a two-column layout"
