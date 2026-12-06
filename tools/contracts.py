"""
UMOWA MIĘDZY CZŁONKAMI ZESPOŁU – lista narzędzi, które widzi agent.

Nazwy, argumenty i klucze wyników są stałe. Każdy wynik zawiera klucz "source",
żeby agent mógł podać źródło. Narzędzia wymagające zatwierdzenia operatora
same o nie proszą (core/runtime.request_approval → session/request_permission w ACP).
"""
from tools.broadcast import broadcast_alert
from tools.evacuation import (add_hazard, all_clear, evacuate_group, find_shelters, get_status,
                              report_shelter_status, set_threat, what_to_take)
from tools.families import (check_family, find_person, link_family, register_person,
                            unaccompanied_minors)
from tools.procedures import get_procedure
from tools.residents import (assess_personal_situation, get_resident_profile, list_complex_residents,
                             save_resident_advice)

TOOLS = [
    # alarm i skutki uderzeń
    set_threat, add_hazard, report_shelter_status,
    # ewakuacja – model widzi JEDNO narzędzie dla grup (evacuate_group), żeby nie gubił kroków.
    # report_group i assign_evacuation zostają w kodzie (używa ich evacuate_group i demo), ale nie w liście.
    evacuate_group, broadcast_alert, find_shelters, get_status, what_to_take, get_procedure,
    # odwołanie alarmu
    all_clear,
    # rodziny
    register_person, link_family, find_person, check_family, unaccompanied_minors,
    # nietypowe przypadki mieszkańców (Poziom 2: indywidualna ocena AI na podstawie wolnego opisu)
    assess_personal_situation, list_complex_residents, get_resident_profile, save_resident_advice,
]

# Bezpieczny, ograniczony zestaw narzędzi dostępny w publicznym Panelu Mieszkańca
# (mieszkaniec NIE ma dostępu do set_threat, all_clear, add_hazard, broadcast_alert ani danych innych osób)
USER_TOOL_NAMES = {"assess_personal_situation", "find_shelters", "get_procedure", "what_to_take"}

# Krótkie opisy dla operatora w IDE (tytuł wywołania narzędzia)
TITLES = {
    "set_threat": "Ogłoszenie alarmu", "add_hazard": "Nowa strefa zagrożenia",
    "report_shelter_status": "Stan schronu", "evacuate_group": "Ewakuacja grupy (schron + komunikat)", "report_group": "Rejestracja grupy",
    "assign_evacuation": "Wybór schronu i trasy", "broadcast_alert": "Komunikat (syrena + głos + piktogramy)",
    "find_shelters": "Schrony w pobliżu", "get_status": "Stan sytuacji", "what_to_take": "Co zabrać",
    "get_procedure": "Procedury (baza wiedzy)",
    "all_clear": "Odwołanie alarmu", "register_person": "Rejestracja osoby",
    "link_family": "Powiązanie rodzinne", "find_person": "Szukanie osoby",
    "check_family": "Czy rodzina jest bezpieczna", "unaccompanied_minors": "Dzieci bez opiekuna",
    "assess_personal_situation": "Indywidualna ocena sytuacji mieszkańca",
    "list_complex_residents": "Mieszkańcy wymagający oceny AI",
    "get_resident_profile": "Profil mieszkańca (szczególne potrzeby)",
    "save_resident_advice": "Zapis indywidualnego planu AI",
}
