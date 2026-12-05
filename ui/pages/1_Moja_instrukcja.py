"""
„Moja instrukcja” – strona dla mieszkańca, otwierana w telefonie przez lokalną sieć Wi-Fi (bez internetu).
Mieszkaniec podaje kod z rejestracji, a gdy zostanie ogłoszony alarm, widzi SWOJĄ instrukcję:
dokąd iść albo czy zostać w budynku. Strona odświeża się sama.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import folium  # noqa: E402
import streamlit as st  # noqa: E402
import streamlit.components.v1 as components  # noqa: E402

from audio.templates import ICONS  # noqa: E402
from core.db import ensure_db  # noqa: E402
from core.scenarios import HAZARDS  # noqa: E402
from core.db import get_conn  # noqa: E402
from tools.residents import connect_resident, personal_instruction  # noqa: E402

st.set_page_config(page_title="Moja instrukcja", page_icon="📱", layout="centered")
ensure_db()

COLORS = {"alarm": "#d00000", "stay": "#e85d04", "chemical": "#7b2cbf", "all_clear": "#2b9348", "none": "#457b9d"}
LANG = {"Polski": "pl", "English": "en", "Українська": "uk"}

code = st.query_params.get("kod", "")
code = st.text_input("Twój kod z rejestracji", value=code, max_chars=8).strip().upper()
lang = LANG[st.radio("Język", list(LANG), horizontal=True, label_visibility="collapsed")]
if not code:
    st.info("Wpisz kod, który dostałeś przy rejestracji (np. PW01).")
    st.stop()
st.query_params["kod"] = code

p = personal_instruction(code, lang)
if not p["found"]:
    st.error("Nie ma takiego kodu. Sprawdź kod albo zarejestruj się.")
    st.stop()

# Telefon łączy się automatycznie z najbliższym routerem „sieci kryzysowej” (zapisanej przy rejestracji).
# Na demo można wybrać router ręcznie – tak jakby człowiek był w innym miejscu.
with get_conn() as conn:
    routers = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM routers ORDER BY name")}
if routers:
    ids = list(routers)
    current = (p.get("router") or {}).get("id")
    choice = st.selectbox("📶 Sieć kryzysowa (Wi-Fi bez internetu)", ids,
                          index=ids.index(current) if current in ids else 0,
                          format_func=lambda i: f"{routers[i]['name']} "
                                                f"{'🟢 łączność ze sztabem' if routers[i]['online'] else '🔴 odcięty – działa na kwocie'}")
    if choice != current:
        connect_resident(code, choice)
        p = personal_instruction(code, lang)

if p["kind"] == "none":
    st.markdown(f"<div style='background:{COLORS['none']};color:#fff;padding:18px;border-radius:10px;"
                f"font-size:26px;font-weight:800'>✅ Brak alarmu</div>", unsafe_allow_html=True)
    st.write(f"**{p['name']}** · {p['location']} · osób: {p['people']}" + (f" · potrzeby: {p['needs']}" if p['needs'] else ""))
    st.caption("Gdy zostanie ogłoszony alarm, tutaj pojawi się Twoja osobista instrukcja.")
else:
    color = COLORS.get(p["kind"], "#333")
    st.markdown(f"<div style='background:{color};color:#fff;padding:16px;border-radius:10px;font-size:24px;"
                f"font-weight:900'>🚨 {p['header']}</div>", unsafe_allow_html=True)
    if p.get("threat") and p["kind"] != "all_clear":
        st.caption(f"Zagrożenie: {p['threat']} · {p['name']} · {p['location']}")
    rows = "".join(
        f"<div style='display:flex;align-items:center;border-bottom:2px solid #333;padding:10px 0'>"
        f"<div style='font-size:26px;font-weight:900;color:#ffd60a;width:36px'>{i + 1}</div>"
        f"<div style='font-size:38px;width:64px;text-align:center'>{ICONS.get(s['icon'], '•')}</div>"
        f"<div style='font-size:20px;font-weight:700'>{s['text']}</div></div>"
        for i, s in enumerate(p["steps"]))
    st.markdown(f"<div style='background:#000;color:#fff;border-radius:10px;padding:4px 14px'>{rows}</div>",
                unsafe_allow_html=True)

    # 🔊 Odczyt na głos w telefonie – synteza mowy wbudowana w telefon (działa bez internetu).
    # Czyta automatycznie, gdy instrukcja się zmieni (po pierwszym dotknięciu przycisku – wymóg przeglądarek).
    import hashlib
    import json as _json
    spoken = p["header"] + ". " + " ".join(f"Krok {i + 1}. {s['text']}" for i, s in enumerate(p["steps"]))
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

    # mapa z trasą
    if p["kind"] != "all_clear":
        m = folium.Map(location=[p["group_lat"], p["group_lon"]], zoom_start=16)
        folium.Marker([p["group_lat"], p["group_lon"]], tooltip="Tu jesteś",
                      icon=folium.Icon(color="blue", icon="user", prefix="fa")).add_to(m)
        if p.get("shelter"):
            s = p["shelter"]
            folium.Marker([s["lat"], s["lon"]], tooltip=s["name"],
                          icon=folium.Icon(color="green", icon="shield", prefix="fa")).add_to(m)
        if p.get("route"):
            folium.PolyLine(p["route"], color="#0077b6", weight=7).add_to(m)
            m.fit_bounds([[p["group_lat"], p["group_lon"]]] + p["route"])
        for h in p["hazards"]:
            folium.Circle([h["lat"], h["lon"]], radius=h["radius_m"], color="#e63946", fill=True, fill_opacity=0.3,
                          tooltip=f"{HAZARDS[h['type']]['label']}: {h['location']}").add_to(m)
        fig = folium.Figure(width="100%", height="420px")
        m.add_to(fig)
        components.html(fig.render(), height=430)
    if p.get("reason"):
        with st.expander("Dlaczego ta decyzja?"):
            st.write(p["reason"])
    with st.expander("Źródła"):
        for s in p.get("sources", []):
            st.caption(s)

st.caption(f"Ostatnia zmiana stanu alarmu: {p['updated']} · strona odświeża się co 10 s")
if st.checkbox("Odświeżaj automatycznie", value=True):
    time.sleep(10)
    st.rerun()
