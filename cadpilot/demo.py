import csv
from pathlib import Path

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

from .batch import MANIFEST_FIELDS, fit, ingest
from .geometry import CAD_LOCK


def axis(x, y, z):
    return gp_Ax2(gp_Pnt(x, y, z), gp_Dir(0, 0, 1))


def cylinder(radius, length, x=0, y=0, z=0):
    return BRepPrimAPI_MakeCylinder(axis(x, y, z), radius, length).Shape()


def collar(radius, bore, height, flange=0):
    outer = cylinder(radius, height)
    if flange:
        outer = BRepAlgoAPI_Fuse(outer, cylinder(radius + flange, height / 3)).Shape()
    return BRepAlgoAPI_Cut(outer, cylinder(bore, height + 2, z=-1)).Shape()


def shaft(radius, length, step):
    return BRepAlgoAPI_Fuse(cylinder(radius, length), cylinder(step, length / 4)).Shape()


def plate(x, y, z, bore):
    shape = BRepPrimAPI_MakeBox(x, y, z).Shape()
    for px in (x * 0.22, x * 0.78):
        for py in (y * 0.25, y * 0.75):
            shape = BRepAlgoAPI_Cut(shape, cylinder(bore, z + 2, px, py, -1)).Shape()
    return shape


def bracket(x, y, z, thickness):
    base = BRepPrimAPI_MakeBox(x, y, thickness).Shape()
    wall = BRepPrimAPI_MakeBox(thickness, y, z).Shape()
    body = BRepAlgoAPI_Fuse(base, wall).Shape()
    return BRepAlgoAPI_Cut(body, cylinder(y * 0.12, thickness + 2, x * 0.65, y * 0.5, -1)).Shape()


def write_step(shape, path):
    with CAD_LOCK:
        writer = STEPControl_Writer()
        if writer.Transfer(shape, STEPControl_AsIs) != IFSelect_RetDone or writer.Write(str(path)) != IFSelect_RetDone:
            raise ValueError(f"STEPを書き出せませんでした。{path.name}")


def create(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    if (root / "calibration.json").exists() and not (root / "demo-manifest.csv").exists():
        raise ValueError("既存の実データ用フォルダです。デモ用に別の --data-dir を指定してください。")
    samples = root / "sample-step"
    samples.mkdir(exist_ok=True)
    tuning = root / "tuning-step"
    tuning.mkdir(exist_ok=True)
    for i, shape in enumerate([
        collar(14, 7, 17), collar(25, 13, 15, 5), collar(18, 15, 9),
        shaft(7, 60, 12), shaft(14, 75, 20),
        plate(72, 55, 9, 4), plate(58, 38, 13, 5),
        bracket(48, 30, 25, 6), bracket(82, 50, 47, 9),
    ]):
        path = tuning / f"tune-{i + 1:02}.step"
        if not path.exists():
            write_step(shape, path)
    fit(root, sorted(tuning.glob("tune-*.step")))

    entries = [
        ("COL-110", "A", "ストレートカラー Ø40", "カラー", "S45C", collar(20, 11, 20)),
        ("COL-112", "B", "ストレートカラー Ø42", "カラー", "S45C", collar(21, 11.5, 21)),
        ("COL-108", "A", "ストレートカラー Ø38", "カラー", "SUS304", collar(19, 10.5, 19)),
        ("COL-124", "A", "薄肉スペーサー Ø44", "カラー", "S45C", collar(22, 16, 19)),
        ("COL-135", "C", "厚肉スリーブ Ø46", "カラー", "S45C", collar(23, 10, 27)),
        ("COL-142", "A", "フランジカラー Ø40", "カラー", "SUS304", collar(20, 11, 19, 4)),
        ("COL-150", "A", "ショートカラー Ø37", "カラー", "A6061", collar(18.5, 10, 10)),
        ("COL-152", "B", "ロングカラー Ø36", "カラー", "S45C", collar(18, 10, 33)),
        ("COL-161", "A", "大径スペーサー Ø60", "カラー", "A6061", collar(30, 19, 29)),
        ("COL-172", "A", "リングスペーサー Ø52", "カラー", "SUS304", collar(26, 18, 8)),
        ("SHF-205", "A", "段付き軸 Ø22", "シャフト", "S45C", shaft(11, 55, 16)),
        ("SHF-217", "C", "段付き軸 Ø26", "シャフト", "S45C", shaft(13, 62, 19)),
        ("SHF-228", "A", "小径ガイド軸", "シャフト", "SUS304", shaft(8, 57, 10)),
        ("SHF-231", "B", "固定軸 Ø32", "シャフト", "S45C", shaft(16, 56, 21)),
        ("PLT-310", "A", "4穴取付プレート", "プレート", "A6061", plate(70, 50, 8, 4)),
        ("PLT-322", "B", "長尺ベースプレート", "プレート", "S45C", plate(95, 47, 11, 5)),
        ("PLT-334", "A", "小型マウントプレート", "プレート", "A6061", plate(49, 39, 7, 3.5)),
        ("PLT-345", "C", "厚型固定プレート", "プレート", "SUS304", plate(68, 55, 14, 6)),
        ("BRK-408", "A", "L型取付ブラケット", "ブラケット", "SUS304", bracket(54, 32, 29, 7)),
        ("BRK-412", "B", "ワイドブラケット", "ブラケット", "A6061", bracket(61, 51, 32, 7)),
        ("BRK-423", "A", "ハイブラケット", "ブラケット", "S45C", bracket(59, 36, 42, 8)),
        ("BRK-437", "A", "コンパクトブラケット", "ブラケット", "A6061", bracket(40, 29, 23, 5)),
    ]
    manifest = root / "demo-manifest.csv"
    with manifest.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=MANIFEST_FIELDS)
        writer.writeheader()
        for part_id, revision, description, family, material, shape in entries:
            path = samples / f"{part_id}.step"
            if not path.exists():
                write_step(shape, path)
            writer.writerow({
                "part_id": part_id, "revision": revision, "step_path": path.relative_to(root),
                "source_uri": f"demo://sample-step/{path.name}", "material": material,
                "description": description, "family": family, "access_group": "demo",
                "export_cad": "Open CASCADE", "export_version": "7.8.1", "export_settings": "As Is / mm",
            })
    return ingest(root, manifest)
