"""
Panel Administratora lokalnej jednostki (szkoła / uczelnia / akademik / osiedle).
Uruchamiany TYLKO lokalnie (127.0.0.1) i chroniony hasłem (KOORDYNATOR_ADMIN_PIN).
Administrator widzi WYŁĄCZNIE osoby i zgłoszenia ze swojej jednostki (bez danych z innych sieci
i bez fikcyjnego globalnego zapełnienia wszystkich schronów w mieście przy braku internetu).

    streamlit run ui/dashboard.py --server.port 8501 --server.address 127.0.0.1
"""
import hmac
import html
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import streamlit as st  # noqa: E402
import streamlit.components.v1 as components  # noqa: E402

from agent.blackbox import tail  # noqa: E402
from audio.templates import ICONS  # noqa: E402
from core.config import (ADMIN_PIN, CHEMICAL_UNDERGROUND_BAN_FACTOR, DEFAULT_UNIT,  # noqa: E402
                         OUTPUTS, UNITS)
from core.db import db_fingerprint, ensure_db, get_conn, init_db  # noqa: E402
from core.geo import all_places  # noqa: E402
from core.runtime import scoped_approver  # noqa: E402
from core.scenarios import HAZARDS, THREATS  # noqa: E402
from tools.evacuation import (add_hazard, all_clear, evacuate_group,  # noqa: E402
                              report_shelter_status, set_threat)
from tools.planner import shelter_problems  # noqa: E402
from tools.residents import resolve_pending_report  # noqa: E402
from ui.offline_map import build_offline_map_html  # noqa: E402

st.set_page_config(page_title="Panel Administratora – Koordynator Ewakuacji", page_icon="🚨", layout="wide")
ensure_db()

HAZARD_COLORS = {"strike": "#d00000", "fire": "#e63946", "collapse": "#8d6e63", "uxo": "#f4a261",
                 "chemical": "#7b2cbf", "flood": "#0096c7", "radiation": "#eab308"}
HAZARD_ICONS = {"strike": "💥", "fire": "🔥", "collapse": "🏚️", "uxo": "💣",
                "chemical": "☣️", "flood": "🌊", "radiation": "☢️"}
PHASE = {"alarm": ("ALARM", "#d00000"), "all_clear": ("ALARM ODWOŁANY", "#2b9348"), "none": ("SPOKÓJ", "#457b9d")}

# ── Brama logowania (chroni dane osobowe, czarną skrzynkę i sterowanie) ───
if not st.session_state.get("admin_auth"):
    st.title("🔐 Panel Administratora – Logowanie")
    st.caption("Dostęp wyłącznie dla koordynatora lokalnej jednostki (uczelnia / akademik / szkoła / osiedle). "
               "Uruchamiaj panel na `127.0.0.1` (hasło ustawiane przez zmienną `KOORDYNATOR_ADMIN_PIN`, domyślnie `admin2026`).")
    with st.form("admin_login"):
        chosen_unit = st.selectbox("Twoja jednostka lokalna", UNITS,
                                   index=UNITS.index(DEFAULT_UNIT) if DEFAULT_UNIT in UNITS else 0)
        pin = st.text_input("Hasło / PIN administratora", type="password")
        if st.form_submit_button("Zaloguj", type="primary"):
            if hmac.compare_digest(pin.strip(), ADMIN_PIN):
                st.session_state["admin_auth"] = True
                st.session_state["admin_unit"] = chosen_unit
                st.rerun()
            else:
                st.error("Nieprawidłowe hasło administratora.")
    st.stop()

ADMIN_UNIT = st.session_state.get("admin_unit", DEFAULT_UNIT)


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


alert = q("SELECT * FROM alert_state WHERE id = 1")[0]
shelters = q("SELECT * FROM shelters")
hazards = q("SELECT * FROM hazards WHERE active = 1")
# Administrator widzi WYŁĄCZNIE grupy, mieszkańców i zgłoszenia ze SWOJEJ jednostki lokalnej
groups = q("SELECT * FROM groups WHERE unit = ?", ADMIN_UNIT)
pending = q("SELECT * FROM pending_reports WHERE unit = ? AND status = 'pending' ORDER BY id DESC", ADMIN_UNIT)
critical = q("SELECT * FROM critical_sites")
broadcasts = q("SELECT * FROM broadcasts ORDER BY id DESC LIMIT 20")

# ── Nagłówek ──────────────────────────────────────────────────────────────
label, color = PHASE.get(alert["phase"], PHASE["none"])
threat = THREATS.get(alert["threat"] or "", {}).get("label", "")
outage = " · BRAK PRĄDU" if alert["power_outage"] else ""
st.markdown(f"<div style='background:{color};color:white;padding:14px 20px;border-radius:8px;"
            f"font-size:26px;font-weight:800'>🚨 {html.escape(label)} "
            f"{('– ' + html.escape(threat)) if threat else ''}{outage} · Jednostka: {html.escape(ADMIN_UNIT)}</div>",
            unsafe_allow_html=True)

in_evac = sum(g["people"] for g in groups if g["decision"] in ("shelter", "evacuate_outside") and g["status"] == "assigned")
stay = sum(g["people"] for g in groups if g["decision"] in ("stay_in_place", "stay_sealed", "move_upstairs") and g["status"] == "assigned")
c1, c2, c3, c4 = st.columns(4)
c1.metric(f"Ewakuowani ({ADMIN_UNIT})", in_evac)
c2.metric(f"Zostań w budynku ({ADMIN_UNIT})", stay)
c3.metric("Zgłoszenia do zatwierdzenia", len(pending))
c4.metric("Aktywne strefy zagrożenia", len(hazards))

# ── Oczekujące zgłoszenia od mieszkańców (wymagają zgody administratora) ──
if pending:
    st.warning(f"📥 Masz {len(pending)} niezatwierdzone zgłoszenia od mieszkańców z jednostki **{ADMIN_UNIT}**:")
    for pr in pending:
        p1, p2, p3 = st.columns([5, 1, 1])
        p1.write(f"**#{pr['id']}** ({pr['created_at'][11:16]}) · **{pr['location']}** · typ: `{pr['threat_type']}`"
                 + (f" · kod: `{pr['reporter_code']}`" if pr.get("reporter_code") else "")
                 + (f" — {pr['description']}" if pr.get("description") else ""))
        if p2.button("✅ Zatwierdź", key=f"appr_{pr['id']}", use_container_width=True):
            with scoped_approver(lambda t, d: True):
                resolve_pending_report(pr["id"], approve=True)
            st.session_state["admin_msg"] = f"Zatwierdzono zgłoszenie #{pr['id']} ({pr['location']}) – strefa dodana na mapę."
            st.rerun()
        if p3.button("❌ Odrzuć", key=f"rej_{pr['id']}", use_container_width=True):
            resolve_pending_report(pr["id"], approve=False)
            st.session_state["admin_msg"] = f"Odrzucono zgłoszenie #{pr['id']}."
            st.rerun()

# ── Panel sterowania administratora ───────────────────────────────────────
with st.expander("⚡ Panel Administratora – alarm, strefy zagrożenia i czat AI", expanded=True):
    act_ai, act_alarm, act_haz, act_grp = st.tabs([
        "🤖 Czat z lokalnym AI",
        "🚨 Alarm / Odwołanie",
        "🔥 Dodaj strefę zagrożenia",
        "👥 Ewakuuj grupę / Zgłoś zamknięty schron",
    ])

    with act_ai:
        with st.form("admin_ai_form", clear_on_submit=True):
            prompt = st.text_input(
                "Polecenie lub zgłoszenie dla lokalnego Agenta AI",
                placeholder="Np. Przeanalizuj przypadek mieszkańca KS01 albo Pożar na Książęcej",
            )
            approve_actions = st.checkbox(
                "Zatwierdzam krytyczne akcje wywołane przez to polecenie (alarm / strefa / komunikat)",
                value=False,
                help="Domyślnie wyłączone: bez tego agent nie ogłosi alarmu ani nie nada komunikatu bez zgody. "
                     "Interaktywne zatwierdzanie krok po kroku działa także w JetBrains IDE (Air / ACP).",
            )
            send_ai = st.form_submit_button("Wyślij do lokalnego Agenta AI (Ollama)", use_container_width=True)
        if send_ai and prompt.strip():
            with st.spinner("Lokalny model AI przetwarza zgłoszenie…"):
                try:
                    from agent.llm import Agent
                    if "admin_agent" not in st.session_state:
                        st.session_state["admin_agent"] = Agent(session_id=f"admin_{ADMIN_UNIT}")
                    calls = []

                    def _on_ev(kind, data):
                        if kind == "tool_call":
                            calls.append(f"{data['name']}({json.dumps(data['arguments'], ensure_ascii=False)})")

                    with scoped_approver(lambda t, d: bool(approve_actions)):
                        ans = st.session_state["admin_agent"].run_turn(prompt.strip(), _on_ev)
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
        atk_loc = a2.selectbox("Teren zaatakowany (koło na mapie)",
                               ["(cała dzielnica – bez punktu)"] + place_names())
        outage_chk = a3.checkbox("Brak prądu", value=bool(alert["power_outage"]))
        if a4.button("🚨 Ogłoś alarm", type="primary", use_container_width=True):
            with scoped_approver(lambda t, d: True):
                set_threat(th_choice, outage_chk)
                if atk_loc != "(cała dzielnica – bez punktu)":
                    add_hazard("strike", atk_loc, 200, f"teren zaatakowany ({THREATS[th_choice]['label']})")
            st.rerun()
        confirm_clear = st.checkbox("Potwierdzam oficjalne odwołanie alarmu", value=False)
        b1, b2 = st.columns(2)
        if b1.button("✅ Odwołaj alarm", use_container_width=True, disabled=not confirm_clear):
            with scoped_approver(lambda t, d: True):
                all_clear()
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
                with scoped_approver(lambda t, d: True):
                    res = add_hazard(h_type, h_loc, int(h_rad), h_desc)
                st.session_state["admin_msg"] = res.get("summary")
                st.rerun()

    with act_grp:
        gcol, scol = st.columns(2)
        with gcol:
            with st.form("admin_group_form"):
                st.markdown(f"**Skieruj grupę z jednostki {ADMIN_UNIT}**")
                g_loc = st.selectbox("Miejsce grupy", place_names(),
                                     index=place_names().index("Plac Politechniki") if "Plac Politechniki" in place_names() else 0)
                g_ppl = st.number_input("Liczba osób", 1, 1000, 60)
                g_needs = st.text_input("Potrzeby", placeholder="np. wózek, seniorzy (albo puste)")
                if st.form_submit_button("👥 Wyznacz trasę i pokaż na mapie", use_container_width=True):
                    try:
                        with scoped_approver(lambda t, d: True):
                            if alert["phase"] != "alarm":
                                set_threat("cruise", False)
                            res = evacuate_group(g_loc, int(g_ppl), g_needs, unit=ADMIN_UNIT)
                        st.session_state["admin_msg"] = res.get("summary")
                        st.rerun()
                    except Exception as e:  # noqa: BLE001
                        st.error(str(e))
        with scol:
            with st.form("admin_shelter_form"):
                st.markdown("**Zgłoś lokalnie zamknięty / zablokowany schron**")
                sh_names = [s["name"] for s in shelters if s["type"] != "open_space"]
                s_name = st.selectbox("Obiekt z lokalnej mapy OSM", sh_names)
                s_stat = st.selectbox("Status lokalny", ["closed", "open"],
                                      format_func=lambda k: {"closed": "zamknięty / wejście zablokowane",
                                                             "open": "otwarty"}[k])
                s_note = st.text_input("Powód", placeholder="np. wejście zablokowane gruzem")
                if st.form_submit_button("🛡️ Zaktualizuj na mapie", use_container_width=True):
                    with scoped_approver(lambda t, d: True):
                        res = report_shelter_status(s_name, s_stat, s_note)
                    st.session_state["admin_msg"] = res.get("summary")
                    st.rerun()

if st.session_state.get("admin_msg"):
    st.info(st.session_state.pop("admin_msg"))

# ── Sidebar: jednostka, wylogowanie i widok ───────────────────────────────
st.sidebar.header(f"🏢 {ADMIN_UNIT}")
new_unit = st.sidebar.selectbox("Zmień jednostkę", UNITS, index=UNITS.index(ADMIN_UNIT) if ADMIN_UNIT in UNITS else 0)
if new_unit != ADMIN_UNIT:
    st.session_state["admin_unit"] = new_unit
    st.rerun()
if st.sidebar.button("🚪 Wyloguj administratora"):
    st.session_state["admin_auth"] = False
    st.rerun()

st.sidebar.divider()
st.sidebar.header("Widok i odświeżanie")
map_height = st.sidebar.slider("Wysokość mapy [px]", 450, 1200, 700, 50)
side_by_side = st.sidebar.checkbox("Komunikat obok mapy", value=False)
live_sync = st.sidebar.checkbox("⚡ Odświeżaj mapę na żywo (co 3 s przy zmianie)", value=True)
if st.sidebar.button("🔄 Odśwież teraz"):
    st.rerun()

if side_by_side:
    left, right = st.columns([3, 2])
else:
    left, right = st.container(), st.container()

# ── Mapa w 100% OFFLINE (lokalny graf OSM + wyłącznie Twoja jednostka) ────
with left:
    r = router()
    heat = []
    with get_conn() as conn:
        for row in conn.execute("SELECT u, v, people FROM edge_load WHERE people > 0"):
            mid = r._edge_mid.get((row["u"], row["v"]))
            if mid:
                heat.append([mid[0], mid[1], row["people"]])

    haz_overlays = []
    for h in hazards:
        hcol = HAZARD_COLORS.get(h["type"], "#d00000")
        hlab = f"⛔ ZAKAZ PRZEJŚCIA – {HAZARDS[h['type']]['label']}: {h['location']} (promień {int(h['radius_m'])} m)"
        if h.get("description"):
            hlab += f" – {h['description']}"
        haz_overlays.append({
            "lat": h["lat"], "lon": h["lon"], "radius_m": h["radius_m"],
            "color": hcol, "fill": hcol + "4d", "icon": HAZARD_ICONS.get(h["type"], "⚠️"),
            "label": hlab,
            "ban_radius_m": h["radius_m"] * CHEMICAL_UNDERGROUND_BAN_FACTOR if h["type"] == "chemical" else 0,
        })

    sh_overlays = []
    shelter_by_id = {s["id"]: s for s in shelters}
    for s in shelters:
        if s["type"] == "open_space":
            continue
        blocked = [pr for pr in shelter_problems(s, {"people": 0}, alert["threat"], hazards,
                                                 bool(alert["power_outage"]), check_capacity=False)
                   if "stref" in pr]
        col = "#111827" if blocked else "#6b7280" if s["status"] == "closed" else "#16a34a"
        tip = (f"{s['name']} ({s['kind']}, mapa offline OSM)"
               + (" – ZAMKNIĘTY (zgłoszenie lokalne)" if s["status"] == "closed" else "")
               + (f" – NIEUŻYWANY: {blocked[0]}" if blocked else "")
               + (" · bez schodów ♿" if s["step_free"] else "")
               + (f" · ⚠ blisko: {s['near_critical']}" if s["near_critical"] else ""))
        sh_overlays.append({
            "lat": s["lat"], "lon": s["lon"], "name": s["name"], "kind": s["kind"],
            "color": col, "tooltip": tip,
        })

    palette = ["#0077b6", "#2a9d8f", "#e76f51", "#6a4c93", "#d62828", "#f77f00", "#386641"]
    route_overlays = []
    marker_overlays = []
    for g in groups:
        if g["status"] != "assigned":
            continue
        col = "#e85d04" if g["decision"] == "evacuate_outside" else palette[(g["shelter_id"] or g["id"]) % len(palette)]
        route = json.loads(g["route"] or "[]")
        sh = shelter_by_id.get(g["shelter_id"]) if g["shelter_id"] else None
        sh_name = sh["name"] if sh else ("bezpieczna strefa poza pożarem" if g["decision"] == "evacuate_outside" else g["decision"])
        if route and len(route) >= 2:
            route_overlays.append({
                "points": route, "color": col,
                "tooltip": f"EWAKUACJA ({ADMIN_UNIT}): {g['location']} → {sh_name} ({g['people']} os., ok. {g['walk_min']} min)",
            })
            if g["decision"] == "evacuate_outside":
                marker_overlays.append({
                    "lat": route[-1][0], "lon": route[-1][1],
                    "text": "🏁 CEL (poza pożarem)", "bg": "#15803d",
                    "tooltip": f"Bezpieczny punkt zbiórki poza strefą pożaru (grupa #{g['id']})",
                })
        badge_map = {
            "shelter": ("♿ EWAKUACJA" if g["step_free"] else "🚶 EWAKUACJA", col),
            "evacuate_outside": ("🏃 UCIECZKA", "#e85d04"),
            "stay_sealed": ("🔒 USZCZELNIJ", "#7b2cbf"),
            "stay_in_place": ("🏠 ZOSTAŃ", "#457b9d"),
            "move_upstairs": ("⬆️ WYŻSZE PIĘTRO", "#0077b6"),
        }
        badge_txt, badge_bg = badge_map.get(g["decision"], ("👥 GRUPA", "#333"))
        marker_overlays.append({
            "lat": g["lat"], "lon": g["lon"],
            "text": f"{badge_txt} ({g['people']})", "bg": badge_bg,
            "halo_m": 30 if g["decision"] in ("stay_in_place", "stay_sealed", "move_upstairs") else 0,
            "tooltip": f"#{g['id']} {g['location']} ({g['people']} os.) → {sh_name}: {g['reason'] or ''}"[:300],
        })

    map_html = build_offline_map_html(
        hazards=haz_overlays,
        shelters=sh_overlays,
        routes=route_overlays,
        markers=marker_overlays,
        critical=[{"lat": c["lat"], "lon": c["lon"], "name": c["name"]} for c in critical],
        heat=heat,
        height=map_height,
    )
    components.html(map_html, height=map_height + 6)
    st.caption(f"Mapa 100% offline (lokalny graf ulic OSM, zero połączeń z internetem) · widok jednostki: **{ADMIN_UNIT}**. "
               "Animowane linie ze strzałkami = kierunek ewakuacji (omija wszystkie koła zagrożeń) · "
               "⛔ 🔥/☣️/💥/🌊/☢️ = ZAKAZ PRZEJŚCIA · 🟢 M/P = metro / garaż podziemny.")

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

# ── Zakładki: TYLKO osoby z własnej jednostki + symulacja + czarna skrzynka ──
t_res, t_fam, t_sim, t_bb = st.tabs([
    f"Mieszkańcy ({ADMIN_UNIT})", "Rejestr rodzin", "Symulacja „przed i po”", "Czarna skrzynka",
])
with t_res:
    st.caption(f"Widzisz WYŁĄCZNIE osoby zarejestrowane w Twojej lokalnej jednostce (**{ADMIN_UNIT}**). "
               "Poziom 1 = szybki plan z góry · Poziom 2 = indywidualna analiza AI dla nietypowych profili.")
    res_rows = q("""SELECT r.code AS kod, r.name AS osoba, r.location AS miejsce, r.floor AS piętro,
                           r.people AS osób, r.needs AS potrzeby, r.details AS opis_dla_AI,
                           g.decision AS plan_standardowy, s.name AS schron, g.walk_min AS minut,
                           CASE WHEN r.ai_advice IS NOT NULL THEN '✅ plan AI'
                                WHEN r.details IS NOT NULL AND TRIM(r.details) != '' THEN '⚠️ wymaga AI'
                                ELSE '— standard' END AS status_AI
                    FROM residents r LEFT JOIN groups g ON g.id = r.group_id
                    LEFT JOIN shelters s ON s.id = g.shelter_id
                    WHERE r.unit = ? ORDER BY r.id""", ADMIN_UNIT)
    st.dataframe(res_rows, use_container_width=True)
    with_ai = q("SELECT code, name, details, ai_advice FROM residents WHERE unit = ? AND ai_advice IS NOT NULL ORDER BY id",
                ADMIN_UNIT)
    if with_ai:
        with st.expander(f"Zapisane indywidualne plany AI ({len(with_ai)})"):
            for r_row in with_ai:
                adv = json.loads(r_row["ai_advice"])
                st.markdown(f"**{r_row['code']} – {r_row['name']}** (`{adv.get('decision')}`): {adv.get('summary')}")
                for st_txt in adv.get("steps") or []:
                    st.write(f"- {st_txt}")
with t_fam:
    from tools.families import unaccompanied_minors
    minors = unaccompanied_minors()["unaccompanied_minors"]
    if minors:
        st.error(f"Dzieci bez opiekuna: {len(minors)}")
        st.dataframe(minors, use_container_width=True)
    people = q("SELECT p.name, p.age, s.name AS schron, p.condition FROM people p "
               "LEFT JOIN shelters s ON s.id = p.shelter_id ORDER BY p.id DESC")
    st.dataframe(people, use_container_width=True)
with t_sim:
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
with t_bb:
    for e in reversed(tail(40)):
        st.text(f"{e['time'][11:]} {e['kind']:<13} {json.dumps({k: v for k, v in e.items() if k not in ('time', 'kind', 'session')}, ensure_ascii=False)[:220]}")

# ── Inteligentne odświeżanie na żywo (przeładowuje TYLKO po zmianie w bazie) ──
st.session_state["_dash_fp"] = db_fingerprint()
if live_sync:
    @st.fragment(run_every=3)
    def _dash_watch():
        if db_fingerprint() != st.session_state.get("_dash_fp"):
            st.rerun(scope="app")

    _dash_watch()
