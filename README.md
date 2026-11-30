# CAD Shape Search Pilot

Search a local catalog for parts with geometry similar to a registered part or a STEP file. The browser shows the top 10 candidates with interactive 3D models, dimensional and surface composition differences, and references to the source files.

## Run the demo

The pilot was verified on Linux x86-64 with Python 3.12 and a WebGL-capable browser. From the extracted project directory, run the following commands. After installing the dependencies, intake and search run on the local CPU.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m cadpilot demo
.venv/bin/python -m cadpilot serve
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The app searches the 22 synthetic parts for matches to `COL-110 / A` on startup. To try STEP upload, select the second search tab and choose `.cad-pilot-data/sample-step/COL-108.step`. The server processes uploaded queries in a temporary directory and leaves the catalog unchanged. Drag or use the arrow keys to rotate a model. Use the mouse wheel or the plus and minus keys to zoom.

## Load actual CAD data

1. Gather calibration STEP files in one directory. Use part series separate from the fixed evaluation set. Intake and search share the resulting calibration.
2. Prepare a UTF-8 manifest. The required columns are `part_id`, `revision`, `step_path`, and `access_group`. Relative STEP paths are resolved from the manifest directory. Use `source_uri` for the original CAD or PDM reference. For STEP exports from Parasolid, record the original XT reference and export settings.
3. Use a separate data directory for actual CAD. Set the permitted access groups when starting the server. Group configuration applies to the entire loopback server. Per-user access control requires integration with the organization's identity and authorization system.

```csv
part_id,revision,step_path,source_uri,material,access_group,description,family,export_cad,export_version,export_settings
COL-100,A,steps/COL-100.step,pdm://parts/COL-100/A,S45C,Shaft collar 40 mm,Collar,Example CAD,2026,AP242 / mm
```

```sh
.venv/bin/python -m cadpilot --data-dir ./internal-data calibrate ./tuning-step
.venv/bin/python -m cadpilot --data-dir ./internal-data ingest ./parts.csv
.venv/bin/python -m cadpilot --data-dir ./internal-data serve --groups engineering
```

- A file must contain a single closed solid and use the `.step` or `.stp` extension. The file size limit is 25 MiB. The reader converts lengths to millimeters. AP242 is preferred. Validate representative AP203, AP214, and AP242 exports from each CAD system you plan to use. For Parasolid XT, export STEP from an existing CAD system.
- Intake updates rows by part ID, revision, and fingerprint version. The `ingest-history.jsonl` file records the outcome of each row, including the STEP SHA-256 when available, export settings, measured dimensions, and failure reasons. Intake continues after individual rejected rows and exits with code 1 if any rows failed. Correct the source data and rerun the same manifest. Compare the logged solid count, volume, and bounds with the values in the original CAD tool.
- Meshes with more than 100,000 triangles receive fingerprints without previews. Intake rejects meshes with more than 300,000 triangles. A change in CAD export or surface tessellation can change rankings.
- The characteristic length used for filtering is the diameter of the sphere enclosing the mesh. The X, Y, and Z extents in candidate details use the original STEP coordinate system.

## Ranking and evaluation

D2 is a 128-bin square-root histogram of distances from 50,000 area-weighted pairs of points. The 32 B-Rep dimensions include 16 geometry and surface descriptors and 16 bins for cylindrical surface radii. B-Rep columns are standardized using the calibration set. D2 uses cosine distance and B-Rep uses Euclidean distance. Each is divided by the median positive distance among calibration pairs, and the weighted sum uses 0.7 for D2 and 0.3 for B-Rep. The seed, meshing tolerances, and calibration values are saved to `calibration.json`. To change calibration, use a new data directory and reimport the parts.

Combined ranking scans all eligible rows in LanceDB after applying access group, fingerprint version, and attribute filters. The UI also offers D2 alone, B-Rep alone, an attribute baseline, and combined reranking of the top 100 D2 matches. The attribute baseline sums the absolute log ratios for volume and characteristic length and adds 1 for a material mismatch when both materials are known.

To evaluate search quality, collect designer judgments using grades 0 (unrelated), 1 (similar geometry), and 2 (worth considering for reuse).

```csv
query_id,query_revision,candidate_id,candidate_revision,grade
COL-100,A,COL-102,B,2
```

```sh
.venv/bin/python -m cadpilot --data-dir ./internal-data evaluate ./judgments.csv --groups engineering
```

The report includes nDCG@10, grade-2 Hit@10, the judged share of the top 10, search p95, and top-10 overlap between D2 reranking and the combined full scan. It reports overall and per-family results. The metrics treat unjudged candidates as grade 0 and calculate the ideal ranking from judged candidates. Search p95 measures the ranking stage for registered queries. Measure browser rendering, cold startup, and new STEP parsing separately.

Search quality, intake success, and response targets still need to be measured on representative internal CAD assets. Confirm hole positions, mating surfaces, and other fit requirements against the drawings before reusing a part.
