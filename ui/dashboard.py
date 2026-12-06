"""
Panel administratora / koordynatora: mapa na żywo z kierunkami ewakuacji, centrum dowodzenia
(AI + szybkie akcje), komunikaty wizualne, mieszkańcy, rodziny, symulacja i czarna skrzynka.
Czyta i zapisuje tę samą lokalną bazę co agent ACP i strona użytkownika na telefonie.

    streamlit run ui/dashboard.py --server.address 0.0.0.0
"""
import html
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import folium  # noqa: E402
import streamlit as st  # noqa: E402
import streamlit.components.v1 as components  # noqa: E402
from folium.plugins import AntPath, Fullscreen, HeatMap, MarkerCluster  # noqa: E402

from agent.blackbox import tail  # noqa: E402
from audio.templates import ICONS  # noqa: E402
from core.config import CHEMICAL_UNDERGROUND_BAN_FACTOR, MAP_CENTER, MAP_ZOOM, OUTPUTS  # noqa: E402
from core.db import db_fingerprint, ensure_db, get_conn, init_db  # noqa: E402
from core.geo import all_places  # noqa: E402
from core.scenarios import HAZARDS, THREATS  # noqa: E402
from tools.evacuation import (add_hazard, all_clear, evacuate_group,  # noqa: E402
                              report_shelter_status, set_threat)
from tools.planner import shelter_problems  # noqa: E402

st.set_page_config(page_title="Panel Administratora – Koordynator Ewakuacji", page_icon="🚨", layout="wide")
ensure_db()

HAZARD_COLORS = {"strike": "#d00000", "fire": "#e63946", "collapse": "#8d6e63", "uxo": "#f4a261",
                 "chemical": "#7b2cbf", "flood": "#0096c7", "radiation": "#eab308"}
HAZARD_ICONS = {"strike": "💥", "fire": "🔥", "collapse": "🏚️", "uxo": "💣",
                "chemical": "☣️", "flood": "🌊", "radiation": "☢️"}
PHASE = {"alarm": ("ALARM", "#d00000"), "all_clear": ("ALARM ODWOŁANY", "#2b9348"), "none": ("SPOKÓJ", "#457b9d")}


@st.cache_resource
def router():
    from tools.routing import get_router
    return get_router()


@st.cache_data(ttl=60)
def place_names() -> list[str]:
    return sorted({p["name"] for p in all_places() if not p["kind"].startswith("critical")})


def q(sql, *args):
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(sql, args)]


def _with_auto_approve(fn, *args, **kwargs):
    prev = os.environ.get("KOORDYNATOR_AUTO_APPROVE")
    os.environ["KOORDYNATOR_AUTO_APPROVE"] = "1"
    try:
        return fn(*args, **kwargs)
    finally:
        if prev is None:
            os.environ.pop("KOORDYNATOR_AUTO_APPROVE", None)
        else:
            os.environ["KOORDYNATOR_AUTO_APPROVE"] = prev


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
            f"font-size:28px;font-weight:800'>🚨 {html.escape(label)} "
            f"{('– ' + html.escape(threat)) if threat else ''}{outage}</div>",
            unsafe_allow_html=True)

in_shelters = sum(g["people"] for g in groups if g["decision"] in ("shelter", "evacuate_outside") and g["status"] == "assigned")
stay = sum(g["people"] for g in groups if g["decision"] in ("stay_in_place", "stay_sealed", "move_upstairs") and g["status"] == "assigned")
c1, c2, c3, c4 = st.columns(4)
c1.metric("Osoby ewakuowane (na mapie)", in_shelters)
c2.metric("Osoby: zostań w budynku", stay)
c3.metric("Aktywne strefy zagrożenia", len(hazards))
full = sum(1 for s in shelters if s["type"] != "open_space" and (s["status"] != "open" or s["occupancy"] >= s["capacity"]))
c4.metric("Schrony pełne / zamknięte", full)

# ── Panel sterowania administratora (zmiany od razu na mapie) ─────────────
with st.expander("⚡ Panel Administratora – zgłaszanie zagrożeń, alarm i czat z AI", expanded=True):
    act_ai, act_alarm, act_haz, act_grp = st.tabs([
        "🤖 Zgłoś / zapytaj lokalne AI",
        "🚨 Alarm / Odwołanie",
        "🔥 Dodaj strefę zagrożenia",
        "👥 Ewakuuj grupę / Stan schronu",
    ])

    with act_ai:
        with st.form("admin_ai_form", clear_on_submit=True):
            prompt = st.text_input(
                "Wpisz zgłoszenie lub polecenie po polsku (np. „Alert RCB: drony”, „Pożar na Książęcej”, „120 osób na Tamce”)",
                placeholder="Np. Uderzenie i pożar na Placu Trzech Krzyży! albo Przeanalizuj przypadek SE01",
            )
            send_ai = st.form_submit_button("Wyślij do lokalnego Agenta AI (Ollama)", use_container_width=True)
        if send_ai and prompt.strip():
            with st.spinner("Lokalny model AI przetwarza zgłoszenie i aktualizuje mapę…"):
                try:
                    from agent.llm import Agent
                    if "admin_agent" not in st.session_state:
                        st.session_state["admin_agent"] = Agent(session_id="admin_ui")
                    calls = []

                    def _on_ev(kind, data):
                        if kind == "tool_call":
                            calls.append(f"{data['name']}({json.dumps(data['arguments'], ensure_ascii=False)})")

                    ans = _with_auto_approve(st.session_state["admin_agent"].run_turn, prompt.strip(), _on_ev)
                    st.session_state["admin_ai_last"] = {"prompt": prompt.strip(), "calls": calls, "answer": ans}
                    st.rerun()
                except Exception as e:  # noqa: BLE001
                    st.error(f"Błąd połączenia z lokalną Ollamą: {e}. Możesz użyć zakładek deterministycznych obok.")
        last_ai = st.session_state.get("admin_ai_last")
        if last_ai:
            st.success(last_ai["answer"])
            if last_ai["calls"]:
                st.caption("Wywołane narzędzia: " + " → ".join(last_ai["calls"]))

    with act_alarm:
        a1, a2, a3, a4 = st.columns([2, 2, 1, 1])
        th_choice = a1.selectbox("Rodzaj zagrożenia", list(THREATS),
                                 format_func=lambda k: f"{THREATS[k]['label']} (limit {THREATS[k]['time_budget_min']} min)")
        atk_loc = a2.selectbox("Teren zaatakowany (zaznaczy koło na mapie)",
                               ["(cała dzielnica – bez punktu)"] + place_names())
        outage_chk = a3.checkbox("Brak prądu", value=bool(alert["power_outage"]))
        if a4.button("🚨 Ogłoś alarm", type="primary", use_container_width=True):
            _with_auto_approve(set_threat, th_choice, outage_chk)
            if atk_loc != "(cała dzielnica – bez punktu)":
                _with_auto_approve(add_hazard, "strike", atk_loc, 200, f"teren zaatakowany ({THREATS[th_choice]['label']})")
            st.rerun()
        b1, b2 = st.columns(2)
        if b1.button("✅ Odwołaj alarm", use_container_width=True):
            _with_auto_approve(all_clear)
            st.rerun()
        if b2.button("🔄 Resetuj bazę demo do stanu początkowego", use_container_width=True):
            init_db()
            st.session_state.pop("admin_ai_last", None)
            st.rerun()

    with act_haz:
        with st.form("admin_hazard_form"):
            h1, h2, h3 = st.columns([2, 2, 1])
            h_type = h1.selectbox("Typ zagrożenia", list(HAZARDS),
                                  format_func=lambda k: f"{HAZARD_ICONS.get(k, '⚠️')} {HAZARDS[k]['label']}")
            h_loc = h2.selectbox("Miejsce / ulica", place_names(),
                                 index=place_names().index("Książęca") if "Książęca" in place_names() else 0)
            h_rad = h3.number_input("Promień [m]", 0, 1500, 0, step=50, help="0 = domyślny dla typu")
            h_desc = st.text_input("Opis (opcjonalnie)", placeholder="np. pożar budynku, dym, uszkodzona cysterna")
            if st.form_submit_button("🔥 Dodaj strefę na mapę i przelicz trasy", use_container_width=True):
                res = _with_auto_approve(add_hazard, h_type, h_loc, int(h_rad), h_desc)
                st.session_state["admin_msg"] = res.get("summary")
                st.rerun()

    with act_grp:
        gcol, scol = st.columns(2)
        with gcol:
            with st.form("admin_group_form"):
                st.markdown("**Skieruj grupę ludzi**")
                g_loc = st.selectbox("Miejsce grupy", place_names(),
                                     index=place_names().index("Plac Politechniki") if "Plac Politechniki" in place_names() else 0)
                g_ppl = st.number_input("Liczba osób", 1, 1000, 60)
                g_needs = st.text_input("Potrzeby", placeholder="np. wózek, seniorzy (albo puste)")
                if st.form_submit_button("👥 Wyznacz trasę i pokaż na mapie", use_container_width=True):
                    try:
                        if alert["phase"] != "alarm":
                            _with_auto_approve(set_threat, "cruise", False)
                        res = _with_auto_approve(evacuate_group, g_loc, int(g_ppl), g_needs)
                        st.session_state["admin_msg"] = res.get("summary")
                        st.rerun()
                    except Exception as e:  # noqa: BLE001
                        st.error(str(e))
        with scol:
            with st.form("admin_shelter_form"):
                st.markdown("**Zmień stan schronu**")
                sh_names = [s["name"] for s in shelters if s["type"] != "open_space"]
                s_name = st.selectbox("Schron", sh_names)
                s_stat = st.selectbox("Nowy status", ["closed", "full", "open"],
                                      format_func=lambda k: {"closed": "zamknięty (przekieruj ludzi)",
                                                             "full": "pełny", "open": "otwarty"}[k])
                s_note = st.text_input("Powód", placeholder="np. wejście zablokowane")
                if st.form_submit_button("🛡️ Zaktualizuj schron", use_container_width=True):
                    res = _with_auto_approve(report_shelter_status, s_name, s_stat, s_note)
                    st.session_state["admin_msg"] = res.get("summary")
                    st.rerun()

if st.session_state.get("admin_msg"):
    st.info(st.session_state.pop("admin_msg"))

# ── Ustawienia widoku ─────────────────────────────────────────────────────
st.sidebar.header("Widok i odświeżanie")
map_height = st.sidebar.slider("Wysokość mapy [px]", 450, 1200, 720, 50)
side_by_side = st.sidebar.checkbox("Komunikat obok mapy", value=False)
live_sync = st.sidebar.checkbox("⚡ Odświeżaj mapę na żywo (co 3 s przy zmianie)", value=True)
if st.sidebar.button("🔄 Odśwież teraz"):
    st.rerun()

if side_by_side:
    left, right = st.columns([3, 2])
else:
    left, right = st.container(), st.container()

# ── Mapa w czasie rzeczywistym z animowanymi kierunkami (AntPath) ─────────
with left:
    fig = folium.Figure(width="100%", height=f"{map_height}px")
    m = folium.Map(location=MAP_CENTER, zoom_start=MAP_ZOOM, tiles="OpenStreetMap",
                   width="100%", height="100%").add_to(fig)
    Fullscreen(position="topright", title="Pełny ekran", title_cancel="Zamknij").add_to(m)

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

    # strefy zagrożenia (koło ZAKAZ PRZEJŚCIA + wyraźna ikona w środku)
    for h in hazards:
        hcol = HAZARD_COLORS.get(h["type"], "red")
        hlab = f"⛔ ZAKAZ PRZEJŚCIA – {HAZARDS[h['type']]['label']}: {h['location']} (promień {int(h['radius_m'])} m)"
        if h.get("description"):
            hlab += f" – {h['description']}"
        if h["type"] == "chemical":
            folium.Circle(
                [h["lat"], h["lon"]],
                radius=h["radius_m"] * CHEMICAL_UNDERGROUND_BAN_FACTOR,
                color="#7b2cbf", weight=2, dash_array="8 8", fill=True, fill_opacity=0.07,
                tooltip=f"Strefa zakazu podziemi i piwnic (skażenie – {h['location']})",
            ).add_to(m)
        folium.Circle([h["lat"], h["lon"]], radius=h["radius_m"], color=hcol, weight=3, dash_array="6 4",
                      fill=True, fill_opacity=0.38, tooltip=hlab).add_to(m)
        folium.Marker(
            [h["lat"], h["lon"]], tooltip=hlab,
            icon=folium.DivIcon(html=f"<div style='font-size:24px;text-shadow:0 0 4px #fff'>"
                                     f"{HAZARD_ICONS.get(h['type'], '⚠️')}</div>"),
        ).add_to(m)

    for c in critical:
        folium.CircleMarker([c["lat"], c["lon"]], radius=6, color="#555", fill=True,
                            tooltip=f"Infrastruktura krytyczna: {c['name']}").add_to(m)

    cluster = MarkerCluster(name="Wolne garaże podziemne", disableClusteringAtZoom=16,
                            showCoverageOnHover=False, maxClusterRadius=45).add_to(m)
    shelter_by_id = {s["id"]: s for s in shelters}
    for s in shelters:
        if s["type"] == "open_space":
            continue
        blocked = [pr for pr in shelter_problems(s, {"people": 0}, alert["threat"], hazards,
                                                 bool(alert["power_outage"]), check_capacity=False)
                   if "stref" in pr]
        quiet = s["kind"] == "parking" and s["occupancy"] == 0 and s["status"] == "open" and not blocked
        fill = s["occupancy"] / s["capacity"] if s["capacity"] else 1
        col = "black" if blocked else "gray" if s["status"] == "closed" else \
            "red" if fill >= 1 or s["status"] == "full" else "orange" if fill > 0.7 else "green"
        icon = "train" if s["kind"] == "metro" else "car" if s["kind"] == "parking" else "home"
        folium.Marker([s["lat"], s["lon"]], icon=folium.Icon(color=col, icon=icon, prefix="fa"),
                      tooltip=f"{s['name']} – {s['occupancy']}/{s['capacity']} ({s['status']})"
                              + (f" – NIEUŻYWANY: {blocked[0]}" if blocked else "")
                              + (f" – zgłoszenie: {s['note']}" if s.get("note") else "")
                              + (" ♿" if s["step_free"] else "")
                              + (f" ⚠ blisko: {s['near_critical']}" if s["near_critical"] else "")
                      ).add_to(cluster if quiet else m)

    # grupy i animowane kierunki ewakuacji (AntPath ściśle omija strefy zagrożenia)
    palette = ["#0077b6", "#2a9d8f", "#e76f51", "#6a4c93", "#d62828", "#f77f00", "#386641"]
    for g in groups:
        if g["status"] != "assigned":
            continue
        col = "#e85d04" if g["decision"] == "evacuate_outside" else palette[(g["shelter_id"] or g["id"]) % len(palette)]
        route = json.loads(g["route"] or "[]")
        sh = shelter_by_id.get(g["shelter_id"]) if g["shelter_id"] else None
        sh_name = sh["name"] if sh else ("bezpieczna strefa poza pożarem" if g["decision"] == "evacuate_outside" else g["decision"])
        if route and len(route) >= 2:
            AntPath(
                locations=route,
                color=col,
                pulse_color="#ffd60a",
                weight=6,
                opacity=0.9,
                delay=650,
                dash_array=[12, 20],
                tooltip=f"EWAKUACJA: {g['location']} → {sh_name} ({g['people']} os., ok. {g['walk_min']} min)",
            ).add_to(m)
            if g["decision"] == "evacuate_outside":
                folium.Marker(
                    route[-1],
                    tooltip=f"CEL EWAKUACJI (poza pożarem): grupa #{g['id']}",
                    icon=folium.Icon(color="green", icon="flag", prefix="fa"),
                ).add_to(m)
        badge_map = {
            "shelter": ("♿ EWAKUACJA" if g["step_free"] else "🚶 EWAKUACJA", col),
            "evacuate_outside": ("🏃 UCIECZKA", "#e85d04"),
            "stay_sealed": ("🔒 USZCZELNIJ", "#7b2cbf"),
            "stay_in_place": ("🏠 ZOSTAŃ", "#457b9d"),
            "move_upstairs": ("⬆️ WYŻSZE PIĘTRO", "#0077b6"),
        }
        badge_txt, badge_bg = badge_map.get(g["decision"], ("👥 GRUPA", "#333"))
        tip = f"#{g['id']} {g['location']} ({g['people']} os.) → {sh_name}: {g['reason'] or ''}"
        folium.Marker(
            [g["lat"], g["lon"]], tooltip=tip[:300],
            icon=folium.DivIcon(
                html=f"<div style='background:{badge_bg};color:#fff;padding:2px 6px;border-radius:10px;"
                     f"font-size:11px;font-weight:800;white-space:nowrap;border:2px solid #fff;"
                     f"box-shadow:0 1px 4px rgba(0,0,0,.4)'>{badge_txt} ({g['people']})</div>"
            ),
        ).add_to(m)

    components.html(fig.render(), height=map_height + 10)
    st.caption("Legenda: animowane linie = kierunek ewakuacji (omija wszystkie koła zagrożeń!) · "
               "⛔ 🔥/☣️/💥 = strefy ZAKAZ PRZEJŚCIA (fioletowy przerywany pierścień = zakaz podziemi przy gazie) · "
               "🚶/♿/🏃 = ewakuacja w toku · 🏠 = zostań w budynku · 🔒 = uszczelnij · ⬆️ = wyższe piętro.")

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
                       f"<div style='font-size:22px;font-weight:700'>{html.escape(s['text'])}</div></div>"
                       for i, s in enumerate(steps))
        st.markdown(f"<div style='background:#000;color:#fff;border-radius:8px;overflow:hidden'>"
                    f"<div style='background:{bg};font-size:26px;font-weight:900;padding:10px 14px'>"
                    f"🚨 Sektor: {html.escape(b['sector'] or '-')} · {html.escape(b['language'].upper())}</div>"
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

# ── Zakładki szczegółowe ──────────────────────────────────────────────────
t1, t2, t5, t3, t4 = st.tabs(["Schrony", "Rodziny", "Mieszkańcy (instrukcje w telefonach)",
                              "Symulacja „przed i po”", "Czarna skrzynka"])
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
with t5:
    st.caption("Poziom 1: standardowi mieszkańcy dostają szybki plan z góry (bez przepełnień). "
               "Poziom 2: mieszkańcy z nietypowym opisem (choroby, sprzęt na prąd, klaustrofobia, wysokie piętro) "
               "dostają indywidualny plan od lokalnego Agenta AI.")
    res_rows = q("""SELECT r.code AS kod, r.name AS mieszkaniec, r.location AS miejsce, r.floor AS piętro,
                           r.people AS osoby, r.needs AS potrzeby, r.details AS opis_dla_AI,
                           g.decision AS plan_standardowy, s.name AS schron, g.walk_min AS minut,
                           CASE WHEN r.ai_advice IS NOT NULL THEN '✅ plan AI'
                                WHEN r.details IS NOT NULL AND TRIM(r.details) != '' THEN '⚠️ wymaga AI'
                                ELSE '— standard' END AS status_AI
                    FROM residents r LEFT JOIN groups g ON g.id = r.group_id
                    LEFT JOIN shelters s ON s.id = g.shelter_id ORDER BY r.id""")
    st.dataframe(res_rows, use_container_width=True)
    with_ai = q("SELECT code, name, details, ai_advice FROM residents WHERE ai_advice IS NOT NULL ORDER BY id")
    if with_ai:
        with st.expander(f"Zapisane indywidualne plany AI ({len(with_ai)})"):
            for r_row in with_ai:
                adv = json.loads(r_row["ai_advice"])
                st.markdown(f"**{r_row['code']} – {r_row['name']}** (`{adv.get('decision')}`): {adv.get('summary')}")
                for st_txt in adv.get("steps") or []:
                    st.write(f"- {st_txt}")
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

# ── Inteligentne odświeżanie na żywo (przeładowuje TYLKO gdy zmieniła się baza) ──
st.session_state["_dash_fp"] = db_fingerprint()
if live_sync:
    @st.fragment(run_every=3)
    def _dash_watch():
        if db_fingerprint() != st.session_state.get("_dash_fp"):
            st.rerun(scope="app")

    _dash_watch()
