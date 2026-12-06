"""
Sieć kryzysowa: routery Wi-Fi (bez internetu) i KWOTY MIEJSC w schronach.

Jak to działa:
  * Routery tylko przekazują sygnał – decyzje podejmuje jeden agent ze wspólną bazą.
  * Przy ogłoszeniu alarmu sztab dzieli wolne miejsca: każdy router dostaje kwotę
    (ile osób może skierować do danego schronu), reszta zostaje w puli sztabu.
  * Niezużyta kwota jest ZAREZERWOWANA. Router odcięty od sztabu może dalej kierować ludzi,
    ale tylko w ramach swojej kwoty – więc schron nigdy się nie przepełni.
  * Router z łącznością może „pożyczyć” wolne miejsca z puli sztabu i z kwot innych routerów online.
  * Po odzyskaniu łączności przydziały zrobione offline są synchronizowane ze sztabem.

Niezmiennik: zajęte miejsca + niewykorzystane kwoty ≤ pojemność schronu.
"""
from core.config import QUOTA_SHARE, WALK_SPEED_MPS
from core.geo import haversine_m
from core.scenarios import allowed_types, time_budget_min

SOURCE = ["lokalna baza (data/koordynator.db) – routery i kwoty"]


def _routers(conn) -> dict[str, dict]:
    return {r["id"]: dict(r) for r in conn.execute("SELECT * FROM routers")}


def _unused(conn) -> dict[tuple[str, int], int]:
    return {(q["router_id"], q["shelter_id"]): max(0, q["quota"] - q["used"])
            for q in conn.execute("SELECT * FROM quotas")}


def allocate_quotas(conn, threat: str | None) -> dict:
    """Dzieli wolne miejsca w schronach między routery (proporcjonalnie do liczby
    zarejestrowanych mieszkańców w ich zasięgu). Wywoływane przy ogłoszeniu alarmu."""
    conn.execute("DELETE FROM quotas")
    routers = _routers(conn)
    if not routers:
        return {"routers": 0, "quotas": 0}
    demand = {rid: 50 for rid in routers}                       # minimalna kwota dla każdego routera
    for r in conn.execute("SELECT router_id, SUM(people) p FROM residents WHERE router_id IS NOT NULL "
                          "GROUP BY router_id"):
        demand[r["router_id"]] = demand.get(r["router_id"], 50) + r["p"] * 3
    reach_m = WALK_SPEED_MPS * time_budget_min(threat) * 60 * 0.8   # prosta linia < trasa piesza
    n = 0
    for s in conn.execute("SELECT * FROM shelters WHERE status = 'open'").fetchall():
        if s["type"] not in allowed_types(threat):
            continue
        free = s["capacity"] - s["occupancy"]
        near = [rid for rid, r in routers.items()
                if haversine_m(r["lat"], r["lon"], s["lat"], s["lon"]) <= reach_m]
        if free <= 0 or not near:
            continue
        pool = int(free * QUOTA_SHARE)
        total = sum(demand[rid] for rid in near)
        for rid in near:
            q = int(pool * demand[rid] / total)
            if q > 0:
                conn.execute("INSERT INTO quotas (router_id, shelter_id, quota) VALUES (?, ?, ?)",
                             (rid, s["id"], q))
                n += 1
    return {"routers": len(routers), "quotas": n, "share": QUOTA_SHARE}


def available(conn, router_id: str | None) -> dict[int, int]:
    """Ile miejsc w każdym schronie może przydzielić dany router (None = sztab/operator)."""
    routers = _routers(conn)
    unused = _unused(conn)
    online = router_id is None or bool(routers.get(router_id, {}).get("online", 1))
    out = {}
    for s in conn.execute("SELECT id, capacity, occupancy FROM shelters"):
        sid = s["id"]
        all_unused = sum(v for (r, sh), v in unused.items() if sh == sid)
        unalloc = max(0, s["capacity"] - s["occupancy"] - all_unused)
        own = unused.get((router_id, sid), 0) if router_id else 0
        if not online:
            out[sid] = own                                  # odcięty router: tylko własna kwota
        else:
            borrow = sum(v for (r, sh), v in unused.items()
                         if sh == sid and r != router_id and routers.get(r, {}).get("online", 1))
            out[sid] = own + unalloc + borrow
    return out


def consume(conn, router_id: str | None, shelter_id: int, people: int) -> dict:
    """Zużywa miejsca: najpierw własna kwota, potem pula sztabu, potem kwoty innych routerów online."""
    left = people
    detail = {"own_quota": 0, "pool": 0, "borrowed": {}}
    if router_id:
        q = conn.execute("SELECT * FROM quotas WHERE router_id = ? AND shelter_id = ?",
                         (router_id, shelter_id)).fetchone()
        if q:
            take = min(left, max(0, q["quota"] - q["used"]))
            if take:
                conn.execute("UPDATE quotas SET used = used + ? WHERE router_id = ? AND shelter_id = ?",
                             (take, router_id, shelter_id))
                left -= take
                detail["own_quota"] = take
    if left:
        s = conn.execute("SELECT capacity, occupancy FROM shelters WHERE id = ?", (shelter_id,)).fetchone()
        all_unused = sum(v for (r, sh), v in _unused(conn).items() if sh == shelter_id)
        # occupancy w bazie zawiera już tę grupę? – nie: consume wołane PRZED zwiększeniem occupancy
        unalloc = max(0, s["capacity"] - s["occupancy"] - all_unused)
        take = min(left, unalloc)
        left -= take
        detail["pool"] = take
    if left:
        routers = _routers(conn)
        for q in conn.execute("SELECT * FROM quotas WHERE shelter_id = ? AND router_id != ? "
                              "ORDER BY quota - used DESC", (shelter_id, router_id or "")).fetchall():
            if not left:
                break
            if not routers.get(q["router_id"], {}).get("online", 1):
                continue                                    # kwot routerów offline nie ruszamy
            take = min(left, max(0, q["quota"] - q["used"]))
            if take:
                conn.execute("UPDATE quotas SET quota = quota - ? WHERE router_id = ? AND shelter_id = ?",
                             (take, q["router_id"], shelter_id))
                left -= take
                detail["borrowed"][q["router_id"]] = take
    return detail


def release_quota(conn, router_id: str | None, shelter_id: int, people: int) -> None:
    """Zwraca zużycie własnej kwoty routera przy przeliczeniu / zwolnieniu grupy."""
    if not router_id or people <= 0:
        return
    q = conn.execute("SELECT used FROM quotas WHERE router_id = ? AND shelter_id = ?",
                     (router_id, shelter_id)).fetchone()
    if q and q["used"] > 0:
        refund = min(people, q["used"])
        conn.execute("UPDATE quotas SET used = used - ? WHERE router_id = ? AND shelter_id = ?",
                     (refund, router_id, shelter_id))


# ── Narzędzia agenta ──────────────────────────────────────────────────────
def set_router_online(router: str, online: bool) -> dict:
    """Zmienia stan łączności routera sieci kryzysowej ze sztabem (np. zgłoszenie „brak łączności z routerem Tamka”).
    Po odzyskaniu łączności synchronizuje przydziały zrobione offline.

    Args:
        router: identyfikator lub nazwa routera, np. "TAMKA"
        online: true = łączność jest, false = router odcięty od sztabu
    """
    from core.db import ensure_db, get_conn
    ensure_db()
    with get_conn() as conn:
        routers = _routers(conn)
        rid = router.upper() if router.upper() in routers else next(
            (k for k, v in routers.items() if router.lower() in v["name"].lower()), None)
        if not rid:
            raise ValueError(f"Nie ma routera „{router}”. Dostępne: {', '.join(routers)}")
        conn.execute("UPDATE routers SET online = ? WHERE id = ?", (int(online), rid))
        synced = 0
        if online:
            synced = conn.execute("UPDATE groups SET synced = 1 WHERE router_id = ? AND synced = 0",
                                  (rid,)).rowcount
            conn.execute("UPDATE routers SET last_sync = datetime('now','localtime') WHERE id = ?", (rid,))
        quota = conn.execute("SELECT COALESCE(SUM(quota), 0) q, COALESCE(SUM(used), 0) u FROM quotas "
                             "WHERE router_id = ?", (rid,)).fetchone()
    return {"router": rid, "online": online,
            "quota_total": quota["q"], "quota_used": quota["u"],
            "synced_offline_assignments": synced,
            "note": ("Router odcięty – kieruje ludzi tylko w ramach własnej kwoty (bez ryzyka przepełnienia)."
                     if not online else "Łączność przywrócona – przydziały offline zsynchronizowane."),
            "source": SOURCE}


def router_status() -> dict:
    """Stan sieci kryzysowej: routery, łączność ze sztabem, kwoty miejsc (przydzielone / wykorzystane)."""
    from core.db import ensure_db, get_conn
    ensure_db()
    with get_conn() as conn:
        rows = conn.execute("""SELECT r.id, r.name, r.online, r.last_sync,
                                      COALESCE(SUM(q.quota), 0) quota, COALESCE(SUM(q.used), 0) used,
                                      (SELECT COUNT(*) FROM groups g WHERE g.router_id = r.id AND g.synced = 0) pending
                               FROM routers r LEFT JOIN quotas q ON q.router_id = r.id
                               GROUP BY r.id ORDER BY r.id""").fetchall()
    return {"routers": [dict(r) for r in rows], "source": SOURCE}
