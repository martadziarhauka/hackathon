"""
Panel operatora: mapa sytuacji, komunikaty wizualne (piktogramy), symulacja i czarna skrzynka.
Czyta tę samą lokalną bazę co agent.

    streamlit run ui/dashboard.py
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import folium  # noqa: E402
import streamlit as st  # noqa: E402
import streamlit.components.v1 as components  # noqa: E402
from folium.plugins import HeatMap  # noqa: E402

from agent.blackbox import tail  # noqa: E402
from audio.templates import ICONS  # noqa: E402
from core.config import MAP_CENTER, MAP_ZOOM, OUTPUTS  # noqa: E402
from core.db import ensure_db, get_conn  # noqa: E402
from core.scenarios import HAZARDS, THREATS  # noqa: E402

st.set_page_config(page_title="Koordynator Ewakuacji", page_icon="🚨", layout="wide")
ensure_db()

HAZARD_COLORS = {"strike": "#1b1b1b", "fire": "#e63946", "collapse": "#8d6e63", "uxo": "#f4a261",
                 "chemical": "#7b2cbf"}
PHASE = {"alarm": ("ALARM", "#d00000"), "all_clear": ("ALARM ODWOŁANY", "#2b9348"), "none": ("SPOKÓJ", "#457b9d")}


@st.cache_resource
def router():
    from tools.routing import get_router
    return get_router()


def q(sql, *args):
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(sql, args)]


alert = q("SELECT * FROM alert_state WHERE id = 1")[0]
shelters = q("SELECT * FROM shelters")
hazards = q("SELECT * FROM hazards WHERE active = 1")
groups = q("SELECT * FROM groups")
critical = q("SELECT * FROM critical_sites")
broadcasts = q("SELECT * FROM broadcasts ORDER BY id DESC LIMIT 20")

# ── Nagłówek ──────────────────────────────────────────────────────────────
label, color = PHASE.get(alert["phase"], PHASE["none"])
threat = THREATS.get(alert["threat"] or "", {}).get("label", "")
outage = " · BRAK PRĄDU" if alert["power_outage"] else ""
st.markdown(f"<div style='background:{color};color:white;padding:14px 20px;border-radius:8px;"
            f"font-size:28px;font-weight:800'>🚨 {label} {('– ' + threat) if threat else ''}{outage}</div>",
            unsafe_allow_html=True)

in_shelters = sum(g["people"] for g in groups if g["decision"] == "shelter" and g["status"] == "assigned")
stay = sum(g["people"] for g in groups if g["decision"] in ("stay_in_place", "stay_sealed") and g["status"] == "assigned")
c1, c2, c3, c4 = st.columns(4)
c1.metric("Osoby kierowane do schronów", in_shelters)
c2.metric("Osoby: zostań w budynku", stay)
c3.metric("Aktywne strefy zagrożenia", len(hazards))
full = sum(1 for s in shelters if s["type"] != "open_space" and (s["status"] != "open" or s["occupancy"] >= s["capacity"]))
c4.metric("Schrony pełne / zamknięte", full)

left, right = st.columns([3, 2])

# ── Mapa ──────────────────────────────────────────────────────────────────
with left:
    m = folium.Map(location=MAP_CENTER, zoom_start=MAP_ZOOM, tiles="OpenStreetMap")
    # obciążenie ulic (mapa cieplna tłoku)
    r = router()
    heat = []
    with get_conn() as conn:
        for row in conn.execute("SELECT u, v, people FROM edge_load WHERE people > 0"):
            mid = r._edge_mid.get((row["u"], row["v"]))
            if mid:
                heat.append([mid[0], mid[1], row["people"]])
    if heat:
        HeatMap(heat, radius=12, blur=10, name="Tłok na ulicach").add_to(m)

    for h in hazards:
        folium.Circle([h["lat"], h["lon"]], radius=h["radius_m"], color=HAZARD_COLORS.get(h["type"], "red"),
                      fill=True, fill_opacity=0.35,
                      tooltip=f"{HAZARDS[h['type']]['label']}: {h['location']}").add_to(m)
    for c in critical:
        folium.CircleMarker([c["lat"], c["lon"]], radius=6, color="#555", fill=True,
                            tooltip=f"Infrastruktura krytyczna: {c['name']}").add_to(m)
    for s in shelters:
        if s["type"] == "open_space":
            continue
        fill = s["occupancy"] / s["capacity"] if s["capacity"] else 1
        col = "gray" if s["status"] == "closed" else "red" if fill >= 1 or s["status"] == "full" \
            else "orange" if fill > 0.7 else "green"
        icon = "train" if s["kind"] == "metro" else "car" if s["kind"] == "parking" else "home"
        folium.Marker([s["lat"], s["lon"]], icon=folium.Icon(color=col, icon=icon, prefix="fa"),
                      tooltip=f"{s['name']} – {s['occupancy']}/{s['capacity']} ({s['status']})"
                              + (" ♿" if s["step_free"] else "")
                              + (f" ⚠ blisko: {s['near_critical']}" if s["near_critical"] else "")).add_to(m)
    palette = ["#1d3557", "#2a9d8f", "#e76f51", "#6a4c93", "#0077b6", "#f77f00", "#386641"]
    for g in groups:
        if g["status"] != "assigned":
            continue
        col = palette[(g["shelter_id"] or 0) % len(palette)]
        route = json.loads(g["route"] or "[]")
        if route:
            folium.PolyLine(route, color=col, weight=5, opacity=0.8).add_to(m)
        marker = "♿" if g["step_free"] else "👥"
        tip = f"Grupa {g['id']} ({g['people']} os.) – {g['decision']}: {g['reason'] or ''}"
        folium.Marker([g["lat"], g["lon"]], tooltip=tip[:300],
                      icon=folium.DivIcon(html=f"<div style='font-size:22px'>{marker}</div>")).add_to(m)
    components.html(m._repr_html_(), height=620)

# ── Komunikaty wizualne (dla osób niesłyszących) ─────────────────────────
with right:
    st.subheader("Komunikat na ekranach")
    if broadcasts:
        b = broadcasts[0]
        bg = {"alarm": "#d00000", "stay": "#e85d04", "chemical": "#7b2cbf", "all_clear": "#2b9348"}.get(b["kind"], "#333")
        steps = json.loads(b["steps"] or "[]")
        rows = "".join(f"<div style='display:flex;align-items:center;border-bottom:2px solid #333;padding:8px 0'>"
                       f"<div style='font-size:30px;font-weight:900;color:#ffd60a;width:42px'>{i + 1}</div>"
                       f"<div style='font-size:44px;width:80px;text-align:center'>{ICONS.get(s['icon'], '•')}</div>"
                       f"<div style='font-size:22px;font-weight:700'>{s['text']}</div></div>"
                       for i, s in enumerate(steps))
        st.markdown(f"<div style='background:#000;color:#fff;border-radius:8px;overflow:hidden'>"
                    f"<div style='background:{bg};font-size:26px;font-weight:900;padding:10px 14px'>"
                    f"🚨 Sektor: {b['sector'] or '-'} · {b['language'].upper()}</div>"
                    f"<div style='padding:4px 14px'>{rows}</div></div>", unsafe_allow_html=True)
        with st.expander("Źródła komunikatu"):
            for s in json.loads(b["sources"] or "[]"):
                st.caption(s)
        visual = OUTPUTS / f"komunikat_{b['id']}.html"
        if visual.exists():
            st.caption(f"Pełnoekranowa wersja: {visual}")
    else:
        st.info("Brak nadanych komunikatów.")

    st.subheader("Ostatnie komunikaty")
    for b in broadcasts[:8]:
        st.write(f"**#{b['id']}** {b['created_at'][11:16]} · {b['sector']} · {b['kind']} – {b['text'][:110]}…")

# ── Rodziny, symulacja, czarna skrzynka ───────────────────────────────────
t1, t2, t3, t4 = st.tabs(["Schrony", "Rodziny", "Symulacja „przed i po”", "Czarna skrzynka"])
with t1:
    st.dataframe([{"schron": s["name"], "rodzaj": s["kind"], "zapełnienie": f"{s['occupancy']}/{s['capacity']}",
                   "status": s["status"], "bez schodów": "tak" if s["step_free"] else "nie",
                   "blisko infrastruktury krytycznej": s["near_critical"] or ""}
                  for s in shelters if s["type"] != "open_space"], use_container_width=True)
with t2:
    from tools.families import unaccompanied_minors
    minors = unaccompanied_minors()["unaccompanied_minors"]
    if minors:
        st.error(f"Dzieci bez opiekuna: {len(minors)}")
        st.dataframe(minors, use_container_width=True)
    people = q("SELECT p.name, p.age, s.name AS schron, p.condition FROM people p "
               "LEFT JOIN shelters s ON s.id = p.shelter_id ORDER BY p.id DESC")
    st.dataframe(people, use_container_width=True)
with t3:
    sim = OUTPUTS / "simulation.json"
    if sim.exists():
        data = json.loads(sim.read_text(encoding="utf-8"))
        a, b = data["results"]
        st.caption(f"{data['params']['people']} osób, zagrożenie: {data['params']['threat']}")
        st.table({"": ["Przepełnione schrony", "Osoby bez miejsca w schronie", "Maks. zapełnienie [%]",
                       "Średni czas dojścia [min]", "Grupy z wózkiem wysłane tam, gdzie nie wejdą"],
                  "Zwykła mapa": [a["overcrowded_shelters"], a["people_without_place_at_shelter"],
                                  a["max_fill_percent"], a["mean_walk_min"],
                                  a["wheelchair_groups_sent_where_they_cannot_enter"]],
                  "Nasz agent": [b["overcrowded_shelters"], b["people_without_place_at_shelter"],
                                 b["max_fill_percent"], b["mean_walk_min"],
                                 b["wheelchair_groups_sent_where_they_cannot_enter"]]})
    else:
        st.info("Uruchom: python scripts/simulate.py")
with t4:
    for e in reversed(tail(40)):
        st.text(f"{e['time'][11:]} {e['kind']:<13} {json.dumps({k: v for k, v in e.items() if k not in ('time', 'kind', 'session')}, ensure_ascii=False)[:220]}")

# ── Automatyczne odświeżanie ──────────────────────────────────────────────
if st.sidebar.checkbox("Odświeżaj co 5 s", value=True):
    time.sleep(5)
    st.rerun()
