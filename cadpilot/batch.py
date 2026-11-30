import csv
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .catalog import Calibration, Catalog
from .geometry import GeometryError, MAX_STEP_BYTES, STEP_SUFFIXES, extract

MANIFEST_FIELDS = ("part_id", "revision", "step_path", "source_uri", "material", "access_group",
                   "description", "family", "export_cad", "export_version", "export_settings")


def manifest_rows(manifest):
    with manifest.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not {"part_id", "revision", "step_path", "access_group"}.issubset(reader.fieldnames or []):
            raise ValueError("CSVには part_id、revision、step_path、access_group の列が必要です。")
        for line, row in enumerate(reader, start=2):
            values = {key: (row.get(key) or "").strip() for key in MANIFEST_FIELDS}
            yield line, values


def fit(root, paths):
    calibration = Calibration.fit([extract(path) for path in paths])
    calibration.save(root)
    return calibration.version


def ingest(root, manifest):
    catalog = Catalog(root)
    counts = {"registered": 0, "rejected": 0}
    seen = set()
    run_id = uuid4().hex
    for line, values in manifest_rows(manifest):
        path = manifest.parent / values["step_path"]
        event = {
            "run_id": run_id, "time_utc": datetime.now(timezone.utc).isoformat(),
            "manifest": str(manifest), "row": line, **values,
            "fingerprint_version": catalog.calibration.version,
        }
        try:
            required = ("part_id", "revision", "step_path", "access_group")
            if not all(values[key] for key in required) or any(
                len(values[key]) > 160 for key in ("part_id", "revision", "material", "access_group")
            ):
                raise GeometryError("invalid_metadata", "必須項目が空か、識別子が160文字を超えています。")
            key = (values["part_id"], values["revision"])
            if key in seen:
                raise GeometryError("duplicate_key", "CSV内で部品番号と版が重複しています。")
            seen.add(key)
            if path.suffix.lower() not in STEP_SUFFIXES:
                raise GeometryError("unsupported_format", ".step または .stp ファイルを指定してください。")
            with path.open("rb") as stream:
                payload = stream.read(MAX_STEP_BYTES + 1)
            if not payload or len(payload) > MAX_STEP_BYTES:
                raise GeometryError("file_size", "STEPファイルは空でない25 MiB以下のファイルを指定してください。")
            digest = sha256(payload).hexdigest()
            event["sha256"] = digest
            with TemporaryDirectory() as temp:
                snapshot = Path(temp) / "input.step"
                snapshot.write_bytes(payload)
                fingerprint = extract(snapshot)
            metadata = {key: values[key] for key in (
                "part_id", "revision", "access_group", "description", "family"
            )}
            metadata["material"] = values["material"] or None
            metadata["source_uri"] = values["source_uri"] or path.resolve().as_uri()
            catalog.upsert(metadata, digest, fingerprint)
            event.update(status="registered", volume_mm3=fingerprint.volume_mm3,
                         bounds_mm=fingerprint.bounds_mm, solid_count=1)
        except (GeometryError, OSError) as exc:
            event.update(status="rejected", reason_code=getattr(exc, "code", "file_error"), reason=str(exc))
        counts[event["status"]] += 1
        with (root / "ingest-history.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(event, ensure_ascii=False) + "\n")
    return counts
