# Po odwołaniu alarmu – zasady dla agenta

**Źródło:** PSP, „Alarmowanie i reagowanie w sytuacji zagrożenia z powietrza” (17.09.2026), rozdz. 7 – https://www.gov.pl/attachment/00a840e8-3a2c-4c51-89c7-a92aff6bf04b

- Odwołanie: ciągły, jednostajny dźwięk syreny przez 3 minuty albo komunikat głosowy powtórzony trzy razy.
- Zmieniaj zachowanie dopiero po oficjalnym odwołaniu lub wyraźnym komunikacie służb.
- Nadal stosuj się do poleceń służb.
- Uważaj na uszkodzone budynki, pożary, linie energetyczne i podejrzane przedmioty.

## Reguła w agencie (założenie projektu)
- Ludzie wychodzą ze schronów **falami** co `RELEASE_WAVE_MIN` minut (core/config.py), najpierw ze schronów najbardziej zatłoczonych, żeby uniknąć tłoku przy wyjściach.
- Agent podaje, których stref zagrożenia unikać w drodze powrotnej.
