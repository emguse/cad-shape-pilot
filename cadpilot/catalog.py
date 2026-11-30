from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import lancedb
import numpy as np
import pyarrow as pa

from .geometry import Fingerprint, SETTINGS

META = [
    "part_id", "revision", "source_uri", "sha256", "fingerprint_version", "material",
    "access_group", "description", "family", "volume_mm3", "area_mm2", "scale_mm",
    "bounds_mm", "surface_fractions",
]
SCHEMA = pa.schema([
    *[(name, pa.string()) for name in META[:9]],
    *[(name, pa.float64()) for name in META[9:12]],
    ("bounds_mm", pa.list_(pa.float64(), 3)),
    ("surface_fractions", pa.list_(pa.float32(), 6)),
    ("d2_vector", pa.list_(pa.float32(), 128)),
    ("brep_vector", pa.list_(pa.float32(), 32)),
    ("preview", pa.large_binary()),
])
RANKING = ("combined", "d2", "brep", "attributes", "reranked")


def cosine_distance(vectors, query):
    norms = np.linalg.norm(vectors, axis=1) * np.linalg.norm(query)
    similarity = np.divide(vectors @ query, norms, out=np.zeros_like(norms), where=norms > 0)
    return np.clip(1 - similarity, 0, 2)


def positive_median(distances):
    positive = distances[distances > 1e-12]
    return float(np.median(positive)) if positive.size else 1.0


@dataclass
class Calibration:
    mean: np.ndarray
    std: np.ndarray
    d2_scale: float
    brep_scale: float

    def standardize(self, values):
        return np.divide(values - self.mean, self.std, out=np.zeros_like(values), where=self.std > 0)

    def config(self):
        return {
            "feature_settings": SETTINGS,
            "mean": self.mean.tolist(), "std": self.std.tolist(),
            "d2_scale": self.d2_scale, "brep_scale": self.brep_scale,
        }

    @property
    def version(self):
        digest = sha256(json.dumps(self.config(), sort_keys=True).encode()).hexdigest()[:20]
        return f"{SETTINGS['algorithm']}-{digest}"

    @classmethod
    def fit(cls, features):
        if len(features) < 2:
            raise ValueError("調整用の有効なSTEPが2件以上必要です。")
        raw = np.vstack([item.brep for item in features])
        d2 = np.vstack([item.d2 for item in features])
        mean, std = raw.mean(axis=0), raw.std(axis=0)
        std[np.ptp(raw, axis=0) == 0] = 0
        obj = cls(mean, std, 1.0, 1.0)
        brep = obj.standardize(raw)
        d2_pairs, brep_pairs = [], []
        for i in range(1, len(raw)):
            d2_pairs.append(cosine_distance(d2[:i], d2[i]))
            brep_pairs.append(np.linalg.norm(brep[:i] - brep[i], axis=1))
        obj.d2_scale = positive_median(np.concatenate(d2_pairs))
        obj.brep_scale = positive_median(np.concatenate(brep_pairs))
        return obj

    @classmethod
    def load(cls, root):
        path = root / "calibration.json"
        if not path.exists():
            raise ValueError("調整設定がありません。先に demo または calibrate を実行してください。")
        config = json.loads(path.read_text(encoding="utf-8"))
        if config["feature_settings"] != SETTINGS:
            raise ValueError("調整設定の特徴量版が異なります。")
        return cls(np.array(config["mean"]), np.array(config["std"]),
                   config["d2_scale"], config["brep_scale"])

    def save(self, root):
        root.mkdir(parents=True, exist_ok=True)
        path = root / "calibration.json"
        if path.exists():
            if self.version == self.load(root).version:
                return
            raise ValueError("異なる調整設定が既にあります。別の --data-dir を指定してください。")
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=root, delete=False) as file:
            staging = Path(file.name)
            json.dump(self.config(), file, ensure_ascii=False, indent=2)
        try:
            path.hardlink_to(staging)
        finally:
            staging.unlink()


@dataclass
class Query:
    metadata: dict
    d2: np.ndarray
    brep: np.ndarray


def sql_string(value):
    return "'" + value.replace("'", "''") + "'"


def key_filter(part_id, revision):
    return f"(part_id = {sql_string(part_id)} AND revision = {sql_string(revision)})"


def public_part(row):
    return {key: row[key] for key in META if key != "access_group"}


class Catalog:
    def __init__(self, root: Path):
        self.calibration = Calibration.load(root)
        self.db = lancedb.connect(str(root / "lancedb"), read_consistency_interval=timedelta(0))
        self.table = self.db.create_table("parts", schema=SCHEMA, exist_ok=True)

    def rows(self, columns, groups, *, part=None, exclude=None, material=None, volume=None, scale=None):
        if not groups:
            return pa.Table.from_batches([], schema=pa.schema([SCHEMA.field(key) for key in columns]))
        clauses = [
            "fingerprint_version = " + sql_string(self.calibration.version),
            "access_group IN (" + ", ".join(sql_string(group) for group in sorted(groups)) + ")",
        ]
        if part:
            clauses.append(key_filter(*part))
        if exclude:
            clauses.append("NOT " + key_filter(*exclude))
        if material:
            clauses.append("material = " + sql_string(material))
        for key, bounds in (("volume_mm3", volume), ("scale_mm", scale)):
            if bounds is None:
                continue
            lower, upper = bounds
            if lower is not None:
                clauses.append(f"{key} >= {float(lower):.17g}")
            if upper is not None:
                clauses.append(f"{key} <= {float(upper):.17g}")
        return self.table.search().where(" AND ".join(clauses)).select(columns).limit(None).to_arrow()

    def upsert(self, metadata, digest, fingerprint):
        row = {
            **metadata, "sha256": digest, "fingerprint_version": self.calibration.version,
            "volume_mm3": fingerprint.volume_mm3, "area_mm2": fingerprint.area_mm2,
            "scale_mm": fingerprint.scale_mm, "bounds_mm": fingerprint.bounds_mm,
            "surface_fractions": fingerprint.brep[5:11].tolist(),
            "d2_vector": fingerprint.d2.tolist(),
            "brep_vector": self.calibration.standardize(fingerprint.brep).tolist(),
            "preview": fingerprint.preview,
        }
        arrow = pa.Table.from_pylist([row], schema=SCHEMA)
        return (self.table.merge_insert(["part_id", "revision", "fingerprint_version"])
                .when_matched_update_all().when_not_matched_insert_all().execute(arrow))

    def part_query(self, part_id, revision, groups):
        table = self.rows(META + ["d2_vector", "brep_vector"], groups, part=(part_id, revision))
        if not len(table):
            return None
        row = table.to_pylist()[0]
        return Query(public_part(row), np.array(row["d2_vector"]), np.array(row["brep_vector"]))

    def file_query(self, name: str, fingerprint: Fingerprint):
        return Query({
            "description": name, "material": None, "volume_mm3": fingerprint.volume_mm3,
            "area_mm2": fingerprint.area_mm2, "scale_mm": fingerprint.scale_mm,
            "bounds_mm": fingerprint.bounds_mm, "surface_fractions": fingerprint.brep[5:11].tolist(),
        }, fingerprint.d2, self.calibration.standardize(fingerprint.brep))

    def search(self, query, groups, *, material=None, volume=None, scale=None, count=10,
               method="combined", shortlist=100):
        base = query.metadata
        exclude = (base["part_id"], base["revision"]) if "part_id" in base else None
        table = self.rows(META + ["d2_vector", "brep_vector"], groups, exclude=exclude,
                          material=material, volume=volume, scale=scale)
        if not len(table):
            return [], 0
        d2 = table["d2_vector"].combine_chunks().values.to_numpy().reshape(-1, 128).astype("float64")
        brep = table["brep_vector"].combine_chunks().values.to_numpy().reshape(-1, 32).astype("float64")
        rows = table.select(META).to_pylist()
        d2_distance = cosine_distance(d2, query.d2)
        brep_distance = np.linalg.norm(brep - query.brep, axis=1)
        combined = (SETTINGS["weight_d2"] * d2_distance / self.calibration.d2_scale
                    + SETTINGS["weight_brep"] * brep_distance / self.calibration.brep_scale)
        indices = range(len(rows))
        scores = combined
        if method == "d2":
            scores = d2_distance
        elif method == "brep":
            scores = brep_distance
        elif method == "attributes":
            scores = (np.abs(np.log(table["volume_mm3"].to_numpy() / base["volume_mm3"]))
                      + np.abs(np.log(table["scale_mm"].to_numpy() / base["scale_mm"])))
            if base.get("material"):
                scores += np.array([bool(row["material"] and row["material"] != base["material"]) for row in rows])
        elif method == "reranked":
            indices = sorted(indices, key=lambda i: (d2_distance[i], rows[i]["part_id"], rows[i]["revision"]))[:shortlist]
        order = sorted(indices, key=lambda i: (scores[i], rows[i]["part_id"], rows[i]["revision"]))[:count]
        results = []
        for i in order:
            row = public_part(rows[i])
            row.update(
                score=float(scores[i]), d2_distance=float(d2_distance[i]), brep_distance=float(brep_distance[i]),
                volume_delta_pct=(row["volume_mm3"] / base["volume_mm3"] - 1) * 100,
                area_delta_pct=(row["area_mm2"] / base["area_mm2"] - 1) * 100,
                scale_delta_pct=(row["scale_mm"] / base["scale_mm"] - 1) * 100,
                surface_delta_pp=((np.array(row["surface_fractions"]) - base["surface_fractions"]) * 100).tolist(),
            )
            results.append(row)
        return results, len(rows)
