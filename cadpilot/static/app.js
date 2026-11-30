import { MeshView } from "./mesh.js";

const byId = (id) => document.getElementById(id);
const format = new Intl.NumberFormat("ja-JP", { maximumFractionDigits: 1 });
const signed = new Intl.NumberFormat("ja-JP", { maximumFractionDigits: 1, signDisplay: "exceptZero" });
const surfaces = [];
const queryView = new MeshView(byId("query-canvas"));
const detailView = new MeshView(byId("detail-canvas"));
const tabs = [...document.querySelectorAll('[role="tab"]')];
let mode = "part";
let parts = [];
let queryPreviewVersion = 0;
let detailPreviewVersion = 0;

function el(tag, content, className) {
  const item = document.createElement(tag);
  if (content !== undefined) item.textContent = content;
  if (className) item.className = className;
  return item;
}

function setMode(nextMode) {
  mode = nextMode;
  tabs.forEach((tab) => {
    const selected = mode === tab.dataset.mode;
    tab.setAttribute("aria-selected", selected);
    tab.tabIndex = selected ? 0 : -1;
    byId(tab.getAttribute("aria-controls")).hidden = !selected;
  });
  for (const [name, id] of [["part", "part-select"], ["step", "step-file"]]) {
    byId(id).required = mode === name;
    byId(id).disabled = mode !== name;
  }
  byId("error").hidden = true;
}

tabs.forEach((tab) => {
  tab.addEventListener("click", () => setMode(tab.dataset.mode));
  tab.addEventListener("keydown", (event) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const index = event.key === "Home" ? 0 : event.key === "End" ? 1 : 1 - tabs.indexOf(tab);
    setMode(tabs[index].dataset.mode);
    tabs[index].focus();
  });
});
setMode("part");
byId("reset-query").onclick = () => queryView.reset();
byId("reset-detail").onclick = () => detailView.reset();

async function api(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail : "処理に失敗しました。");
  }
  return response;
}

function registeredPreview(part) {
  const params = new URLSearchParams({ part_id: part.part_id, revision: part.revision });
  return api("/api/preview?" + params).then((response) => response.arrayBuffer());
}

async function uploadedPreview(encoded) {
  if (!encoded) return null;
  const bytes = Uint8Array.from(atob(encoded), (char) => char.charCodeAt(0));
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  return new Response(stream).arrayBuffer();
}

async function showPreview(view, message, reset, source, isCurrent) {
  view.clear();
  reset.hidden = true;
  message.textContent = "3Dプレビューを読み込み中…";
  message.hidden = false;
  try {
    if (!view.gl) throw new Error("WebGL対応ブラウザで3Dプレビューを表示できます。");
    const data = await source();
    if (!isCurrent()) return;
    if (!view.setMesh(data)) throw new Error("3Dプレビューがありません。");
    reset.hidden = false;
    message.hidden = true;
  } catch (error) {
    if (isCurrent()) message.textContent = error.message;
  }
}

function idLabel(part) {
  return part.part_id + " · Rev " + part.revision;
}

function renderQuery(data) {
  const part = data.query;
  byId("query-id").textContent = part.part_id ? idLabel(part) : part.description;
  byId("query-desc").textContent = part.part_id ? [part.description, part.material].filter(Boolean).join(" / ") : "";
  byId("query-volume").textContent = format.format(part.volume_mm3) + " mm³";
  byId("query-scale").textContent = format.format(part.scale_mm) + " mm";
  const version = ++queryPreviewVersion;
  const source = part.part_id ? () => registeredPreview(part) : () => uploadedPreview(data.query_preview);
  void showPreview(queryView, byId("query-message"), byId("reset-query"), source,
    () => version === queryPreviewVersion);
}

function metric(label, value) {
  const entry = el("div");
  entry.append(el("dt", label), el("dd", value));
  return entry;
}

function showDetail(item, index) {
  [...byId("result-rows").children].forEach((row, rowIndex) => {
    const active = rowIndex === index;
    row.classList.toggle("selected", active);
    row.querySelector("button").setAttribute("aria-pressed", active);
  });
  const heading = el("div");
  heading.append(el("h3", idLabel(item)), el("p", [item.description, item.material].filter(Boolean).join(" / ")));
  const stats = el("dl", undefined, "detail-metrics");
  stats.append(
    metric("体積差", signed.format(item.volume_delta_pct) + "%"),
    metric("表面積差", signed.format(item.area_delta_pct) + "%"),
    metric("代表長差", signed.format(item.scale_delta_pct) + "%"),
    metric("D2距離", item.d2_distance.toFixed(4)),
    metric("B-Rep距離", item.brep_distance.toFixed(3)),
  );
  const details = el("details");
  details.append(el("summary", "面構成・寸法・原本情報"));
  details.append(
    el("p", "軸方向の外寸（X × Y × Z） " + item.bounds_mm.map((value) => format.format(value)).join(" × ") + " mm"),
    ...surfaces.map((name, i) => el("p", name + " " + format.format(item.surface_fractions[i] * 100) + "%（検索元との差 " + signed.format(item.surface_delta_pp[i]) + "ポイント）")),
    el("p", "原本参照 " + item.source_uri),
  );
  byId("detail-body").replaceChildren(heading, stats, details);
  const version = ++detailPreviewVersion;
  void showPreview(detailView, byId("detail-message"), byId("reset-detail"),
    () => registeredPreview(item), () => version === detailPreviewVersion);
}

function renderResults(data) {
  const count = data.results.length;
  const grid = byId("result-grid");
  const body = byId("result-rows");
  const rows = data.results.map((item, index) => {
    const row = byId("row-template").content.firstElementChild.cloneNode(true);
    row.querySelector(".rank").textContent = String(index + 1).padStart(2, "0");
    const button = row.querySelector(".part-button");
    button.textContent = idLabel(item);
    button.setAttribute("aria-pressed", "false");
    row.querySelector(".part-description").textContent = item.description;
    row.querySelector(".material").textContent = item.material || "—";
    row.querySelector(".score").textContent = item.score.toFixed(4);
    row.querySelector(".volume-delta").textContent = signed.format(item.volume_delta_pct) + "%";
    row.addEventListener("click", () => showDetail(item, index));
    return row;
  });
  body.replaceChildren(...rows);
  grid.hidden = count === 0;
  byId("result-note").hidden = count === 0;
  byId("result-count").textContent = count
    ? `候補 ${data.candidate_count} 件中、上位 ${count} 件 · ${format.format(data.elapsed_ms)} ms`
    : "条件に一致する候補はありません。";
  if (count) showDetail(data.results[0], 0);
  else {
    detailPreviewVersion++;
    detailView.clear();
  }
}

function filters() {
  const values = { method: byId("ranking").value };
  const material = byId("material").value;
  if (material) values.material = material;
  for (const key of ["volume_min", "volume_max", "scale_min", "scale_max"]) {
    const input = byId(key);
    if (input.value !== "") values[key] = input.valueAsNumber;
  }
  return values;
}

async function runSearch() {
  const button = byId("search-button");
  const error = byId("error");
  error.hidden = true;
  button.disabled = true;
  byId("search-form").setAttribute("aria-busy", "true");
  const previousStatus = byId("result-count").textContent;
  byId("result-count").textContent = "検索中…";
  try {
    const chosen = filters();
    let response;
    if (mode === "part") {
      const part = parts[Number(byId("part-select").value)];
      if (!part || byId("part-select").value === "") throw new Error("登録済み部品を選んでください。");
      response = await api("/api/search/part", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...chosen, part_id: part.part_id, revision: part.revision }),
      });
    } else {
      const file = byId("step-file").files[0];
      if (!file) throw new Error("STEPファイルを選んでください。");
      const body = new FormData();
      body.append("file", file);
      body.append("filters_json", JSON.stringify(chosen));
      response = await api("/api/search/step", { method: "POST", body });
    }
    const data = await response.json();
    renderQuery(data);
    renderResults(data);
  } catch (exception) {
    error.textContent = exception.message;
    error.hidden = false;
    byId("result-count").textContent = previousStatus;
  } finally {
    button.disabled = false;
    byId("search-form").removeAttribute("aria-busy");
  }
}

byId("search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!byId("search-button").disabled) void runSearch();
});

async function initialize() {
  try {
    const data = await (await api("/api/catalog")).json();
    parts = data.parts;
    surfaces.push(...data.surfaces);
    byId("dataset-label").textContent = data.demo ? "合成デモデータ" : "ローカルカタログ";
    byId("catalog-count").textContent = parts.length + " 件";
    const options = parts.map((part, i) => {
      const option = el("option", idLabel(part) + (part.description ? " — " + part.description : ""));
      option.value = String(i);
      return option;
    });
    const empty = el("option", parts.length ? "部品を選択" : "登録されている部品がありません");
    empty.value = "";
    byId("part-select").replaceChildren(empty, ...options);
    for (const material of data.materials) byId("material").append(el("option", material));
    const demo = data.demo ? parts.findIndex((part) => part.part_id === "COL-110") : -1;
    if (demo >= 0 && mode === "part") {
      byId("part-select").value = String(demo);
      void runSearch();
    }
  } catch (error) {
    byId("error").textContent = error.message;
    byId("error").hidden = false;
  }
}
void initialize();
