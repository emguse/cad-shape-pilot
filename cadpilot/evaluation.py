from collections import defaultdict
import csv
from math import log2
from statistics import mean
from time import perf_counter

import numpy as np

from .catalog import Catalog, RANKING


def dcg(grades):
    return sum((2 ** grade - 1) / log2(rank + 2) for rank, grade in enumerate(grades))


def evaluate(root, judgments, groups):
    catalog = Catalog(root)
    labels = defaultdict(dict)
    with judgments.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        columns = {"query_id", "query_revision", "candidate_id", "candidate_revision", "grade"}
        if not columns.issubset(reader.fieldnames or []):
            raise ValueError("判定CSVの列が不足しています。READMEを参照してください。")
        for line, row in enumerate(reader, 2):
            query_key = (row["query_id"], row["query_revision"])
            candidate_key = (row["candidate_id"], row["candidate_revision"])
            if not all(query_key + candidate_key) or query_key == candidate_key or row["grade"] not in {"0", "1", "2"}:
                raise ValueError(f"判定CSVの{line}行目が不正です。")
            if candidate_key in labels[query_key]:
                raise ValueError(f"判定CSVの{line}行目でクエリと候補の組が重複しています。")
            labels[query_key][candidate_key] = int(row["grade"])
    if not labels:
        raise ValueError("判定CSVにデータ行がありません。")
    eligible = {(row["part_id"], row["revision"]) for row in
                catalog.rows(["part_id", "revision"], groups).to_pylist()}
    stats = defaultdict(lambda: defaultdict(list))
    for key, grades in labels.items():
        if key not in eligible or any(candidate not in eligible for candidate in grades):
            raise ValueError(f"登録・閲覧範囲に含まれない部品が判定CSVにあります。クエリ {key}")
        query = catalog.part_query(*key, groups)
        datasets = ("all", "family:" + (query.metadata["family"] or "未設定"))
        ideal = dcg(sorted(grades.values(), reverse=True)[:10])
        full_rank = set()
        for method in RANKING:
            started = perf_counter()
            rows, _ = catalog.search(query, groups, method=method)
            elapsed = (perf_counter() - started) * 1000
            ranked = [(item["part_id"], item["revision"]) for item in rows]
            values = [grades.get(candidate, 0) for candidate in ranked]
            if method == "combined":
                full_rank = set(ranked)
            for dataset in datasets:
                stats[dataset][method].append({
                    "ndcg_at_10": dcg(values) / ideal if ideal else 0.0,
                    "grade2_hit_at_10": float(2 in values),
                    "judged_at_10": sum(candidate in grades for candidate in ranked) / max(len(ranked), 1),
                    "elapsed_ms": elapsed,
                    "full_scan_overlap_at_10": (
                        len(full_rank.intersection(ranked)) / max(len(full_rank), 1)
                        if method == "reranked" else None
                    ),
                })
    report = {}
    for dataset, methods in stats.items():
        report[dataset] = {}
        for method, results in methods.items():
            summary = {"queries": len(results)}
            for metric, example in results[0].items():
                if example is None:
                    continue
                values = [item[metric] for item in results]
                if metric == "elapsed_ms":
                    summary["p95_ms"] = round(float(np.percentile(values, 95)), 3)
                else:
                    summary[metric] = round(mean(values), 6)
            report[dataset][method] = summary
    return report
