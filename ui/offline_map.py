"""
Mapa w 100% OFFLINE (zero kafelków z internetu, zero CDN, zero zewn. skryptów).
Renderuje sieć ulic Warszawy bezpośrednio z lokalnego grafu OpenStreetMap (data/map/area.graphml)
na interaktywnym HTML5 <canvas> z obsługą przesuwania, powiększania (mysz i dotyk),
skali metrycznej, pełnego ekranu, podpowiedzi oraz animowanych kierunków ewakuacji.
"""
import csv
import functools
import json
from typing import Any

from core.config import BBOX, DATA, MAP_CENTER
from tools.routing import get_router

# Przybliżony przebieg Wisły po wschodniej stronie obszaru (dla czytelnej orientacji na mapie)
_VISTULA_POLY = [
    [52.244, 21.033], [52.240, 21.038], [52.236, 21.042],
    [52.232, 21.045], [52.226, 21.048], [52.218, 21.052], [52.210, 21.055],
]

# Najważniejsze etykiety orientacyjne pokazywane zawsze; pozostałe po przybliżeniu
_MAJOR_LABELS = {
    "Plac Politechniki", "Pole Mokotowskie", "Plac Konstytucji", "Plac Zbawiciela",
    "Plac Trzech Krzyży", "Pałac Kultury i Nauki", "Nowy Świat", "Tamka", "Solec",
    "Most Poniatowskiego", "Hoża", "Koszykowa", "Marszałkowska", "Aleje Jerozolimskie",
    "Świętokrzyska", "Uniwersytet Warszawski", "Dworzec Warszawa Centralna",
}


@functools.lru_cache(maxsize=1)
def _static_basemap_json() -> str:
    """Pakuje lokalny graf ulic OSM + etykiety orientacyjne raz do kompaktowego JSON-a."""
    router = get_router()
    G = router.G
    seen: set[tuple[str, str]] = set()
    streets: list[int] = []
    bridges: list[int] = []
    # kwantyzacja do całkowitych 1e-5 stopnia (~1 m) dla bardzo lekkiego przesyłu i szybkiego rysowania
    lon0, lat0, _, _ = BBOX

    def q_lat(v: float) -> int:
        return round((v - lat0) * 100_000)

    def q_lon(v: float) -> int:
        return round((v - lon0) * 100_000)

    for u, v, d in G.edges(data=True):
        key = (u, v) if u < v else (v, u)
        if key in seen:
            continue
        seen.add(key)
        nu, nv = G.nodes[u], G.nodes[v]
        coords = (q_lat(nu["lat"]), q_lon(nu["lon"]), q_lat(nv["lat"]), q_lon(nv["lon"]))
        if d.get("bridge"):
            bridges.extend(coords)
        else:
            streets.extend(coords)

    labels = []
    lm_path = DATA / "landmarks.csv"
    if lm_path.exists():
        with open(lm_path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                name = (row.get("name") or "").strip()
                if not name:
                    continue
                labels.append({
                    "n": name,
                    "lat": round(float(row["lat"]), 5),
                    "lon": round(float(row["lon"]), 5),
                    "maj": 1 if name in _MAJOR_LABELS else 0,
                })

    parks = []
    sh_path = DATA / "shelters_osm.csv"
    if sh_path.exists():
        with open(sh_path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row.get("type") == "open_space":
                    cap = float(row.get("capacity") or 2000)
                    rad = max(35, min(220, int((cap * 2 / 3.14) ** 0.5 * 0.65)))
                    parks.append({
                        "n": row["name"],
                        "lat": round(float(row["lat"]), 5),
                        "lon": round(float(row["lon"]), 5),
                        "r": rad,
                    })

    return json.dumps({
        "lat0": lat0, "lon0": lon0,
        "bbox": list(BBOX),
        "streets": streets, "bridges": bridges,
        "labels": labels, "parks": parks,
        "river": _VISTULA_POLY,
    }, ensure_ascii=False, separators=(",", ":"))


def build_offline_map_html(
    *,
    hazards: list[dict[str, Any]],
    shelters: list[dict[str, Any]],
    routes: list[dict[str, Any]],
    markers: list[dict[str, Any]],
    critical: list[dict[str, Any]] | None = None,
    heat: list[list[float]] | None = None,
    height: int = 680,
    fit_points: list[list[float]] | None = None,
    center: tuple[float, float] = MAP_CENTER,
) -> str:
    """Zwraca w pełni samodzielny dokument HTML (zero URL-i http/https) z interaktywną mapą offline."""
    basemap = _static_basemap_json()
    overlay = json.dumps({
        "hazards": hazards,
        "shelters": shelters,
        "routes": routes,
        "markers": markers,
        "critical": critical or [],
        "heat": heat or [],
        "fit": fit_points or [],
        "center": [center[0], center[1]],
    }, ensure_ascii=False, separators=(",", ":"))

    return f"""<!DOCTYPE html>
<html lang="pl"><head><meta charset="utf-8">
<style>
*{{box-sizing:border-box;margin:0;padding:0;font-family:system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif}}
html,body,#wrap{{width:100%;height:100%;overflow:hidden;background:#eef2f5;user-select:none;-webkit-user-select:none}}
#wrap{{position:relative;border:1px solid #cbd5e1;border-radius:10px}}
canvas{{display:block;width:100%;height:100%;cursor:grab;touch-action:none}}
canvas.drag{{cursor:grabbing}}
.badge-off{{position:absolute;top:10px;left:10px;background:rgba(15,23,42,.88);color:#e2e8f0;
  padding:5px 10px;border-radius:8px;font-size:12px;font-weight:700;letter-spacing:.2px;pointer-events:none;
  box-shadow:0 2px 6px rgba(0,0,0,.25)}}
.badge-off span{{color:#4ade80}}
.ctrls{{position:absolute;top:10px;right:10px;display:flex;flex-direction:column;gap:5px}}
.ctrls button{{width:34px;height:34px;border:1px solid #cbd5e1;border-radius:8px;background:rgba(255,255,255,.94);
  font-size:17px;font-weight:800;color:#0f172a;cursor:pointer;box-shadow:0 2px 5px rgba(0,0,0,.15)}}
.ctrls button:hover{{background:#f1f5f9}}
.scale{{position:absolute;bottom:10px;left:10px;background:rgba(255,255,255,.88);padding:3px 8px;
  border-radius:6px;font-size:11px;font-weight:700;color:#1e293b;border:1px solid #cbd5e1;pointer-events:none}}
.scale-bar{{height:4px;background:#1e293b;margin-top:2px;border-radius:2px}}
.tip{{position:absolute;bottom:10px;right:10px;max-width:65%;background:rgba(15,23,42,.93);color:#f8fafc;
  padding:8px 12px;border-radius:8px;font-size:12.5px;line-height:1.35;pointer-events:none;
  box-shadow:0 4px 12px rgba(0,0,0,.3);display:none}}
</style></head>
<body>
<div id="wrap">
  <canvas id="c"></canvas>
  <div class="badge-off"><span>●</span> MAPA 100% OFFLINE · lokalny graf OSM</div>
  <div class="ctrls">
    <button id="zi" title="Przybliż">+</button>
    <button id="zo" title="Oddal">−</button>
    <button id="zf" title="Dopasuj widok">⌖</button>
    <button id="fs" title="Pełny ekran">⛶</button>
  </div>
  <div class="scale"><div id="stxt">200 m</div><div id="sbar" class="scale-bar" style="width:60px"></div></div>
  <div id="tip" class="tip"></div>
</div>
<script>
const BASE = {basemap};
const DATA = {overlay};
const canvas = document.getElementById("c");
const ctx = canvas.getContext("2d");
const wrap = document.getElementById("wrap");
const tipEl = document.getElementById("tip");
const stxt = document.getElementById("stxt");
const sbar = document.getElementById("sbar");

const COS_LAT = Math.cos(52.227 * Math.PI / 180);
const M_PER_LAT = 111132;
const M_PER_LON = 111320 * COS_LAT;

// Lokalna projekcja metryczna względem środka obszaru
const REF_LAT = DATA.center[0], REF_LON = DATA.center[1];
function ll2m(lat, lon) {{
  return [(lon - REF_LON) * M_PER_LON, -(lat - REF_LAT) * M_PER_LAT];
}}

// Rozpakuj odcinki ulic do Float32Array (szybkie rysowanie 20k odcinków)
function unpackSegs(arr) {{
  const out = new Float32Array(arr.length);
  for (let i = 0; i < arr.length; i += 4) {{
    const p1 = ll2m(BASE.lat0 + arr[i] / 100000, BASE.lon0 + arr[i + 1] / 100000);
    const p2 = ll2m(BASE.lat0 + arr[i + 2] / 100000, BASE.lon0 + arr[i + 3] / 100000);
    out[i] = p1[0]; out[i + 1] = p1[1]; out[i + 2] = p2[0]; out[i + 3] = p2[1];
  }}
  return out;
}}
const STREETS = unpackSegs(BASE.streets);
const BRIDGES = unpackSegs(BASE.bridges);
const RIVER = BASE.river.map(p => ll2m(p[0], p[1]));
const PARKS = BASE.parks.map(p => ({{...p, m: ll2m(p.lat, p.lon)}}));
const LABELS = BASE.labels.map(p => ({{...p, m: ll2m(p.lat, p.lon)}}));
const HAZARDS = DATA.hazards.map(h => ({{...h, m: ll2m(h.lat, h.lon)}}));
const SHELTERS = DATA.shelters.map(s => ({{...s, m: ll2m(s.lat, s.lon)}}));
const CRITICAL = DATA.critical.map(c => ({{...c, m: ll2m(c.lat, c.lon)}}));
const HEAT = DATA.heat.map(h => ({{m: ll2m(h[0], h[1]), w: h[2]}}));
const ROUTES = DATA.routes.map(r => ({{...r, pts: r.points.map(p => ll2m(p[0], p[1]))}}));
const MARKERS = DATA.markers.map(mk => ({{...mk, m: ll2m(mk.lat, mk.lon)}}));

let W = 800, H = {height}, DPR = window.devicePixelRatio || 1;
let camX = 0, camY = 0, ppm = 0.24; // pixels per meter
let bgCanvas = document.createElement("canvas");
let bgCtx = bgCanvas.getContext("2d");
let bgDirty = true;
let hitItems = [];

function m2s(mx, my) {{
  return [(mx - camX) * ppm + W / 2, (my - camY) * ppm + H / 2];
}}

function fitView() {{
  let pts = DATA.fit.map(p => ll2m(p[0], p[1]));
  if (pts.length < 2) {{
    const [lonMin, latMin, lonMax, latMax] = BASE.bbox;
    pts = [ll2m(latMin + 0.002, lonMin + 0.004), ll2m(latMax - 0.002, lonMax - 0.004)];
  }}
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
  for (const [x, y] of pts) {{
    if (x < minX) minX = x; if (x > maxX) maxX = x;
    if (y < minY) minY = y; if (y > maxY) maxY = y;
  }}
  camX = (minX + maxX) / 2;
  camY = (minY + maxY) / 2;
  const spanX = Math.max(260, maxX - minX);
  const spanY = Math.max(260, maxY - minY);
  ppm = Math.min((W * 0.78) / spanX, (H * 0.78) / spanY);
  ppm = Math.max(0.08, Math.min(2.6, ppm));
  bgDirty = true;
}}

function resize() {{
  W = wrap.clientWidth || 800;
  H = wrap.clientHeight || {height};
  DPR = window.devicePixelRatio || 1;
  canvas.width = Math.round(W * DPR);
  canvas.height = Math.round(H * DPR);
  bgCanvas.width = canvas.width;
  bgCanvas.height = canvas.height;
  bgDirty = true;
}}

function drawBackground() {{
  const c = bgCtx;
  c.save();
  c.setTransform(DPR, 0, 0, DPR, 0, 0);
  c.fillStyle = "#eef2f5";
  c.fillRect(0, 0, W, H);

  // Wisła (pas wody na wschodzie)
  if (RIVER.length >= 2) {{
    c.beginPath();
    RIVER.forEach(([mx, my], idx) => {{
      const [sx, sy] = m2s(mx, my);
      if (idx === 0) c.moveTo(sx, sy); else c.lineTo(sx, sy);
    }});
    c.strokeStyle = "#bfdbfe";
    c.lineWidth = Math.max(24, 340 * ppm);
    c.lineCap = "round";
    c.lineJoin = "round";
    c.stroke();
  }}

  // Parki i skwery
  c.fillStyle = "rgba(187, 247, 208, 0.65)";
  for (const pk of PARKS) {{
    const [sx, sy] = m2s(pk.m[0], pk.m[1]);
    const sr = pk.r * ppm;
    if (sx + sr < 0 || sx - sr > W || sy + sr < 0 || sy - sr > H) continue;
    c.beginPath();
    c.arc(sx, sy, sr, 0, Math.PI * 2);
    c.fill();
  }}

  // Sieć ulic z grafu OSM
  c.beginPath();
  for (let i = 0; i < STREETS.length; i += 4) {{
    const x1 = (STREETS[i] - camX) * ppm + W / 2;
    const y1 = (STREETS[i + 1] - camY) * ppm + H / 2;
    const x2 = (STREETS[i + 2] - camX) * ppm + W / 2;
    const y2 = (STREETS[i + 3] - camY) * ppm + H / 2;
    if ((x1 < -50 && x2 < -50) || (x1 > W + 50 && x2 > W + 50) ||
        (y1 < -50 && y2 < -50) || (y1 > H + 50 && y2 > H + 50)) continue;
    c.moveTo(x1, y1);
    c.lineTo(x2, y2);
  }}
  c.strokeStyle = ppm > 0.5 ? "#cbd5e1" : "#d6dde6";
  c.lineWidth = Math.max(0.9, Math.min(3.0, ppm * 3.8));
  c.stroke();

  // Mosty
  if (BRIDGES.length) {{
    c.beginPath();
    for (let i = 0; i < BRIDGES.length; i += 4) {{
      const [x1, y1] = m2s(BRIDGES[i], BRIDGES[i + 1]);
      const [x2, y2] = m2s(BRIDGES[i + 2], BRIDGES[i + 3]);
      c.moveTo(x1, y1); c.lineTo(x2, y2);
    }}
    c.strokeStyle = "#94a3b8";
    c.lineWidth = Math.max(1.8, Math.min(4.5, ppm * 5.2));
    c.stroke();
  }}

  // Heatmapa obciążenia tras
  for (const h of HEAT) {{
    const [sx, sy] = m2s(h.m[0], h.m[1]);
    const sr = Math.max(10, 26 * ppm);
    const alpha = Math.min(0.45, 0.08 + h.w / 450);
    const g = c.createRadialGradient(sx, sy, 1, sx, sy, sr);
    g.addColorStop(0, `rgba(239, 68, 68, ${{alpha}})`);
    g.addColorStop(1, "rgba(239, 68, 68, 0)");
    c.fillStyle = g;
    c.beginPath();
    c.arc(sx, sy, sr, 0, Math.PI * 2);
    c.fill();
  }}

  // Etykiety ulic i obiektów (bez nakładania się)
  const placed = [];
  c.font = "600 11px system-ui, sans-serif";
  c.textAlign = "center";
  c.textBaseline = "middle";
  for (const lb of LABELS) {{
    if (!lb.maj && ppm < 0.45) continue;
    const [sx, sy] = m2s(lb.m[0], lb.m[1]);
    if (sx < 20 || sx > W - 20 || sy < 20 || sy > H - 20) continue;
    const tw = c.measureText(lb.n).width + 12;
    if (placed.some(b => Math.abs(b[0] - sx) < (b[2] + tw) / 2 && Math.abs(b[1] - sy) < 16)) continue;
    placed.push([sx, sy, tw]);
    c.lineWidth = 3;
    c.strokeStyle = "rgba(255,255,255,0.88)";
    c.strokeText(lb.n, sx, sy);
    c.fillStyle = lb.maj ? "#334155" : "#64748b";
    c.fillText(lb.n, sx, sy);
  }}

  // Skala metryczna
  const targetPx = 75;
  const rawM = targetPx / ppm;
  const nice = [20, 50, 100, 200, 500, 1000, 2000].find(v => v >= rawM) || 2000;
  stxt.textContent = nice >= 1000 ? (nice / 1000) + " km" : nice + " m";
  sbar.style.width = Math.round(nice * ppm) + "px";

  c.restore();
  bgDirty = false;
}}

let dashOffset = 0;
function drawFrame() {{
  if (bgDirty) drawBackground();
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.drawImage(bgCanvas, 0, 0);
  ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
  hitItems = [];

  // 1. Strefy zagrożenia (ZAKAZ PRZEJŚCIA + pierścień zakazu podziemi przy skażeniu)
  for (const h of HAZARDS) {{
    const [sx, sy] = m2s(h.m[0], h.m[1]);
    if (h.ban_radius_m) {{
      const br = h.ban_radius_m * ppm;
      ctx.save();
      ctx.beginPath();
      ctx.arc(sx, sy, br, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(123, 44, 191, 0.08)";
      ctx.fill();
      ctx.setLineDash([7, 7]);
      ctx.strokeStyle = "#7b2cbf";
      ctx.lineWidth = 2;
      ctx.stroke();
      ctx.restore();
    }}
    const r = h.radius_m * ppm;
    ctx.save();
    ctx.beginPath();
    ctx.arc(sx, sy, r, 0, Math.PI * 2);
    ctx.fillStyle = h.fill || "rgba(230, 57, 70, 0.32)";
    ctx.fill();
    ctx.setLineDash([6, 4]);
    ctx.strokeStyle = h.color || "#d00000";
    ctx.lineWidth = 3;
    ctx.stroke();
    ctx.restore();
    ctx.font = "20px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(h.icon || "⚠️", sx, sy);
    hitItems.push({{x: sx, y: sy, r: Math.max(18, r), prio: 1, tip: h.label}});
  }}

  // 2. Infrastruktura krytyczna
  for (const cr of CRITICAL) {{
    const [sx, sy] = m2s(cr.m[0], cr.m[1]);
    if (sx < -10 || sx > W + 10 || sy < -10 || sy > H + 10) continue;
    ctx.beginPath();
    ctx.arc(sx, sy, 4.5, 0, Math.PI * 2);
    ctx.fillStyle = "#64748b";
    ctx.fill();
    ctx.strokeStyle = "#fff";
    ctx.lineWidth = 1.2;
    ctx.stroke();
    hitItems.push({{x: sx, y: sy, r: 9, prio: 2, tip: "Infrastruktura krytyczna: " + cr.name}});
  }}

  // 3. Schrony (statyczna mapa offline OSM)
  for (const s of SHELTERS) {{
    const [sx, sy] = m2s(s.m[0], s.m[1]);
    if (sx < -15 || sx > W + 15 || sy < -15 || sy > H + 15) continue;
    const isMetro = s.kind === "metro";
    const rad = isMetro ? 10 : (ppm > 0.35 ? 7 : 5);
    ctx.beginPath();
    ctx.arc(sx, sy, rad, 0, Math.PI * 2);
    ctx.fillStyle = s.color || "#16a34a";
    ctx.fill();
    ctx.strokeStyle = "#fff";
    ctx.lineWidth = 2;
    ctx.stroke();
    if (isMetro || ppm > 0.35) {{
      ctx.fillStyle = "#fff";
      ctx.font = isMetro ? "900 11px system-ui, sans-serif" : "800 9px system-ui, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(isMetro ? "M" : "P", sx, sy + 0.5);
    }}
    hitItems.push({{x: sx, y: sy, r: rad + 5, prio: 3, tip: s.tooltip}});
  }}

  // 4. Animowane trasy ewakuacji (z wyraźnymi strzałkami kierunku)
  dashOffset = (dashOffset - 0.9) % 28;
  for (const rt of ROUTES) {{
    if (rt.pts.length < 2) continue;
    const scr = rt.pts.map(([mx, my]) => m2s(mx, my));
    // biała obwódka dla kontrastu
    ctx.save();
    ctx.beginPath();
    scr.forEach(([x, y], i) => i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y));
    ctx.strokeStyle = "rgba(255,255,255,0.9)";
    ctx.lineWidth = 9;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.stroke();
    // główna linia koloru
    ctx.strokeStyle = rt.color || "#0077b6";
    ctx.lineWidth = 5.5;
    ctx.stroke();
    // animowane żółte impulsy kierunku
    ctx.setLineDash([10, 18]);
    ctx.lineDashOffset = dashOffset;
    ctx.strokeStyle = "#ffd60a";
    ctx.lineWidth = 3.2;
    ctx.stroke();
    ctx.restore();

    // groty strzałek co ~75 px wzdłuż trasy
    let acc = 30;
    for (let i = 0; i < scr.length - 1; i++) {{
      const [x1, y1] = scr[i], [x2, y2] = scr[i + 1];
      const seg = Math.hypot(x2 - x1, y2 - y1);
      acc += seg;
      if (acc >= 75 && seg > 6) {{
        acc = 0;
        const ang = Math.atan2(y2 - y1, x2 - x1);
        const mx = (x1 + x2) / 2, my = (y1 + y2) / 2;
        ctx.save();
        ctx.translate(mx, my);
        ctx.rotate(ang);
        ctx.beginPath();
        ctx.moveTo(7, 0);
        ctx.lineTo(-5, -5);
        ctx.lineTo(-5, 5);
        ctx.closePath();
        ctx.fillStyle = "#0f172a";
        ctx.fill();
        ctx.strokeStyle = "#ffd60a";
        ctx.lineWidth = 1.2;
        ctx.stroke();
        ctx.restore();
      }}
      if (i % 2 === 0) hitItems.push({{x: (x1 + x2) / 2, y: (y1 + y2) / 2, r: 10, prio: 4, tip: rt.tooltip}});
    }}
  }}

  // 5. Etykiety start / cel / zostań w budynku
  ctx.font = "800 11.5px system-ui, sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  for (const mk of MARKERS) {{
    const [sx, sy] = m2s(mk.m[0], mk.m[1]);
    if (mk.halo_m) {{
      ctx.beginPath();
      ctx.arc(sx, sy, Math.max(18, mk.halo_m * ppm), 0, Math.PI * 2);
      ctx.fillStyle = mk.bg + "33";
      ctx.fill();
      ctx.strokeStyle = mk.bg;
      ctx.lineWidth = 2;
      ctx.stroke();
    }}
    const padX = 8, hBox = 22;
    const wBox = ctx.measureText(mk.text).width + padX * 2;
    ctx.save();
    ctx.fillStyle = mk.bg || "#0f172a";
    ctx.strokeStyle = "#ffffff";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.roundRect(sx - wBox / 2, sy - hBox / 2, wBox, hBox, 11);
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = "#ffffff";
    ctx.fillText(mk.text, sx, sy + 0.5);
    ctx.restore();
    hitItems.push({{x: sx, y: sy, r: Math.max(wBox / 2, 16), prio: 5, tip: mk.tooltip}});
  }}

  if (ROUTES.length > 0) requestAnimationFrame(drawFrame);
}}

function renderOnce() {{
  if (ROUTES.length === 0) drawFrame();
}}

// Interakcja: przeciąganie, kółko myszy, dotyk i podpowiedzi
let dragging = false, lastX = 0, lastY = 0, pinchDist = 0;

function zoomAt(factor, sx, sy) {{
  const oldPpm = ppm;
  ppm = Math.max(0.08, Math.min(3.5, ppm * factor));
  const dx = sx - W / 2, dy = sy - H / 2;
  camX += dx / oldPpm - dx / ppm;
  camY += dy / oldPpm - dy / ppm;
  bgDirty = true;
  renderOnce();
}}

function showTip(sx, sy) {{
  let best = null;
  for (const it of hitItems) {{
    const d = Math.hypot(it.x - sx, it.y - sy);
    if (d <= it.r) {{
      if (!best || it.prio > best.prio || (it.prio === best.prio && d < best.d)) best = {{...it, d}};
    }}
  }}
  if (best && best.tip) {{
    tipEl.textContent = best.tip;
    tipEl.style.display = "block";
  }} else {{
    tipEl.style.display = "none";
  }}
}}

canvas.addEventListener("mousedown", e => {{
  dragging = true; lastX = e.clientX; lastY = e.clientY;
  canvas.classList.add("drag");
}});
window.addEventListener("mouseup", () => {{ dragging = false; canvas.classList.remove("drag"); }});
window.addEventListener("mousemove", e => {{
  const rect = canvas.getBoundingClientRect();
  if (dragging) {{
    camX -= (e.clientX - lastX) / ppm;
    camY -= (e.clientY - lastY) / ppm;
    lastX = e.clientX; lastY = e.clientY;
    bgDirty = true;
    renderOnce();
  }} else {{
    showTip(e.clientX - rect.left, e.clientY - rect.top);
  }}
}});
canvas.addEventListener("wheel", e => {{
  e.preventDefault();
  const rect = canvas.getBoundingClientRect();
  zoomAt(e.deltaY < 0 ? 1.18 : 1 / 1.18, e.clientX - rect.left, e.clientY - rect.top);
}}, {{passive: false}});

canvas.addEventListener("touchstart", e => {{
  if (e.touches.length === 1) {{
    dragging = true; lastX = e.touches[0].clientX; lastY = e.touches[0].clientY;
    const rect = canvas.getBoundingClientRect();
    showTip(lastX - rect.left, lastY - rect.top);
  }} else if (e.touches.length === 2) {{
    dragging = false;
    pinchDist = Math.hypot(e.touches[0].clientX - e.touches[1].clientX, e.touches[0].clientY - e.touches[1].clientY);
  }}
}}, {{passive: true}});
canvas.addEventListener("touchmove", e => {{
  if (e.touches.length === 1 && dragging) {{
    camX -= (e.touches[0].clientX - lastX) / ppm;
    camY -= (e.touches[0].clientY - lastY) / ppm;
    lastX = e.touches[0].clientX; lastY = e.touches[0].clientY;
    bgDirty = true;
    renderOnce();
  }} else if (e.touches.length === 2) {{
    const d = Math.hypot(e.touches[0].clientX - e.touches[1].clientX, e.touches[0].clientY - e.touches[1].clientY);
    if (pinchDist > 0) zoomAt(d / pinchDist, W / 2, H / 2);
    pinchDist = d;
  }}
}}, {{passive: true}});
canvas.addEventListener("touchend", () => {{ dragging = false; pinchDist = 0; }});

document.getElementById("zi").onclick = () => zoomAt(1.3, W / 2, H / 2);
document.getElementById("zo").onclick = () => zoomAt(1 / 1.3, W / 2, H / 2);
document.getElementById("zf").onclick = () => {{ fitView(); renderOnce(); }};
document.getElementById("fs").onclick = () => {{
  if (!document.fullscreenElement) wrap.requestFullscreen?.();
  else document.exitFullscreen?.();
}};
window.addEventListener("resize", () => {{ resize(); renderOnce(); }});

resize();
fitView();
drawFrame();
</script>
</body></html>"""
