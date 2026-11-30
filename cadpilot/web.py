from base64 import b64encode
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Annotated, Literal

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .catalog import Catalog
from .geometry import GeometryError, MAX_STEP_BYTES, extract

STATIC = Path(__file__).with_name("static")
Dimension = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Identifier = Annotated[str, Field(min_length=1, max_length=160)]


class Filters(BaseModel):
    material: Identifier | None = None
    volume_min: Dimension | None = None
    volume_max: Dimension | None = None
    scale_min: Dimension | None = None
    scale_max: Dimension | None = None
    method: Literal["combined", "d2", "brep", "attributes", "reranked"] = "combined"

    @model_validator(mode="after")
    def ranges(self):
        for minimum, maximum in ((self.volume_min, self.volume_max), (self.scale_min, self.scale_max)):
            if minimum is not None and maximum is not None and minimum > maximum:
                raise ValueError("最小値は最大値以下にしてください。")
        return self


class PartSearch(Filters):
    part_id: Identifier
    revision: Identifier


def create_app(root, allowed_groups):
    catalog = Catalog(root)
    app = FastAPI(title="CAD形状検索", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"])
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def response_policy(request: Request, call_next):
        if request.url.path == "/api/search/step":
            length = request.headers.get("content-length")
            if length is not None and (not length.isdecimal() or int(length) > MAX_STEP_BYTES + 65536):
                return JSONResponse({"detail": "STEPファイルの上限は25 MiBです。"}, status_code=413)
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, error):
        fields = error.errors()
        message = ("最小値は最大値以下にしてください。" if any(
            issue["type"] == "value_error" for issue in fields
        ) else "入力欄を確認してください。数値には0以上の有限な値を指定できます。")
        return JSONResponse({"detail": message}, status_code=422)

    def search_result(query, filters, started):
        rows, count = catalog.search(
            query, allowed_groups, material=filters.material,
            volume=(filters.volume_min, filters.volume_max), scale=(filters.scale_min, filters.scale_max),
            method=filters.method,
        )
        return {
            "query": query.metadata, "results": rows, "candidate_count": count, "method": filters.method,
            "elapsed_ms": round((perf_counter() - started) * 1000, 1),
        }

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/catalog")
    def available_parts():
        rows = catalog.rows(["part_id", "revision", "description", "material"], allowed_groups).to_pylist()
        rows.sort(key=lambda row: (row["part_id"], row["revision"]))
        return {
            "parts": rows, "materials": sorted({row["material"] for row in rows if row["material"]}),
            "demo": bool(rows and allowed_groups == {"demo"} and (root / "demo-manifest.csv").is_file()),
            "surfaces": ["平面", "円筒", "円錐", "球面", "トーラス", "その他"],
        }

    @app.post("/api/search/part")
    def search_part(request: PartSearch):
        started = perf_counter()
        query = catalog.part_query(request.part_id, request.revision, allowed_groups)
        if query is None:
            raise HTTPException(404, "部品が見つかりませんでした。部品番号と版を確認してください。")
        return search_result(query, request, started)

    @app.post("/api/search/step")
    def search_step(file: Annotated[UploadFile, File()], filters_json: Annotated[str, Form()] = "{}"):
        started = perf_counter()
        try:
            filters = Filters.model_validate_json(filters_json)
        except ValidationError as exc:
            raise HTTPException(422, "絞り込み条件を確認してください。最小値は最大値以下にしてください。") from exc
        name = Path(file.filename or "").name
        if len(name) > 255:
            raise HTTPException(422, "ファイル名は255文字までです。")
        payload = file.file.read(MAX_STEP_BYTES + 1)
        if len(payload) > MAX_STEP_BYTES:
            raise HTTPException(413, "STEPファイルの上限は25 MiBです。")
        with TemporaryDirectory() as temp:
            path = Path(temp) / "query.step"
            path.write_bytes(payload)
            try:
                fingerprint = extract(path, name or "unknown")
            except GeometryError as exc:
                raise HTTPException(422, str(exc)) from exc
        result = search_result(catalog.file_query(name, fingerprint), filters, started)
        result["query_preview"] = b64encode(fingerprint.preview).decode("ascii") if fingerprint.preview else None
        return result

    @app.get("/api/preview")
    def get_preview(part_id: Identifier, revision: Identifier):
        result = catalog.rows(["preview"], allowed_groups, part=(part_id, revision)).to_pylist()
        if not result or result[0]["preview"] is None:
            raise HTTPException(404, "3Dプレビューがありません。")
        return Response(result[0]["preview"], media_type="application/octet-stream",
                        headers={"Content-Encoding": "gzip"})

    return app
