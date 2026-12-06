"""
Strona zwykłego użytkownika („Moja instrukcja”): działa z kodem z rejestracji (np. PW01, SE01)
albo bez rejestracji. Pozwala samemu opisać / zgłosić zagrożenie, uzyskać konkretną odpowiedź
od lokalnego AI lub szybkiego algorytmu i widzieć na żywo mapę z kierunkiem ewakuacji i strefami.
"""
import hashlib
import html
import json as _json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import folium  # noqa: E402
import streamlit as st  # noqa: E402
import streamlit.components.v1 as components  # noqa: E402
from folium.plugins import AntPath, Fullscreen  # noqa: E402

from audio.templates import ICONS, T  # noqa: E402
from core.config import MAP_CENTER, MAP_ZOOM  # noqa: E402
from core.db import db_fingerprint, ensure_db, get_conn  # noqa: E402
from core.geo import all_places  # noqa: E402
from core.scenarios import HAZARDS, THREATS  # noqa: E402
from tools.evacuation import add_hazard  # noqa: E402
from tools.residents import assess_personal_situation, connect_resident, personal_instruction  # noqa: E402

st.set_page_config(page_title="Moja instrukcja – Mieszkaniec", page_icon="📱", layout="centered")
ensure_db()

COLORS = {"alarm": "#d00000", "stay": "#e85d04", "chemical": "#7b2cbf", "all_clear": "#2b9348", "none": "#457b9d"}
HAZARD_COLORS = {"strike": "#1b1b1b", "fire": "#e63946", "collapse": "#8d6e63", "uxo": "#f4a261",
                 "chemical": "#7b2cbf"}
HAZARD_ICONS = {"strike": "💥", "fire": "🔥", "collapse": "🏚️", "uxo": "💣", "chemical": "☣️"}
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


def _db_hazards_and_shelters():
    with get_conn() as conn:
        hz = [dict(r) for r in conn.execute("SELECT * FROM hazards WHERE active = 1")]
        sh = [dict(r) for r in conn.execute("SELECT * FROM shelters WHERE type != 'open_space'")]
        al = dict(conn.execute("SELECT * FROM alert_state WHERE id = 1").fetchone())
    return al, hz, sh


def _render_live_map(user_lat, user_lon, shelter, route, hazards, shelters, user_label="Tu jesteś"):
    center = [user_lat, user_lon] if (user_lat is not None and user_lon is not None) else list(MAP_CENTER)
    zoom = 15 if user_lat is not None else MAP_ZOOM
    fig = folium.Figure(width="100%", height="430px")
    m = folium.Map(location=center, zoom_start=zoom, tiles="OpenStreetMap", width="100%", height="100%").add_to(fig)
    Fullscreen(position="topright", title="Pełny ekran", title_cancel="Zamknij").add_to(m)

    # strefy zagrożenia (aktualne z bazy w czasie rzeczywistym)
    for h in hazards:
        hcol = HAZARD_COLORS.get(h["type"], "#e63946")
        hlab = f"{HAZARDS[h['type']]['label']}: {h['location']} ({int(h['radius_m'])} m)"
        folium.Circle([h["lat"], h["lon"]], radius=h["radius_m"], color=hcol, weight=3,
                      fill=True, fill_opacity=0.35, tooltip=hlab).add_to(m)
        folium.Marker(
            [h["lat"], h["lon"]], tooltip=hlab,
            icon=folium.DivIcon(html=f"<div style='font-size:22px;text-shadow:0 0 4px #fff'>"
                                     f"{HAZARD_ICONS.get(h['type'], '⚠️')}</div>"),
        ).add_to(m)

    # pobliskie schrony (metro + otwarte/zamknięte)
    chosen_id = shelter["id"] if (shelter and "id" in shelter) else None
    for s in shelters:
        if s["id"] == chosen_id:
            continue
        if s["kind"] != "metro" and s["status"] == "open" and s["occupancy"] == 0:
            continue
        col = "gray" if s["status"] == "closed" else "red" if s["status"] == "full" else "lightgreen"
        icon = "train" if s["kind"] == "metro" else "car"
        folium.Marker([s["lat"], s["lon"]],
                      tooltip=f"{s['name']} ({s['occupancy']}/{s['capacity']}, {s['status']})",
                      icon=folium.Icon(color=col, icon=icon, prefix="fa")).add_to(m)

    bounds = []
    if user_lat is not None and user_lon is not None:
        folium.Marker([user_lat, user_lon], tooltip=user_label,
                      icon=folium.Icon(color="blue", icon="user", prefix="fa")).add_to(m)
        bounds.append([user_lat, user_lon])
    if shelter:
        folium.Marker([shelter["lat"], shelter["lon"]], tooltip=f"CEL: {shelter['name']}",
                      icon=folium.Icon(color="green", icon="shield", prefix="fa")).add_to(m)
        bounds.append([shelter["lat"], shelter["lon"]])
    if route and len(route) >= 2:
        AntPath(
            locations=route,
            color="#0077b6",
            pulse_color="#ffd60a",
            weight=7,
            opacity=0.9,
            delay=650,
            dash_array=[12, 20],
            tooltip=f"Kierunek do: {shelter['name']}" if shelter else "Wyznaczona trasa",
        ).add_to(m)
        bounds.extend(route)
    if len(bounds) >= 2:
        m.fit_bounds(bounds, padding=(25, 25))
    components.html(fig.render(), height=445)


# ── Pasek górny: opcjonalny kod + język + aktualny stan alarmu ────────────
alert_now, active_hazards, all_shelters = _db_hazards_and_shelters()
st.title("📱 Moja instrukcja i zgłaszanie zagrożeń")

top1, top2 = st.columns([2, 1])
code = top1.text_input("Kod z rejestracji (opcjonalnie – np. PW01, SE01, RD01)",
                       value=st.query_params.get("kod", ""), max_chars=8).strip().upper()
lang = LANG[top2.radio("Język", list(LANG), horizontal=True, label_visibility="collapsed")]
if code:
    st.query_params["kod"] = code
elif "kod" in st.query_params:
    del st.query_params["kod"]

p = personal_instruction(code, lang) if code else {"found": False}
if code and not p["found"]:
    st.warning("Nie ma takiego kodu w bazie. Możesz dalej zgłaszać zagrożenia poniżej albo zarejestrować się w menu „Rejestracja”.")
    p = {"found": False}

# ── 1. Użytkownik sam wpisuje zagrożenie / sytuację → odpowiedź AI lub algorytmu ──
st.subheader("🆘 Zgłoś zagrożenie lub zapytaj, co teraz zrobić")
tab_ai, tab_algo = st.tabs(["🤖 Opisz własnymi słowami (Lokalne AI)", "⚡ Szybkie zgłoszenie / trasa (Algorytm)"])

with tab_ai:
    with st.form("user_ai_form"):
        default_hint = (f"Jestem ({p['name']}, kod {code}, {p['location']}, piętro {p['floor']}). "
                        if p.get("found") else "")
        user_q = st.text_area(
            "Opisz co się dzieje, gdzie jesteś i jakie masz ograniczenia",
            placeholder="Np. Mam 69 lat, ledwo chodzę, mieszkam na Hożej, słyszę alarm rakiet balistycznych – co mam robić?\n"
                        "Albo: Pali się budynek na ul. Tamka, jest gęsty dym!",
            height=90,
        )
        ask_ai = st.form_submit_button("🧠 Zapytaj lokalnego Agenta AI i zaktualizuj mapę", type="primary",
                                       use_container_width=True)
    if ask_ai and user_q.strip():
        with st.spinner("Lokalny model AI (Ollama) analizuje sytuację, liczy trasy i aktualizuje mapę…"):
            try:
                from agent.llm import Agent
                sid = f"user_{code or 'guest'}"
                agent_key = f"user_agent_{sid}"
                if agent_key not in st.session_state:
                    st.session_state[agent_key] = Agent(session_id=sid)
                captured_assess = {}
                tool_trace = []

                def _on_user_ev(kind, data):
                    if kind == "tool_call":
                        tool_trace.append(data["name"])
                    elif kind == "tool_result" and data["ok"] and data["name"] == "assess_personal_situation":
                        captured_assess.update(data["result"])

                full_prompt = default_hint + user_q.strip()
                ans = _with_auto_approve(st.session_state[agent_key].run_turn, full_prompt, _on_user_ev)
                st.session_state["user_ai_answer"] = {"text": ans, "tools": tool_trace}
                if captured_assess:
                    st.session_state["user_live_plan"] = captured_assess
                st.rerun()
            except Exception as e:  # noqa: BLE001
                st.error(f"Lokalny model AI (Ollama) nie odpowiada: {e}. Użyj zakładki „⚡ Szybkie zgłoszenie (Algorytm)” obok.")

with tab_algo:
    places = place_names()
    def_loc = p["location"] if (p.get("found") and p["location"] in places) else ("Hoża" if "Hoża" in places else places[0])
    with st.form("user_algo_form"):
        u1, u2 = st.columns(2)
        u_loc = u1.selectbox("Gdzie jesteś / gdzie jest zagrożenie?", places, index=places.index(def_loc))
        u_th = u2.selectbox("Jakie zagrożenie?", list(USER_THREATS), format_func=lambda k: USER_THREATS[k])
        u3, u4, u5 = st.columns([1, 1, 2])
        u_floor = u3.number_input("Piętro", 0, 40, int(p.get("floor") or 0) if p.get("found") else 0)
        u_outage = u4.checkbox("Brak prądu", value=bool(alert_now["power_outage"]))
        u_report = u5.checkbox("📢 Zgłoś zagrożenie na wspólnej mapie (dla wszystkich)",
                               value=True, help="Dla pożaru, skażenia, uderzenia, zawalenia lub niewybuchu dodaje strefę na mapę i przelicza trasy innych.")
        u_sit = st.text_input("Twoja sytuacja / ograniczenia (opcjonalnie)",
                              value=(", ".join(x for x in (p.get("needs"), p.get("details")) if x) if p.get("found") else ""),
                              placeholder="np. 69 lat, ledwo chodzę, wózek, dziecko z astmą, dym na klatce")
        run_algo = st.form_submit_button("⚡ Sprawdź co robić i pokaż kierunek na mapie", type="primary",
                                         use_container_width=True)
    if run_algo:
        if u_report and u_th in HAZARDS:
            hz_res = _with_auto_approve(add_hazard, u_th, u_loc, 0, u_sit or f"zgłoszenie użytkownika ({u_loc})")
            st.session_state["user_hazard_notice"] = hz_res.get("summary")
        th_for_assess = "fire_building" if u_th in ("fire", "collapse") else ("shelling" if u_th in ("strike", "uxo") else u_th)
        res = assess_personal_situation(u_loc, th_for_assess, u_sit, int(u_floor),
                                        bool(p.get("has_elevator")) if p.get("found") else False, u_outage)
        st.session_state["user_live_plan"] = res
        st.session_state.pop("user_ai_answer", None)
        st.rerun()

if st.session_state.get("user_hazard_notice"):
    st.warning("📢 " + st.session_state.pop("user_hazard_notice"))

# ── 2. Wynik odpowiedzi AI lub algorytmu dla bieżącego zgłoszenia (zsynchronizowany z bazą!) ──
live_plan = st.session_state.get("user_live_plan")
if live_plan and live_plan.get("group_id"):
    # Jeśli w międzyczasie pojawiło się nowe zagrożenie i baza przeliczyła trasę tej grupy, aktualizujemy ją na żywo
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
                shelter=dict(sh_now) if sh_now else None,
                walk_min=g_now["walk_min"] or 0,
                route=_json.loads(g_now["route"] or "[]"),
                streets=_json.loads(g_now["streets"] or "[]"),
            )
            st.session_state["user_live_plan"] = live_plan

ai_ans = st.session_state.get("user_ai_answer")
if ai_ans:
    st.markdown(
        "<div style='background:#0f172a;color:#fff;padding:14px 16px;border-radius:10px;"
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

# ── 3. Zarejestrowany mieszkaniec: punkt sieci + instrukcja alarmowa ──────
map_lat = live_plan.get("lat") if live_plan else None
map_lon = live_plan.get("lon") if live_plan else None
map_shelter = live_plan.get("shelter") if live_plan else None
map_route = live_plan.get("route") if live_plan else []
map_user_label = f"Twoja lokalizacja ({live_plan['location']})" if live_plan else "Tu jesteś"

if p.get("found"):
    st.divider()
    with get_conn() as conn:
        routers = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM routers ORDER BY name")}
    if routers:
        ids = list(routers)
        current = (p.get("router") or {}).get("id")
        choice = st.selectbox("📶 Punkt sieci lokalnej (Wi-Fi bez internetu)", ids,
                              index=ids.index(current) if current in ids else 0,
                              format_func=lambda i: f"{routers[i]['name']} "
                                                    f"{'🟢 online' if routers[i]['online'] else '🔴 odcięty – pula lokalna'}")
        if choice != current:
            connect_resident(code, choice)
            p = personal_instruction(code, lang)

    if p["kind"] == "none":
        st.markdown(f"<div style='background:{COLORS['none']};color:#fff;padding:14px;border-radius:10px;"
                    f"font-size:20px;font-weight:800'>✅ Brak ogłoszonego alarmu ogólnego</div>",
                    unsafe_allow_html=True)
        floor_txt = f" · piętro {p['floor']}" + (" (winda)" if p.get("has_elevator") else " (bez windy)") if p.get("floor") else " · parter"
        st.write(f"**{p['name']}** · {p['location']}{floor_txt} · osób: {p['people']}"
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
            st.caption(f"Alarm: {p['threat']} · {p['name']} · {p['location']}{floor_txt}")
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
            map_user_label = f"{p['name']} ({p['location']})"

        if p.get("reason"):
            with st.expander("Dlaczego ta decyzja?"):
                st.write(p["reason"])
        with st.expander("Źródła"):
            for s in p.get("sources", []):
                st.caption(s)

        if p["kind"] != "all_clear" and p.get("needs_ai_review") and not ai:
            if st.button("🧠 Wygeneruj indywidualny plan AI dla mojego profilu", use_container_width=True):
                with st.spinner("Lokalne AI analizuje Twój profil i procedury…"):
                    try:
                        from agent.llm import Agent
                        prompt = (f"Przeanalizuj indywidualnie przypadek mieszkańca o kodzie {code}. "
                                  f"Wywołaj get_resident_profile(\"{code}\") i zapisz konkretny plan przez save_resident_advice.")
                        _with_auto_approve(Agent(session_id=f"resident_{code}").run_turn, prompt)
                        st.rerun()
                    except Exception as e:  # noqa: BLE001
                        st.error(f"Nie udało się połączyć z Ollamą: {e}")

# ── 4. Mapa na żywo (ZAWSZE widoczna – pokazuje zagrożenia i animowany kierunek) ──
st.divider()
st.subheader("🗺️ Mapa sytuacji i kierunek ewakuacji (na żywo)")
_render_live_map(map_lat, map_lon, map_shelter, map_route, active_hazards, all_shelters, map_user_label)
st.caption("🔵 Twoja pozycja · 🟢🛡️ wybrany schron · animowana linia = kierunek marszu · 🔥/☣️/💥 = aktywne strefy zagrożenia.")

# ── 5. Inteligentne odświeżanie na żywo (przeładowuje TYLKO po zmianie w bazie) ──
st.session_state["_mi_fp"] = db_fingerprint()
st.caption(f"Ostatnia zmiana alarmu: {alert_now['updated_at']} · mapa synchronizuje się automatycznie przy każdej zmianie")
if st.checkbox("⚡ Synchronizuj mapę i instrukcję na żywo (co 3 s przy zmianie)", value=True):
    @st.fragment(run_every=3)
    def _mi_watch():
        if db_fingerprint() != st.session_state.get("_mi_fp"):
            st.rerun(scope="app")

    _mi_watch()
