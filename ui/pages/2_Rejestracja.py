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
st.title("📝 Rejestracja mieszkańca")
st.caption("Zarejestruj się wcześniej. Gdy zostanie ogłoszony alarm, w „Mojej instrukcji” zobaczysz, "
           "dokąd iść albo czy zostać w budynku – bez internetu.")

places = sorted({p["name"] for p in all_places() if not p["kind"].startswith("critical")})
with st.form("rejestracja"):
    name = st.text_input("Imię i nazwisko")
    location = st.selectbox("Gdzie zwykle przebywasz (dom, akademik, uczelnia, praca)?", places)
    people = st.number_input("Ile osób (Ty + osoby pod Twoją opieką)", 1, 20, 1)
    c1, c2, c3 = st.columns(3)
    wheel = c1.checkbox("♿ wózek / nie chodzę po schodach")
    senior = c2.checkbox("👵 osoba starsza")
    kids = c3.checkbox("🧒 małe dzieci")
    consent = st.checkbox("Zgadzam się na przechowywanie tych danych lokalnie w sztabie (bez internetu).")
    sent = st.form_submit_button("Zarejestruj")

if sent:
    if not name or not consent:
        st.error("Podaj imię i zaznacz zgodę.")
    else:
        needs = ", ".join(n for n, on in (("wózek", wheel), ("senior", senior), ("dzieci", kids)) if on)
        r = register_resident(name, location, needs, int(people))
        st.success("Zarejestrowano!")
        st.markdown(f"<div style='font-size:22px'>Twój kod:</div>"
                    f"<div style='font-size:64px;font-weight:900;letter-spacing:8px'>{r['code']}</div>",
                    unsafe_allow_html=True)
        st.write("Zapisz kod. Otwórz „Moja instrukcja” i wpisz go – albo zapisz zakładkę z adresem "
                 f"`.../Moja_instrukcja?kod={r['code']}`.")

with st.expander("Zarejestrowani mieszkańcy (widok sztabu)"):
    with get_conn() as conn:
        st.dataframe([dict(r) for r in conn.execute(
            "SELECT code AS kod, name AS imię, location AS miejsce, people AS osoby, needs AS potrzeby FROM residents")],
            use_container_width=True)
