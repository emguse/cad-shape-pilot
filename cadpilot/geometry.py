from dataclasses import dataclass
from pathlib import Path
from threading import Lock
import gzip

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.GeomAbs import (
    GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane, GeomAbs_Sphere, GeomAbs_Torus,
)
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.StepRepr import StepRepr_AssemblyComponentUsage
from OCP.TopAbs import TopAbs_COMPOUND, TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_SHELL, TopAbs_SOLID
from OCP.TopExp import TopExp
from OCP.TopLoc import TopLoc_Location
from OCP.TopTools import TopTools_IndexedMapOfShape
from OCP.TopoDS import TopoDS, TopoDS_Iterator

SETTINGS = {
    "algorithm": "step-d2-brep-v1",
    "length_unit_mm": 1.0,
    "relative_deflection": 0.008,
    "angular_deflection_rad": 0.25,
    "seed": 36721,
    "pairs": 50_000,
    "d2_bins": 128,
    "cylinder_bins": 16,
    "histogram_domain": [0.0, 1.0],
    "weight_d2": 0.7,
    "weight_brep": 0.3,
}
SURFACES = ("平面", "円筒", "円錐", "球面", "トーラス", "その他")
SURFACE_SLOT = {
    GeomAbs_Plane: 0, GeomAbs_Cylinder: 1, GeomAbs_Cone: 2,
    GeomAbs_Sphere: 3, GeomAbs_Torus: 4,
}
STEP_SUFFIXES = {".step", ".stp"}
MAX_STEP_BYTES = 25 * 1024 * 1024
CAD_LOCK = Lock()


class GeometryError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass
class Fingerprint:
    volume_mm3: float
    area_mm2: float
    scale_mm: float
    bounds_mm: list[float]
    d2: np.ndarray
    brep: np.ndarray
    preview: bytes | None


def parts_of(shape, kind):
    indexed = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, indexed)
    return [indexed.FindKey(i) for i in range(1, indexed.Extent() + 1)]


def leaves(shape):
    if shape.ShapeType() != TopAbs_COMPOUND:
        yield shape
        return
    children = TopoDS_Iterator(shape)
    while children.More():
        yield from leaves(children.Value())
        children.Next()


def read_solid(path):
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise GeometryError("read_failed", "STEPファイルを読み込めませんでした。")
    model = reader.StepModel()
    if any(isinstance(model.Value(i), StepRepr_AssemblyComponentUsage)
           for i in range(1, model.NbEntities() + 1)):
        raise GeometryError("assembly", "アセンブリです。単体部品としてSTEPを書き出してください。")
    reader.SetSystemLengthUnit(SETTINGS["length_unit_mm"])
    if not reader.TransferRoots():
        raise GeometryError("no_geometry", "STEPから形状を取得できませんでした。")
    geometry = list(leaves(reader.OneShape()))
    if len(geometry) != 1 or geometry[0].ShapeType() != TopAbs_SOLID:
        raise GeometryError("not_single_solid", "閉じた単一ソリッドを含むSTEPを指定してください。")
    solid = TopoDS.Solid_s(geometry[0])
    shells = parts_of(solid, TopAbs_SHELL)
    if not shells or any(not BRep_Tool.IsClosed_s(shell) for shell in shells):
        raise GeometryError("open_shell", "開いたシェルが含まれています。")
    if not BRepCheck_Analyzer(solid, True).IsValid():
        raise GeometryError("invalid_solid", "ソリッドの幾何またはトポロジーが不正です。")
    return solid, len(shells)


def mesh_triangles(solid, faces):
    mesher = BRepMesh_IncrementalMesh(
        solid, SETTINGS["relative_deflection"], True, SETTINGS["angular_deflection_rad"], False,
    )
    if not mesher.IsDone():
        raise GeometryError("mesh_failed", "メッシュを生成できませんでした。")
    points, triangles = [], []
    triangle_count = 0
    for face in faces:
        location = TopLoc_Location()
        mesh = BRep_Tool.Triangulation_s(face, location)
        if mesh is None or mesh.NbTriangles() == 0:
            raise GeometryError("mesh_failed", "メッシュを生成できない面があります。")
        triangle_count += mesh.NbTriangles()
        if triangle_count > 300_000:
            raise GeometryError("mesh_limit", "パイロット版の三角形数上限（30万）を超えました。")
        transform = location.Transformation()
        nodes = np.array([
            mesh.Node(i).Transformed(transform).Coord() for i in range(1, mesh.NbNodes() + 1)
        ])
        indices = np.array([mesh.Triangle(i).Get() for i in range(1, mesh.NbTriangles() + 1)]) - 1
        if face.Orientation() == TopAbs_REVERSED:
            indices = indices[:, [0, 2, 1]]
        points.append(nodes)
        triangles.append(nodes[indices])
    if not points:
        raise GeometryError("mesh_failed", "メッシュの頂点がありません。")
    return np.vstack(points), np.vstack(triangles)


def d2_histogram(triangles):
    edges = triangles[:, 1:] - triangles[:, :1]
    triangle_areas = np.linalg.norm(np.cross(edges[:, 0], edges[:, 1]), axis=1) / 2
    if not np.isfinite(triangle_areas.sum()) or triangle_areas.sum() <= 0:
        raise GeometryError("degenerate", "メッシュの面積が正ではありません。")
    rng = np.random.default_rng(SETTINGS["seed"])
    sample_count = SETTINGS["pairs"]
    picks = rng.choice(len(triangles), (2, sample_count), p=triangle_areas / triangle_areas.sum())
    first, second = rng.random((2, 2, sample_count, 1))
    radial = np.sqrt(first)
    sampled = triangles[picks]
    points = (1 - radial) * sampled[:, :, 0] + radial * (
        (1 - second) * sampled[:, :, 1] + second * sampled[:, :, 2]
    )
    distances = np.linalg.norm(points[0] - points[1], axis=1)
    bins, _ = np.histogram(
        np.clip(distances, 0, 1), bins=SETTINGS["d2_bins"], range=SETTINGS["histogram_domain"],
    )
    return np.sqrt(bins / sample_count)


def brep_features(solid, faces, shell_count, scale):
    properties = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid, properties, True)
    volume = properties.Mass()
    matrix = properties.MatrixOfInertia()
    inertia = np.maximum(np.linalg.eigvalsh(
        [[matrix.Value(i, j) for j in range(1, 4)] for i in range(1, 4)]
    ), 0)
    inertia_sum = inertia.sum()
    areas = np.zeros(6)
    radius_bins = np.zeros(SETTINGS["cylinder_bins"])
    cylinder_count = 0
    surface_types = set()
    for face in faces:
        surface = BRepAdaptor_Surface(face)
        kind = surface.GetType()
        surface_types.add(kind)
        slot = SURFACE_SLOT.get(kind, 5)
        face_properties = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, face_properties)
        face_area = face_properties.Mass()
        areas[slot] += face_area
        if kind == GeomAbs_Cylinder:
            cylinder_count += 1
            ratio = surface.Cylinder().Radius() / scale
            index = min(int(ratio * len(radius_bins)), len(radius_bins) - 1)
            radius_bins[index] += face_area
    area = areas.sum()
    if not np.isfinite([volume, area, inertia_sum]).all() or min(volume, area, inertia_sum) <= 0:
        raise GeometryError("degenerate", "体積・表面積・慣性のいずれかが正ではありません。")
    if areas[1] > 0:
        radius_bins /= areas[1]
    counts = [len(faces), len(parts_of(solid, TopAbs_EDGE)), shell_count, cylinder_count, len(surface_types)]
    return volume, area, np.concatenate((
        [volume / scale ** 3, area / scale ** 2], inertia / inertia_sum,
        areas / area, np.log1p(counts), radius_bins,
    ))


def extract(path: Path, original_name: str | None = None) -> Fingerprint:
    if Path(original_name or path.name).suffix.lower() not in STEP_SUFFIXES:
        raise GeometryError("unsupported_format", ".step または .stp ファイルを指定してください。")
    size = path.stat().st_size
    if size == 0 or size > MAX_STEP_BYTES:
        raise GeometryError("file_size", "STEPファイルは空でない25 MiB以下のファイルを指定してください。")
    try:
        with CAD_LOCK:
            solid, shell_count = read_solid(path)
            faces = [TopoDS.Face_s(item) for item in parts_of(solid, TopAbs_FACE)]
            points, triangles = mesh_triangles(solid, faces)
            vertices = np.unique(points, axis=0)
            center = vertices.mean(axis=0)
            scale = 2 * np.linalg.norm(vertices - center, axis=1).max()
            if not np.isfinite(scale) or scale <= 0:
                raise GeometryError("degenerate", "代表長を計算できませんでした。")
            volume, area, brep = brep_features(solid, faces, shell_count, scale)
        normalized = (triangles - center) / scale
        preview = gzip.compress((normalized * 2).astype("<f4").tobytes(), mtime=0) if len(triangles) <= 100_000 else None
        bounds = (vertices.max(axis=0) - vertices.min(axis=0)).tolist()
        return Fingerprint(float(volume), float(area), float(scale), bounds, d2_histogram(normalized), brep, preview)
    except (RuntimeError, ValueError) as exc:
        if isinstance(exc, GeometryError):
            raise
        raise GeometryError("occt_failed", "STEPの形状を処理できませんでした。") from exc
