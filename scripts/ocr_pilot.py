"""Offline OCR pilot on explicitly selected, hashed scan/reference pairs.

No application server, external OCR, production DB, publication, or downloads.
Run as python -m scripts.ocr_pilot from a disposable repository checkout.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unicodedata


def normalized(value):
    """NFC and whitespace only; keep historical spelling, punctuation and case."""
    return " ".join(unicodedata.normalize("NFC", value).split())


def distance(reference, result):
    if len(reference) * len(result) > 20_000_000:
        raise ValueError("Pair too large for bounded pilot metrics.")
    previous = list(range(len(result) + 1))
    for i, a in enumerate(reference, 1):
        current = [i]
        for j, b in enumerate(result, 1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (a != b)))
        previous = current
    return previous[-1]


def errors(reference, result):
    ref, raw = normalized(reference), normalized(result)
    if not ref:
        raise ValueError("Reference must contain independently transcribed text.")
    words = ref.split()
    return dict(characters=len(ref), character_errors=distance(ref, raw),
                words=len(words), word_errors=distance(words, raw.split()))


def verified_file(directory, name, expected, limit):
    # No remote URL, path escape, or unbounded input.
    path = (directory / name).resolve(strict=True)
    if not path.is_relative_to(directory) or not path.is_file():
        raise ValueError("Input must be a local manifest-relative file.")
    with path.open("rb") as stream:
        buffer = stream.read(limit + 1)
    if not buffer or len(buffer) > limit or sha256(buffer).hexdigest() != expected:
        raise ValueError("Input size/checksum mismatch.")
    return buffer


def load_samples(manifest):
    directory = manifest.resolve().parent
    with manifest.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Manifest is too large.")
    data = json.loads(raw)
    if not isinstance(data, list) or not 1 <= len(data) <= 10:
        raise ValueError("Select 1–10 real scan/reference pairs.")
    seen = set()
    for row in data:
        if set(row) != {"id", "title", "year", "issue", "locator", "url",
                        "scan", "scan_sha256", "reference", "reference_sha256"}:
            raise ValueError("Invalid pilot manifest row.")
        if row["id"] in seen:
            raise ValueError("Duplicate sample ID.")
        seen.add(row["id"])
        scan = verified_file(directory, row["scan"], row["scan_sha256"], 6 * 1024 * 1024)
        ref = verified_file(directory, row["reference"], row["reference_sha256"], 100000).decode("utf-8")
        if not normalized(ref):
            raise ValueError("Empty reference.")
        yield row, scan, ref


def run_pilot(samples, profile, *, force_missing_model=False):
    if not __debug__:
        raise RuntimeError("Run the diagnostic without -O; all assertions are mandatory.")
    # Explicit memory-only database; do not open a configured production connection.
    # The application's database module defines a lazy engine on import, so pin its
    # fallback environment to an unusable loopback address even though unused.
    os.environ.update(DB_HOST="127.0.0.1", DB_PORT="1", DB_NAME="ocr_pilot_unused",
                      DB_USER="unused", DB_PASSWORD="unused", REDIS_URL="redis://127.0.0.1:1/0")
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base
    from components.models import ArchivePage, ArchiveOCR, ArchiveOCRReview, Article, ResearchSource, ResearchSuggestion, User
    from services.archive_import import run
    from services.archive_ocr import process_one, request_ocr, review_ocr
    from services.archive_ocr_profiles import validate_profile
    validate_profile(profile)
    if force_missing_model and profile != "rus":
        raise ValueError("Missing-model check is an explicit rus fixture.")
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    results = []
    previous_prefix = os.environ.get("TESSDATA_PREFIX")
    try:
        with TemporaryDirectory(prefix="ocr-pilot-") as directory, factory() as db:
            root = Path(directory)
            if force_missing_model:
                os.environ["TESSDATA_PREFIX"] = str(root)
            actor = User(username="pilot-admin", email="pilot@example.test",
                         hash_password="unused-not-a-login", role="admin")
            db.add(actor)
            db.commit()
            for index, (row, scan, reference) in enumerate(samples, 1):
                source = ResearchSource(title=row["title"], publication="Воронежские епархиальные ведомости",
                                        publication_year=row["year"], issue=row["issue"], url=row["url"],
                                        source_type="publication", fingerprint=sha256(row["id"].encode()).hexdigest())
                db.add(source)
                db.commit()
                sid, aid = source.id, actor.id
                local_file = root / "page.png"
                local_file.write_bytes(scan)
                manifest = root / "import.json"
                manifest.write_text(json.dumps({"source_id": sid, "pages": [
                    {"locator": row["locator"], "position": 1, "file": local_file.name,
                     "sha256": row["scan_sha256"]}]}), encoding="utf-8")
                plan = run(db, actor_id=aid, manifest_path=manifest)
                assert plan["new"] == 1 and plan["created"] == 0
                assert db.query(ArchivePage).count() == index - 1
                applied = run(db, actor_id=aid, manifest_path=manifest, apply=True)
                db.commit()
                repeated = run(db, actor_id=aid, manifest_path=manifest, apply=True)
                db.commit()
                assert applied["created"] == 1 and repeated["created"] == 0 and repeated["unchanged"] == 1
                page = db.query(ArchivePage).filter_by(source_id=sid).one()
                assert not page.is_public and page.scan_data == scan
                pid = page.id
                assert request_ocr(db, aid, sid, pid, 1, profile=profile)
                db.commit()
                assert not request_ocr(db, aid, sid, pid, 1, profile=profile)
                db.commit()
                start = monotonic()
                assert process_one(factory)
                elapsed = round(monotonic() - start, 3)
                assert not process_one(factory)
                db.expire_all()
                job = db.get(ArchiveOCR, (pid, 1))
                raw, provenance, error = job.raw_text, job.model_provenance, job.error_code
                before = errors(reference, raw) if raw is not None else None
                if force_missing_model:
                    assert job.status == "failed" and error == "model_missing" and raw is None and job.engine is None
                    assert provenance is None
                    assert review_ocr(db, aid, sid, pid, 1, reference, manual=True,
                                      expected_generation=job.queue_generation,
                                      reason="Независимая сверка с опубликованным оригиналом")
                else:
                    if job.status != "recognized":
                        raise RuntimeError(f"Pilot OCR failed: {row['id']} / {profile} / {error}")
                    assert provenance["profile"] == profile
                    assert review_ocr(db, aid, sid, pid, 1, reference)
                db.commit()
                db.expire_all()
                job = db.get(ArchiveOCR, (pid, 1))
                assert job.reviewed_text == reference and job.raw_text == raw
                assert job.manual_transcription == force_missing_model
                assert not db.get(ArchivePage, pid).is_public
                assert not request_ocr(db, aid, sid, pid, 1, profile=profile)
                assert not review_ocr(db, aid, sid, pid, 1, reference, expected_version=1)
                db.commit()
                assert db.query(ArchiveOCRReview).count() == index
                results.append(dict(sample=row, profile=profile, seconds=elapsed,
                                    provenance=provenance, initial_error=error, before=before,
                                    after=errors(reference, job.reviewed_text),
                                    raw_text=raw, manual=job.manual_transcription,
                                    import_created=applied["created"], repeat_created=repeated["created"],
                                    repeat_unchanged=repeated["unchanged"]))
            assert db.query(ArchivePage).count() == len(samples)
            assert db.query(ArchiveOCR).count() == len(samples)
            assert not db.query(ArchivePage).filter_by(is_public=True).count()
            assert not db.query(Article).count() and not db.query(ResearchSuggestion).count()
    finally:
        engine.dispose()
        if previous_prefix is None:
            os.environ.pop("TESSDATA_PREFIX", None)
        else:
            os.environ["TESSDATA_PREFIX"] = previous_prefix
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--profile", choices=["rus", "orus", "cu", "lat", "ell", "grc", "eng", "rus+eng"], required=True)
    parser.add_argument("--missing-model", action="store_true", help="Deliberate rus model-missing/manual recovery check")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    samples = list(load_samples(args.manifest))
    if args.missing_model and len(samples) != 1:
        parser.error("Select exactly one sample for missing-model diagnostic.")
    results = run_pilot(samples, args.profile, force_missing_model=args.missing_model)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(results, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
