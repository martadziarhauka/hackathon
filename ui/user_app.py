"""
Osobny, bezpieczny panel zwykłego użytkownika (telefon / przeglądarka, bez uprawnień administratora).
- Mieszkaniec NIE może ogłaszać/odwoływać alarmu ani modyfikować globalnej mapy bez weryfikacji.
- Zgłoszenia zagrożeń trafiają do kolejki weryfikacji administratora (pending_reports).
- Czat AI działa w twardym trybie ograniczonym wyłącznie do USER_TOOL_NAMES (brak dostępu do narzędzi
  operatorskich ani danych osobowych innych ludzi).

    streamlit run ui/user_app.py --server.port 8502 --server.address 0.0.0.0
"""
import hashlib
import html
import json as _json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import streamlit as st  # noqa: E402
import streamlit.components.v1 as components  # noqa: E402

from agent.prompts import USER_SYSTEM_PROMPT  # noqa: E402
from audio.templates import ICONS, T  # noqa: E402
from core.config import (CHEMICAL_UNDERGROUND_BAN_FACTOR, DEFAULT_UNIT, UNITS)  # noqa: E402
from core.db import db_fingerprint, ensure_db, get_conn  # noqa: E402
from core.geo import all_places  # noqa: E402
from core.scenarios import HAZARDS  # noqa: E402
from tools.contracts import USER_TOOL_NAMES  # noqa: E402
from tools.residents import (assess_personal_situation, personal_instruction,  # noqa: E402
                             register_resident, submit_pending_report)
from ui.offline_map import build_offline_map_html  # noqa: E402

st.set_page_config(page_title="Bezpieczne Schronienie – Panel Mieszkańca", page_icon="📱", layout="centered")
ensure_db()

COLORS = {"alarm": "#d00000", "stay": "#e85d04", "chemical": "#7b2cbf", "all_clear": "#2b9348", "none": "#457b9d"}
HAZARD_COLORS = {"strike": "#d00000", "fire": "#e63946", "collapse": "#8d6e63", "uxo": "#f4a261",
                 "chemical": "#7b2cbf", "flood": "#0096c7", "radiation": "#eab308"}
HAZARD_ICONS = {"strike": "💥", "fire": "🔥", "collapse": "🏚️", "uxo": "💣",
                "chemical": "☣️", "flood": "🌊", "radiation": "☢️"}
LANG = {"Polski": "pl", "English": "en", "Українська": "uk"}

USER_THREATS = {
    "ballistic": "🚀 Rakiety balistyczne (ok. 4 min)",
    "cruise": "✈️ Rakiety manewrujące / nalot (ok. 10 min)",
    "drone": "🛸 Drony (ok. 12 min)",
    "fire": "🔥 Pożar w pobliżu / w budynku",
    "chemical": "☣️ Skażenie chemiczne / ostry gaz",
    "strike": "💥 Miejsce uderzenia / wybuch",
    "collapse": "🏚️ Zawalony / uszkodzony budynek",
    "uxo": "💣 Niewybuch / podejrzany przedmiot",
    "flood": "🌊 Powódź / zalanie",
    "radiation": "☢️ Zagrożenie radiacyjne",
    "blackout": "⚡ Brak prądu (blackout)",
}


@st.cache_data(ttl=60)
def place_names() -> list[str]:
    return sorted({pl["name"] for pl in all_places() if not pl["kind"].startswith("critical")})


def _db_state():
    with get_conn() as conn:
        hz = [dict(r) for r in conn.execute("SELECT * FROM hazards WHERE active = 1")]
        sh = [dict(r) for r in conn.execute("SELECT * FROM shelters WHERE type != 'open_space'")]
        al = dict(conn.execute("SELECT * FROM alert_state WHERE id = 1").fetchone())
    return al, hz, sh


def _render_live_map(user_lat, user_lon, shelter, route, hazards, shelters,
                     user_label="Tu jesteś", decision: str | None = None):
    haz_overlays = []
    for h in hazards:
        hcol = HAZARD_COLORS.get(h["type"], "#e63946")
        haz_overlays.append({
            "lat": h["lat"], "lon": h["lon"], "radius_m": h["radius_m"],
            "color": hcol, "fill": hcol + "4d", "icon": HAZARD_ICONS.get(h["type"], "⚠️"),
            "label": f"⛔ ZAKAZ PRZEJŚCIA – {HAZARDS[h['type']]['label']}: {h['location']} ({int(h['radius_m'])} m)",
            "ban_radius_m": h["radius_m"] * CHEMICAL_UNDERGROUND_BAN_FACTOR if h["type"] == "chemical" else 0,
        })

    chosen_id = shelter["id"] if (shelter and shelter.get("id")) else None
    sh_overlays = []
    for s in shelters:
        if s["id"] == chosen_id:
            continue
        if s["kind"] != "metro" and s["status"] == "open":
            continue
        sh_overlays.append({
            "lat": s["lat"], "lon": s["lon"], "name": s["name"], "kind": s["kind"],
            "color": "#6b7280" if s["status"] == "closed" else "#22c55e",
            "tooltip": f"{s['name']} ({s['kind']}, mapa offline OSM)" + (" – ZAMKNIĘTY" if s["status"] == "closed" else ""),
        })

    marker_overlays = []
    route_overlays = []
    fit_pts: list[list[float]] = []

    if user_lat is not None and user_lon is not None:
        badges = {
            "shelter": ("🚶 START EWAKUACJI", "#0077b6"),
            "evacuate_outside": ("🏃 EWAKUACJA Z BUDYNKU", "#e85d04"),
            "stay_sealed": ("🔒 ZOSTAŃ I USZCZELNIJ", "#7b2cbf"),
            "stay_in_place": ("🏠 ZOSTAŃ W BUDYNKU", "#e85d04"),
            "move_upstairs": ("⬆️ WYŻSZE PIĘTRO", "#0077b6"),
        }
        b_txt, b_col = badges.get(decision or "", ("📍 TU JESTEŚ", "#1d4ed8"))
        marker_overlays.append({
            "lat": user_lat, "lon": user_lon, "text": b_txt, "bg": b_col,
            "halo_m": 40 if decision in ("stay_in_place", "stay_sealed", "move_upstairs") else 0,
            "tooltip": user_label,
        })
        fit_pts.append([user_lat, user_lon])
    if shelter:
        end_lbl = f"🏁 CEL: {shelter['name']}" if shelter.get("kind") == "safe_point" else f"🛡️ CEL: {shelter['name']}"
        marker_overlays.append({
            "lat": shelter["lat"], "lon": shelter["lon"], "text": end_lbl, "bg": "#15803d",
            "tooltip": f"CEL EWAKUACJI: {shelter['name']}",
        })
        fit_pts.append([shelter["lat"], shelter["lon"]])
    if route and len(route) >= 2:
        line_col = "#e85d04" if decision == "evacuate_outside" else "#0077b6"
        route_overlays.append({
            "points": route, "color": line_col,
            "tooltip": f"Kierunek ewakuacji → {shelter['name']}" if shelter else "Wyznaczona trasa ewakuacji",
        })
        fit_pts.extend(route)

    map_html = build_offline_map_html(
        hazards=haz_overlays,
        shelters=sh_overlays,
        routes=route_overlays,
        markers=marker_overlays,
        height=440,
        fit_points=fit_pts if len(fit_pts) >= 2 else None,
    )
    components.html(map_html, height=446)


alert_now, active_hazards, all_shelters = _db_state()
st.title("📱 Bezpieczne Schronienie – Panel Mieszkańca")

tab_main, tab_reg = st.tabs(["🚨 Moja instrukcja i mapa na żywo", "📝 Rejestracja (czas pokoju)"])

# ══════════════════════════════════════════════════════════════════════════
# ZAKŁADKA 1: MOJA INSTRUKCJA, BEZPIECZNE ZAPYTANIA I ZGŁOSZENIA DO WERYFIKACJI
# ══════════════════════════════════════════════════════════════════════════
with tab_main:
    top1, top2 = st.columns([2, 1])
    code = top1.text_input("Twój kod z rejestracji (opcjonalnie – np. PW01, SE01, KS01)",
                           value=st.query_params.get("kod", ""), max_chars=8).strip().upper()
    lang = LANG[top2.radio("Język", list(LANG), horizontal=True, label_visibility="collapsed")]
    if code:
        st.query_params["kod"] = code
    elif "kod" in st.query_params:
        del st.query_params["kod"]

    p = personal_instruction(code, lang) if code else {"found": False}
    if code and not p["found"]:
        st.warning("Nie ma takiego kodu w bazie. Możesz dalej korzystać z formularza poniżej albo zarejestrować się w zakładce „Rejestracja”.")
        p = {"found": False}

    user_unit = p.get("unit", DEFAULT_UNIT) if p.get("found") else DEFAULT_UNIT

    st.subheader("🆘 Sprawdź co teraz zrobić lub wyślij zgłoszenie do administratora")
    sub_ai, sub_algo = st.tabs(["🤖 Opisz własnymi słowami (Lokalne AI)", "⚡ Szybkie sprawdzenie / zgłoszenie (Algorytm)"])

    with sub_ai:
        st.caption("Tryb doradczy (bezpieczny): AI wyznacza trasę i procedury tylko dla Ciebie – nie ogłasza alarmów ani nie zmienia mapy innych osób.")
        with st.form("user_ai_form"):
            default_hint = (f"Jestem ({p['name']}, {p['location']}, piętro {p['floor']}). "
                            if p.get("found") else "")
            user_q = st.text_area(
                "Co się dzieje, gdzie jesteś i jakie masz ograniczenia?",
                placeholder="Np. Mam 69 lat, ledwo chodzę, mieszkam na Hożej, zagrożenie rakiet balistycznych – co mam zrobić?",
                height=90,
            )
            ask_ai = st.form_submit_button("🧠 Zapytaj lokalne AI", type="primary", use_container_width=True)
        if ask_ai and user_q.strip():
            with st.spinner("Lokalny model AI (Ollama) analizuje Twoją sytuację…"):
                try:
                    from agent.llm import Agent
                    sid = f"user_{code or 'guest'}"
                    agent_key = f"user_agent_{sid}"
                    if agent_key not in st.session_state:
                        st.session_state[agent_key] = Agent(
                            session_id=sid,
                            allowed_tools=USER_TOOL_NAMES,
                            system_prompt=USER_SYSTEM_PROMPT,
                        )
                    captured_assess = {}
                    tool_trace = []

                    def _on_user_ev(kind, data):
                        if kind == "tool_call":
                            tool_trace.append(data["name"])
                        elif kind == "tool_result" and data["ok"] and data["name"] == "assess_personal_situation":
                            captured_assess.update(data["result"])

                    ans = st.session_state[agent_key].run_turn(default_hint + user_q.strip(), _on_user_ev)
                    st.session_state["user_ai_answer"] = {"text": ans, "tools": tool_trace}
                    if captured_assess:
                        st.session_state["user_live_plan"] = captured_assess
                    st.rerun()
                except Exception as e:  # noqa: BLE001
                    st.error(f"Lokalny model AI (Ollama) nie odpowiada: {e}. Użyj zakładki „⚡ Szybkie sprawdzenie (Algorytm)”.")

    with sub_algo:
        places = place_names()
        def_loc = p["location"] if (p.get("found") and p["location"] in places) else ("Hoża" if "Hoża" in places else places[0])
        with st.form("user_algo_form"):
            u1, u2 = st.columns(2)
            u_loc = u1.selectbox("Gdzie jesteś / gdzie jest zagrożenie?", places, index=places.index(def_loc))
            u_th = u2.selectbox("Jakie zagrożenie?", list(USER_THREATS), format_func=lambda k: USER_THREATS[k])
            u3, u4, u5 = st.columns([1, 1, 2])
            u_floor = u3.number_input("Piętro", 0, 40, int(p.get("floor") or 0) if p.get("found") else 0)
            u_outage = u4.checkbox("Brak prądu", value=bool(alert_now["power_outage"]))
            u_unit = u5.selectbox("Twoja jednostka lokalna", UNITS,
                                  index=UNITS.index(user_unit) if user_unit in UNITS else 0)
            u_sit = st.text_input("Twoja sytuacja / ograniczenia (opcjonalnie)",
                                  value=(", ".join(x for x in (p.get("needs"), p.get("details")) if x) if p.get("found") else ""),
                                  placeholder="np. 69 lat, ledwo chodzę, wózek, dziecko z astmą, dym na klatce")
            u_send_report = st.checkbox(
                "📨 Wyślij zgłoszenie zagrożenia do weryfikacji administratora",
                value=False,
                help="Zgłoszenie trafi do kolejki administratora Twojej jednostki – dopiero po jego zatwierdzeniu pojawi się koło zagrożenia na mapie wszystkich.",
            )
            run_algo = st.form_submit_button("⚡ Sprawdź co robić i pokaż trasę na mapie", type="primary",
                                             use_container_width=True)
        if run_algo:
            if u_send_report:
                rep = submit_pending_report(u_loc, u_th, u_sit, reporter_code=code, unit=u_unit)
                st.session_state["user_hazard_notice"] = (
                    f"Zgłoszenie #{rep['report_id']} ({rep['location']}) zostało wysłane do weryfikacji administratora ({u_unit})."
                )
            th_for_assess = "fire_building" if u_th in ("fire", "collapse") else ("shelling" if u_th in ("strike", "uxo") else u_th)
            res = assess_personal_situation(u_loc, th_for_assess, u_sit, int(u_floor),
                                            bool(p.get("has_elevator")) if p.get("found") else False,
                                            u_outage, unit=u_unit)
            st.session_state["user_live_plan"] = res
            st.session_state.pop("user_ai_answer", None)
            st.rerun()

    if st.session_state.get("user_hazard_notice"):
        st.info("📨 " + st.session_state.pop("user_hazard_notice"))

    live_plan = st.session_state.get("user_live_plan")
    if live_plan and live_plan.get("group_id"):
        with get_conn() as conn:
            g_now = conn.execute("SELECT * FROM groups WHERE id = ?", (live_plan["group_id"],)).fetchone()
            if g_now:
                g_now = dict(g_now)
                sh_now = conn.execute("SELECT id, name, kind, lat, lon FROM shelters WHERE id = ?",
                                      (g_now["shelter_id"],)).fetchone() if g_now["shelter_id"] else None
                new_dec = (g_now["decision"]
                           if live_plan.get("recommended_decision") in ("shelter", "stay_in_place", "stay_sealed")
                           else live_plan.get("recommended_decision"))
                live_plan = dict(
                    live_plan,
                    recommended_decision=new_dec,
                    reason=g_now["reason"] or live_plan.get("reason"),
                    shelter=dict(sh_now) if sh_now else live_plan.get("shelter"),
                    walk_min=g_now["walk_min"] or 0,
                    route=_json.loads(g_now["route"] or "[]"),
                    streets=_json.loads(g_now["streets"] or "[]"),
                )
                st.session_state["user_live_plan"] = live_plan

    ai_ans = st.session_state.get("user_ai_answer")
    if ai_ans:
        st.markdown(
            "<div style='background:#0f172a;color:#fff;padding:12px 16px;border-radius:10px;"
            "border-left:6px solid #38bdf8;margin:8px 0'><b>🤖 Odpowiedź lokalnego Agenta AI</b></div>",
            unsafe_allow_html=True,
        )
        st.markdown(ai_ans["text"])
        if ai_ans.get("tools"):
            st.caption("Użyte narzędzia: " + " → ".join(ai_ans["tools"]))
    elif live_plan:
        dec = live_plan.get("recommended_decision")
        dec_bg = "#2b9348" if dec == "shelter" else ("#7b2cbf" if dec == "stay_sealed" else "#e85d04")
        dec_title = {
            "shelter": f"➡️ IDŹ DO: {live_plan['shelter']['name']} (ok. {live_plan['walk_min']} min)"
            if live_plan.get("shelter") else "➡️ UDAJ SIĘ DO SCHRONU",
            "stay_in_place": "🏠 ZOSTAŃ W BUDYNKU (zasada dwóch ścian)",
            "stay_sealed": "🔒 ZOSTAŃ W BUDYNKU I USZCZELNIJ POMIESZCZENIE",
            "evacuate_outside": "🚪 NATYCHMIAST WYJDŹ Z BUDYNKU SCHODAMI",
            "move_upstairs": "⬆️ PRZENIEŚ SIĘ NA WYŻSZE PIĘTRO (ZAKAZ PIWNIC)",
        }.get(dec, "⚠️ ZALECENIE")
        st.markdown(f"<div style='background:{dec_bg};color:#fff;padding:14px 16px;border-radius:10px;"
                    f"font-size:21px;font-weight:900'>{html.escape(dec_title)}</div>", unsafe_allow_html=True)
        st.write(live_plan.get("reason") or "")
        for i, step in enumerate(live_plan.get("base_steps") or [], 1):
            st.write(f"**{i}.** {step}")
        with st.expander("Źródła i sprawdzone schrony"):
            for sh in live_plan.get("nearest_shelters_checked") or []:
                st.caption(f"• {sh['name']}: {sh['distance_m']} m, ok. {sh['total_time_min']} min "
                           + ("✅ mieści się w czasie" if sh["fits_in_time"] else f"❌ {'; '.join(sh['problems'])}"))
            for src in live_plan.get("source") or []:
                st.caption(src)

    map_lat = live_plan.get("lat") if live_plan else None
    map_lon = live_plan.get("lon") if live_plan else None
    map_shelter = live_plan.get("shelter") if live_plan else None
    map_route = live_plan.get("route") if live_plan else []
    map_decision = live_plan.get("recommended_decision") if live_plan else None
    map_user_label = f"Twoja lokalizacja ({live_plan['location']})" if live_plan else "Tu jesteś"

    if p.get("found"):
        st.divider()
        if p["kind"] == "none":
            st.markdown(f"<div style='background:{COLORS['none']};color:#fff;padding:14px;border-radius:10px;"
                        f"font-size:20px;font-weight:800'>✅ Brak ogłoszonego alarmu ogólnego</div>",
                        unsafe_allow_html=True)
            floor_txt = f" · piętro {p['floor']}" + (" (winda)" if p.get("has_elevator") else " (bez windy)") if p.get("floor") else " · parter"
            st.write(f"**{p['name']}** ({p['unit']}) · {p['location']}{floor_txt} · osób: {p['people']}"
                     + (f" · potrzeby: {p['needs']}" if p['needs'] else ""))
            if p.get("details"):
                st.info(f"🧠 Zapisany profil szczególny (dla AI): {p['details']}")
            if map_lat is None:
                with get_conn() as conn:
                    r_geo = conn.execute("SELECT lat, lon FROM residents WHERE code = ?", (code,)).fetchone()
                    if r_geo:
                        map_lat, map_lon = r_geo["lat"], r_geo["lon"]
                        map_user_label = f"{p['name']} ({p['location']})"
        else:
            ai = p.get("ai_advice")
            if ai:
                ai_labels = {
                    "shelter": "🧠 INDYWIDUALNY PLAN AI – SCHRON",
                    "stay_in_place": "🧠 INDYWIDUALNY PLAN AI – ZOSTAŃ W BUDYNKU",
                    "stay_sealed": "🧠 INDYWIDUALNY PLAN AI – USZCZELNIJ POMIESZCZENIE",
                    "priority_assistance": "🧠 INDYWIDUALNY PLAN AI – PILNA POMOC / ZASILANIE",
                }
                ai_bg = "#7b2cbf" if ai["decision"] in ("stay_sealed", "priority_assistance") else "#005f73"
                warns_html = "".join(
                    f"<div style='background:#d00000;color:#fff;padding:8px 12px;margin:6px 0;border-radius:6px;"
                    f"font-weight:800;font-size:17px'>⚠️ {html.escape(w)}</div>"
                    for w in (ai.get("warnings") or []))
                ai_rows = "".join(
                    f"<div style='display:flex;align-items:center;border-bottom:1px solid #334;padding:8px 0'>"
                    f"<div style='font-size:22px;font-weight:900;color:#ffd60a;width:34px'>{i + 1}</div>"
                    f"<div style='font-size:19px;font-weight:700'>{html.escape(st_txt)}</div></div>"
                    for i, st_txt in enumerate(ai.get("steps") or []))
                st.markdown(
                    f"<div style='background:{ai_bg};color:#fff;padding:14px 16px;border-radius:10px 10px 0 0;"
                    f"font-size:22px;font-weight:900'>{ai_labels.get(ai['decision'], '🧠 INDYWIDUALNY PLAN AI')}</div>"
                    f"<div style='background:#111827;color:#fff;padding:12px 16px;border-radius:0 0 10px 10px;margin-bottom:14px'>"
                    f"<div style='font-size:16px;color:#e5e7eb;margin-bottom:8px'>{html.escape(ai.get('summary') or '')}</div>"
                    f"{warns_html}{ai_rows}</div>",
                    unsafe_allow_html=True,
                )
                with st.expander("Źródła indywidualnego planu AI"):
                    for s in ai.get("sources") or []:
                        st.caption(s)

            color = COLORS.get(p["kind"], "#333")
            st.markdown(f"<div style='background:{color};color:#fff;padding:16px;border-radius:10px;font-size:22px;"
                        f"font-weight:900'>🚨 {html.escape(p['header'])}</div>", unsafe_allow_html=True)
            if p.get("threat") and p["kind"] != "all_clear":
                floor_txt = f" · piętro {p['floor']}" if p.get("floor") else ""
                st.caption(f"Alarm: {p['threat']} · {p['name']} ({p['unit']}) · {p['location']}{floor_txt}")
            rows = "".join(
                f"<div style='display:flex;align-items:center;border-bottom:2px solid #333;padding:10px 0'>"
                f"<div style='font-size:24px;font-weight:900;color:#ffd60a;width:34px'>{i + 1}</div>"
                f"<div style='font-size:36px;width:60px;text-align:center'>{ICONS.get(s['icon'], '•')}</div>"
                f"<div style='font-size:19px;font-weight:700'>{html.escape(s['text'])}</div></div>"
                for i, s in enumerate(p["steps"]))
            st.markdown(f"<div style='background:#000;color:#fff;border-radius:10px;padding:4px 14px'>{rows}</div>",
                        unsafe_allow_html=True)

            step_tpl = T.get(lang, T["pl"])["step"]
            if ai and ai.get("steps"):
                spoken = (ai.get("summary") or p["header"]) + ". " + " ".join(
                    f"{step_tpl.format(n=i + 1)}. {txt}" for i, txt in enumerate(ai["steps"]))
            else:
                spoken = p["header"] + ". " + " ".join(
                    f"{step_tpl.format(n=i + 1)}. {s['text']}" for i, s in enumerate(p["steps"]))
            voice_lang = {"pl": "pl-PL", "en": "en-GB", "uk": "uk-UA"}[lang]
            key = hashlib.md5(spoken.encode()).hexdigest()
            components.html(f"""
<button id="b" style="font-size:20px;font-weight:800;padding:12px 18px;border-radius:10px;border:0;
        background:#ffd60a;width:100%">🔊 Odczytaj instrukcję na głos</button>
<script>
const text = {_json.dumps(spoken)}, lang = "{voice_lang}", key = "{key}";
function say() {{
  const u = new SpeechSynthesisUtterance(text); u.lang = lang; u.rate = 0.95;
  speechSynthesis.cancel(); speechSynthesis.speak(u);
  try {{ localStorage.setItem("lastSpoken", key); localStorage.setItem("voiceOn", "1"); }} catch (e) {{}}
}}
document.getElementById("b").onclick = say;
try {{
  if (localStorage.getItem("voiceOn") === "1" && localStorage.getItem("lastSpoken") !== key) say();
}} catch (e) {{}}
</script>""", height=70)

            if p["kind"] != "all_clear" and not live_plan:
                map_lat, map_lon = p["group_lat"], p["group_lon"]
                map_shelter = p.get("shelter")
                map_route = p.get("route") or []
                map_decision = p.get("decision")
                map_user_label = f"{p['name']} ({p['location']})"

            if p.get("reason"):
                with st.expander("Dlaczego ta decyzja?"):
                    st.write(p["reason"])
            with st.expander("Źródła"):
                for s in p.get("sources", []):
                    st.caption(s)

    st.divider()
    st.subheader("🗺️ Mapa sytuacji i kierunek ewakuacji (na żywo)")
    _render_live_map(map_lat, map_lon, map_shelter, map_route, active_hazards, all_shelters, map_user_label, map_decision)
    st.caption("🚶/🏃 start ewakuacji · 🟢🛡️/🏁 cel · animowana linia = bezpieczna trasa (omija wszystkie koła zagrożeń!) · "
               "⛔ 🔥/☣️/💥/🌊/☢️ = ZAKAZ PRZEJŚCIA · 🏠 zostań w budynku · 🔒 uszczelnij · ⬆️ wyższe piętro.")

# ══════════════════════════════════════════════════════════════════════════
# ZAKŁADKA 2: REJESTRACJA MIESZKAŃCA W CZASIE POKOJU (BEZ PODGLĄDU INNYCH!)
# ══════════════════════════════════════════════════════════════════════════
with tab_reg:
    st.subheader("📝 Zarejestruj swój profil przed kryzysem")
    st.caption("Dane zostają wyłącznie w Twojej lokalnej jednostce (uczelnia / akademik / szkoła / osiedle) – bez internetu i chmury.")
    reg_places = place_names()
    with st.form("rejestracja_user"):
        r_name = st.text_input("Imię lub pseudonim")
        r_unit = st.selectbox("Twoja jednostka / obiekt (sieć lokalna)", UNITS,
                              index=UNITS.index(DEFAULT_UNIT) if DEFAULT_UNIT in UNITS else 0)
        r_loc = st.selectbox("Gdzie zwykle przebywasz (ulica / budynek)?", reg_places)
        col_a, col_b, col_c = st.columns(3)
        r_people = col_a.number_input("Liczba osób", 1, 20, 1)
        r_floor = col_b.number_input("Piętro (0 = parter)", 0, 40, 0)
        r_elev = col_c.checkbox("W budynku jest winda", value=False)
        r_age = st.text_input("Wiek / skład rodziny (opcjonalnie)", placeholder="np. 74 lata albo rodzice 35 l., dzieci 2 i 6 l.")
        c1, c2, c3 = st.columns(3)
        r_wheel = c1.checkbox("♿ wózek / bez schodów")
        r_senior = c2.checkbox("👵 senior")
        r_kids = c3.checkbox("🧒 małe dzieci")
        r_details = st.text_area(
            "Dodatkowa sytuacja zdrowotna, medyczna lub życiowa (opcjonalnie – dla lokalnego AI)",
            placeholder="np. koncentrator tlenu na prąd, silna klaustrofobia w podziemiach, insulina w lodówce, "
                        "osoba niewidoma z psem przewodnikiem, 9. miesiąc ciąży, po operacji biodra...",
            height=95,
        )
        r_consent = st.checkbox("Zgadzam się na przechowywanie moich danych wyłącznie lokalnie w mojej jednostce (bez internetu).")
        r_sent = st.form_submit_button("Zarejestruj profil", type="primary", use_container_width=True)

    if r_sent:
        if not r_name.strip() or not r_consent:
            st.error("Podaj imię/pseudonim i zaznacz zgodę.")
        else:
            needs = ", ".join(n for n, on in (("wózek", r_wheel), ("senior", r_senior), ("dzieci", r_kids)) if on)
            reg = register_resident(r_name, r_loc, needs, int(r_people),
                                    age_info=r_age, floor=int(r_floor),
                                    has_elevator=r_elev, details=r_details, unit=r_unit)
            st.success("Zarejestrowano! Zapisz swój kod:")
            st.markdown(f"<div style='font-size:60px;font-weight:900;letter-spacing:8px'>{reg['code']}</div>",
                        unsafe_allow_html=True)
            if reg.get("needs_ai_review"):
                st.info("🧠 Twój profil zawiera szczególne ograniczenia – podczas alarmu lokalne AI "
                        "przygotuje indywidualny plan dopasowany do Twojej sytuacji.")
            st.write(f"Wpisz kod **{reg['code']}** w zakładce „Moja instrukcja” albo zapisz adres `?kod={reg['code']}`.")

st.session_state["_mi_fp"] = db_fingerprint()
st.caption(f"Ostatnia zmiana alarmu: {alert_now['updated_at']} · synchronizacja automatyczna przy zmianie stanu")
if st.checkbox("⚡ Synchronizuj mapę i instrukcję na żywo (co 3 s przy zmianie)", value=True):
    @st.fragment(run_every=3)
    def _mi_watch():
        if db_fingerprint() != st.session_state.get("_mi_fp"):
            st.rerun(scope="app")

    _mi_watch()
