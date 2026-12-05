"""
UMOWA MIĘDZY CZŁONKAMI ZESPOŁU – lista narzędzi, które widzi agent.

Nazwy, argumenty i klucze wyników są stałe. Każdy wynik zawiera klucz "source",
żeby agent mógł podać źródło. Narzędzia wymagające zatwierdzenia operatora
same o nie proszą (core/runtime.request_approval → session/request_permission w ACP).
"""
from tools.broadcast import broadcast_alert
from tools.evacuation import (add_hazard, all_clear, assign_evacuation, find_shelters, get_status,
                              report_group, report_shelter_status, set_threat, what_to_take)
from tools.families import (check_family, find_person, link_family, register_person,
                            unaccompanied_minors)

TOOLS = [
    # alarm i skutki uderzeń
    set_threat, add_hazard, report_shelter_status,
    # ewakuacja
    report_group, assign_evacuation, broadcast_alert, find_shelters, get_status, what_to_take,
    # odwołanie alarmu
    all_clear,
    # rodziny
    register_person, link_family, find_person, check_family, unaccompanied_minors,
]

# Krótkie opisy dla operatora w IDE (tytuł wywołania narzędzia)
TITLES = {
    "set_threat": "Ogłoszenie alarmu", "add_hazard": "Nowa strefa zagrożenia",
    "report_shelter_status": "Stan schronu", "report_group": "Rejestracja grupy",
    "assign_evacuation": "Wybór schronu i trasy", "broadcast_alert": "Komunikat (syrena + głos + piktogramy)",
    "find_shelters": "Schrony w pobliżu", "get_status": "Stan sytuacji", "what_to_take": "Co zabrać",
    "all_clear": "Odwołanie alarmu", "register_person": "Rejestracja osoby",
    "link_family": "Powiązanie rodzinne", "find_person": "Szukanie osoby",
    "check_family": "Czy rodzina jest bezpieczna", "unaccompanied_minors": "Dzieci bez opiekuna",
}
