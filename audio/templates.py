"""
Szablony komunikatów krok po kroku (PL / EN / UA) i komunikaty wizualne (piktogramy).

Model językowy NIE pisze treści komunikatu – tekst powstaje z szablonu, a pola
(schron, ulice, czas) pochodzą z obliczeń. Dzięki temu nie ma halucynacji.
"""
import html
import json

from core.config import OUTPUTS
from core.scenarios import CHEMICAL_SEALED, STAY_IN_PLACE, WHAT_TO_TAKE

ICONS = {
    "alarm": "🚨", "take": "🎒", "go": "➡️", "metro": "🚇", "parking": "🅿️", "shelter": "🛡️",
    "building": "🏢", "walls": "🧱", "no_window": "🪟🚫", "no_elevator": "🛗🚫", "radio": "📻",
    "warning": "⚠️", "up": "⬆️", "window_closed": "🔒🪟", "no_fan": "🌀🚫", "wait": "⏳",
    "no_touch": "✋", "step_free": "♿", "avoid": "⛔", "stairs_down": "⬇️", "drop": "🧎",
}

T = {
    "pl": {
        "alarm": "Alarm! Sektor {sector}, {location}.",
        "who_all": "Dla wszystkich osób w tym miejscu.",
        "who_step_free": "Dla osób na wózkach i z ograniczoną mobilnością.",
        "take": "Zabierz: {what}.",
        "go_streets": "Idź: {streets}.",
        "go_plain": "Idź pieszo najkrótszą bezpieczną drogą.",
        "target": "Cel: {shelter}, {minutes} minut marszu.",
        "step_free": "Trasa bez schodów.",
        "avoid": "Nie idź w stronę: {places}.",
        "no_elevator": "Nie korzystaj z windy.",
        "stay": "Zostań w budynku.",
        "step": "Krok {n}",
        "what": "dokumenty, leki, telefon",
        "all_clear_header": "Alarm odwołany",
        "inside_shelter": "Uwaga: jesteś w strefie zagrożenia ({kind} – {location}). Oddal się trasą poniżej.",
        "inside_stay": "Uwaga: w pobliżu {kind} ({location}). Jeśli zagrożony jest Twój budynek – wyjdź i oddal się od niego, potem schroń się w innym budynku.",
        "hazard_labels": {"strike": "miejsce uderzenia", "fire": "pożar",
                          "collapse": "zawalony budynek", "uxo": "niewybuch"},
    },
    "en": {
        "alarm": "Air raid alert! Sector {sector}, {location}.",
        "who_all": "For everyone at this location.",
        "who_step_free": "For wheelchair users and people with limited mobility.",
        "take": "Take: {what}.",
        "go_streets": "Walk via: {streets}.",
        "go_plain": "Walk by the shortest safe route.",
        "target": "Go to: {shelter}, {minutes} minutes on foot.",
        "step_free": "Step-free route.",
        "avoid": "Do not go towards: {places}.",
        "no_elevator": "Do not use elevators.",
        "stay": "Stay inside the building.",
        "step": "Step {n}",
        "what": "documents, medicines, phone",
        "all_clear_header": "All-clear – alert cancelled",
        "inside_shelter": "Warning: you are inside a hazard zone ({kind} – {location}). Leave via the route below.",
        "inside_stay": "Warning: {kind} nearby ({location}). If your building is at risk, leave it immediately and shelter in another building.",
        "hazard_labels": {"strike": "impact site", "fire": "fire",
                          "collapse": "collapsed building", "uxo": "unexploded ordnance"},
    },
    "uk": {
        "alarm": "Повітряна тривога! Сектор {sector}, {location}.",
        "who_all": "Для всіх людей у цьому місці.",
        "who_step_free": "Для людей на візках і з обмеженою мобільністю.",
        "take": "Візьміть: {what}.",
        "go_streets": "Ідіть: {streets}.",
        "go_plain": "Ідіть пішки найкоротшим безпечним шляхом.",
        "target": "Укриття: {shelter}, {minutes} хвилин пішки.",
        "step_free": "Маршрут без сходів.",
        "avoid": "Не йдіть у бік: {places}.",
        "no_elevator": "Не користуйтеся ліфтом.",
        "stay": "Залишайтеся в будівлі.",
        "step": "Крок {n}",
        "what": "документи, ліки, телефон",
        "all_clear_header": "Відбій повітряної тривоги",
        "inside_shelter": "Увага: ви в зоні небезпеки ({kind} – {location}). Відійдіть за маршрутом нижче.",
        "inside_stay": "Увага: поблизу {kind} ({location}). Якщо ваша будівля під загрозою – вийдіть і перейдіть до іншої будівлі.",
        "hazard_labels": {"strike": "місце удару", "fire": "пожежа",
                          "collapse": "зруйнована будівля", "uxo": "нерозірваний боєприпас"},
    },
}

# Tłumaczenia stałych instrukcji z core/scenarios.py
TRANSLATIONS = {
    "Zostań w budynku. Nie wychodź na zewnątrz.": {
        "en": "Stay inside the building. Do not go outside.",
        "uk": "Залишайтеся в будівлі. Не виходьте назовні."},
    "Przejdź do pomieszczenia w środku budynku, przy ścianach nośnych – między tobą a ulicą co najmniej dwie ściany.": {
        "en": "Move to a room in the middle of the building, by load-bearing walls – at least two walls between you and the street.",
        "uk": "Перейдіть до приміщення в центрі будівлі, біля несучих стін – щонайменше дві стіни між вами і вулицею."},
    "Trzymaj się z dala od okien i ścian zewnętrznych.": {
        "en": "Keep away from windows and outer walls.",
        "uk": "Тримайтеся подалі від вікон і зовнішніх стін."},
    "Nie korzystaj z windy.": {"en": "Do not use elevators.", "uk": "Не користуйтеся ліфтом."},
    "Słuchaj komunikatów. Nie wychodź, zanim alarm zostanie odwołany.": {
        "en": "Listen to announcements. Do not leave before the all-clear.",
        "uk": "Слухайте повідомлення. Не виходьте до відбою тривоги."},
    "Zostań w budynku. Nie schodź do piwnic ani podziemi.": {
        "en": "Stay inside. Do not go to basements or underground.",
        "uk": "Залишайтеся в будівлі. Не спускайтеся в підвали чи підземні приміщення."},
    "Zamknij i uszczelnij okna, drzwi i otwory wentylacyjne.": {
        "en": "Close and seal windows, doors and vents.",
        "uk": "Зачиніть і ущільніть вікна, двері та вентиляційні отвори."},
    "Wyłącz klimatyzację i wentylację.": {
        "en": "Turn off air conditioning and ventilation.",
        "uk": "Вимкніть кондиціонер і вентиляцію."},
    "Jeśli możesz, przejdź na wyższe piętro.": {
        "en": "If you can, move to a higher floor.",
        "uk": "Якщо можете, перейдіть на вищий поверх."},
    "Czekaj na komunikaty służb.": {"en": "Wait for official announcements.", "uk": "Чекайте повідомлень служб."},
    "Wychodź dopiero, gdy twój sektor zostanie wywołany.": {
        "en": "Leave only when your sector is called.",
        "uk": "Виходьте лише тоді, коли оголосять ваш сектор."},
    "Uważaj na uszkodzone budynki, pożary i zerwane linie energetyczne.": {
        "en": "Watch out for damaged buildings, fires and downed power lines.",
        "uk": "Остерігайтеся пошкоджених будівель, пожеж та обірваних ліній електропередач."},
    "Nie dotykaj podejrzanych przedmiotów – odsuń się i zgłoś je.": {
        "en": "Do not touch suspicious objects – step back and report them.",
        "uk": "Не торкайтеся підозрілих предметів – відійдіть і повідомте про них."},
    "Nadal słuchaj poleceń służb.": {
        "en": "Continue following instructions from emergency services.",
        "uk": "Продовжуйте виконувати вказівки служб."},
}


def tr(text: str, lang: str) -> str:
    return text if lang == "pl" else TRANSLATIONS.get(text, {}).get(lang, text)


def build_message(group: dict, shelter: dict | None, hazards: list[dict], lang: str = "pl") -> dict:
    """Komunikat krok po kroku dla grupy: lista kroków (ikona + tekst) i pełny tekst do odczytu."""
    t = T.get(lang, T["pl"])
    steps = []
    decision = group["decision"]
    if decision == "shelter" and shelter:
        what = WHAT_TO_TAKE["text"] if lang == "pl" else t["what"]
        steps.append({"icon": "take", "text": t["take"].format(what=what)})
        streets = json.loads(group.get("streets") or "[]")
        steps.append({"icon": "go", "text": t["go_streets"].format(streets=", ".join(streets[:4]))
                      if streets else t["go_plain"]})
        icon = shelter["kind"] if shelter["kind"] in ICONS else "shelter"
        steps.append({"icon": icon, "text": t["target"].format(
            shelter=shelter["name"], minutes=max(1, round(group["walk_min"] or 1)))})
        if group.get("step_free"):
            steps.append({"icon": "step_free", "text": t["step_free"]})
        avoid = sorted({h["location"] for h in hazards if h.get("location")})
        if avoid:
            steps.append({"icon": "avoid", "text": t["avoid"].format(places=", ".join(avoid[:3]))})
        steps.append({"icon": "no_elevator", "text": t["no_elevator"]})
        kind = "alarm"
    else:
        base = CHEMICAL_SEALED if decision == "stay_sealed" else STAY_IN_PLACE
        steps = [{"icon": s["icon"], "text": tr(s["text"], lang)} for s in base["steps"]]
        kind = "chemical" if decision == "stay_sealed" else "stay"

    # grupa stoi w strefie pożaru / uderzenia / zawalenia → najpierw ostrzeżenie (we wszystkich językach)
    from core.geo import haversine_m
    labels = t["hazard_labels"]
    inside = [h for h in hazards if h["type"] in labels
              and haversine_m(group["lat"], group["lon"], h["lat"], h["lon"]) <= h["radius_m"]]
    if inside:
        h = inside[0]
        key = "inside_shelter" if decision == "shelter" else "inside_stay"
        warn = t[key].format(kind=labels[h["type"]], location=h["location"])
        steps.insert(0, {"icon": "warning", "text": warn})

    who = t["who_step_free"] if group.get("step_free") else t["who_all"]
    header = t["alarm"].format(sector=group.get("sector") or "-", location=group.get("location") or "-") + " " + who
    spoken = header + " " + " ".join(f"{t['step'].format(n=i + 1)}: {s['text']}" for i, s in enumerate(steps))
    return {"kind": kind, "header": header, "steps": steps, "text": spoken, "language": lang}


def write_visual(broadcast_id: int, msg: dict, sources: list[str]) -> str:
    """Komunikat wizualny dla osób niesłyszących: duże, kontrastowe piktogramy (plik HTML)."""
    OUTPUTS.mkdir(parents=True, exist_ok=True)
    path = OUTPUTS / f"komunikat_{broadcast_id}.html"
    color = {"alarm": "#d00000", "stay": "#e85d04", "chemical": "#7b2cbf", "all_clear": "#2b9348"}[msg["kind"]]
    rows = "".join(
        f'<div class="step"><div class="n">{i + 1}</div><div class="ic">{ICONS.get(s["icon"], "•")}</div>'
        f'<div class="tx">{html.escape(s["text"])}</div></div>' for i, s in enumerate(msg["steps"]))
    src = "<br>".join(html.escape(s) for s in sources)
    path.write_text(f"""<!DOCTYPE html><html lang="{msg['language']}"><head><meta charset="utf-8">
<title>{html.escape(msg['header'])}</title><meta http-equiv="refresh" content="30">
<style>
body{{margin:0;background:#000;color:#fff;font-family:Arial,Helvetica,sans-serif}}
.head{{background:{color};font-size:7vw;font-weight:900;padding:2vw 3vw;text-transform:uppercase;
       animation:blink 1s steps(2) infinite}}
@keyframes blink{{50%{{opacity:.75}}}}
.step{{display:flex;align-items:center;border-bottom:.4vw solid #333;padding:1.5vw 3vw}}
.n{{font-size:6vw;font-weight:900;color:#ffd60a;width:8vw}}
.ic{{font-size:8vw;width:16vw;text-align:center}}
.tx{{font-size:4vw;font-weight:700;line-height:1.2}}
.src{{font-size:1.2vw;color:#aaa;padding:1vw 3vw}}
</style></head><body>
<div class="head">{ICONS['alarm']} {html.escape(msg['header'])}</div>{rows}
<div class="src">Źródła: {src}</div></body></html>""", encoding="utf-8")
    return str(path)
