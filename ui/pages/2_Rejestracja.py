"""
Rejestracja mieszkańca – PRZED kryzysem. Dane zostają wyłącznie na lokalnym komputerze sztabu.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import streamlit as st  # noqa: E402

from core.db import ensure_db, get_conn  # noqa: E402
from core.geo import all_places  # noqa: E402
from tools.residents import register_resident  # noqa: E402

st.set_page_config(page_title="Rejestracja mieszkańca", page_icon="📝", layout="centered")
ensure_db()
st.title("📝 Rejestracja mieszkańca (w czasie pokoju)")
st.caption("Zarejestruj się wcześniej. Standardowe przypadki dostają natychmiastowy plan z góry (bez przepełnień). "
           "Jeśli wpiszesz nietypową sytuację zdrowotną lub rodzinną, lokalny agent AI dobierze dla Ciebie indywidualny plan.")

places = sorted({p["name"] for p in all_places() if not p["kind"].startswith("critical")})
with st.form("rejestracja"):
    name = st.text_input("Imię i nazwisko (albo pseudonim)")
    location = st.selectbox("Gdzie zwykle przebywasz (dom, akademik, uczelnia, praca)?", places)
    col_a, col_b, col_c = st.columns(3)
    people = col_a.number_input("Liczba osób", 1, 20, 1)
    floor = col_b.number_input("Piętro (0 = parter)", 0, 40, 0)
    has_elevator = col_c.checkbox("W budynku jest winda", value=False)
    age_info = st.text_input("Wiek / skład rodziny (opcjonalnie)", placeholder="np. 74 lata albo rodzice 35 l., dzieci 2 i 6 l.")
    c1, c2, c3 = st.columns(3)
    wheel = c1.checkbox("♿ wózek / nie chodzę po schodach")
    senior = c2.checkbox("👵 osoba starsza")
    kids = c3.checkbox("🧒 małe dzieci")
    details = st.text_area(
        "Dodatkowa sytuacja zdrowotna, medyczna lub życiowa (opcjonalnie – analizowana przez lokalne AI)",
        placeholder="np. koncentrator tlenu na prąd, silna klaustrofobia w podziemiach, insulina w lodówce, "
                    "osoba niewidoma z psem przewodnikiem, 9. miesiąc ciąży, po operacji biodra...",
        height=95,
    )
    consent = st.checkbox("Zgadzam się na przechowywanie tych danych wyłącznie lokalnie (bez internetu i chmury).")
    sent = st.form_submit_button("Zarejestruj")

if sent:
    if not name or not consent:
        st.error("Podaj imię/pseudonim i zaznacz zgodę.")
    else:
        needs = ", ".join(n for n, on in (("wózek", wheel), ("senior", senior), ("dzieci", kids)) if on)
        r = register_resident(name, location, needs, int(people),
                              age_info=age_info, floor=int(floor),
                              has_elevator=has_elevator, details=details)
        st.success("Zarejestrowano!")
        st.markdown(f"<div style='font-size:22px'>Twój kod:</div>"
                    f"<div style='font-size:64px;font-weight:900;letter-spacing:8px'>{r['code']}</div>",
                    unsafe_allow_html=True)
        if r.get("needs_ai_review"):
            st.info("🧠 Twój profil zawiera nietypowe ograniczenia – podczas alarmu lokalny agent AI "
                    "przygotuje indywidualny plan dopasowany do Twojej sytuacji.")
        st.write("Zapisz kod. Otwórz „Moja instrukcja” i wpisz go – albo zapisz zakładkę z adresem "
                 f"`.../Moja_instrukcja?kod={r['code']}`.")

with st.expander("Zarejestrowani mieszkańcy (widok punktu)"):
    with get_conn() as conn:
        st.dataframe([dict(r) for r in conn.execute(
            """SELECT code AS kod, name AS imię, location AS miejsce, floor AS piętro, people AS osoby,
                      needs AS potrzeby, details AS opis_dla_AI FROM residents""")],
            use_container_width=True)
