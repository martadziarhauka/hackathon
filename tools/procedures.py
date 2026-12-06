"""
Lokalna baza wiedzy (procedury w data/procedures/*.md).
Pozwala agentowi cytować konkretne pliki i sekcje procedur zamiast polegać na pamięci modelu.
"""
import re
from pathlib import Path

from core.config import DATA
from core.geo import _fold

PROC_DIR = DATA / "procedures"


def _parse_file(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    rel = f"data/procedures/{path.name}"
    title = path.stem.replace("_", " ")
    doc_sources = []
    sections: list[dict] = []
    cur_heading = "Ogólne"
    cur_lines: list[str] = []

    for line in text.splitlines():
        if line.startswith("# "):
            title = line[2:].strip()
            continue
        if line.startswith("## "):
            if cur_lines:
                sections.append({"file": rel, "title": title, "section": cur_heading,
                                 "content": "\n".join(cur_lines).strip(), "doc_sources": list(doc_sources)})
            cur_heading = line[3:].strip()
            cur_lines = []
            continue
        if re.match(r"^\*\*Źródł[oa]:\*\*", line):
            src_line = re.sub(r"^\*\*Źródł[oa]:\*\*\s*", "", line).strip()
            if src_line:
                doc_sources.append(src_line)
        cur_lines.append(line)

    if cur_lines:
        sections.append({"file": rel, "title": title, "section": cur_heading,
                         "content": "\n".join(cur_lines).strip(), "doc_sources": list(doc_sources)})
    return [s for s in sections if s["content"]]


def _all_sections() -> list[dict]:
    if not PROC_DIR.exists():
        return []
    out = []
    for path in sorted(PROC_DIR.glob("*.md")):
        out.extend(_parse_file(path))
    return out


def _tokens(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", _fold(text)) if len(w) >= 3]


def _score(query: str, sec: dict) -> float:
    q_toks = _tokens(query)
    if not q_toks:
        return 0.0
    head_txt = _fold(f"{sec['file']} {sec['title']} {sec['section']}")
    body_txt = _fold(sec["content"])
    score = 0.0
    for tok in q_toks:
        stem = tok[:max(3, len(tok) - 2)]
        if tok in head_txt:
            score += 4.0
        elif stem in head_txt:
            score += 2.5
        if tok in body_txt:
            score += 2.0
        elif stem in body_txt:
            score += 1.0
    return score


def get_procedure(topic: str = "") -> dict:
    """Wyszukuje zasady postępowania w lokalnych plikach procedur (data/procedures/*.md)
    i zwraca konkretne pliki oraz sekcje do zacytowania operatorowi.

    Args:
        topic: dokładne słowa kluczowe z pytania użytkownika (np. rodzaj zagrożenia lub choroby);
            puste zwraca spis wszystkich plików procedur
    """
    sections = _all_sections()
    if not sections:
        return {"found": False, "message": "Brak plików procedur w data/procedures/.", "source": ["data/procedures/"]}

    if not (topic or "").strip():
        catalog = [{"file": s["file"], "title": s["title"], "section": s["section"]} for s in sections]
        return {"found": True, "procedures": catalog,
                "source": sorted({s["file"] for s in sections})}

    ranked = sorted(((s, _score(topic, s)) for s in sections), key=lambda x: -x[1])
    hits = [s for s, sc in ranked if sc > 0][:3]
    if not hits:
        return {"found": False, "message": f"Brak sekcji procedur pasujących do „{topic}”.",
                "available_sections": [f"{s['file']} § {s['section']}" for s in sections],
                "source": sorted({s["file"] for s in sections})}

    matches = []
    sources = []
    for s in hits:
        cite_str = f"{s['file']} § {s['section']}"
        if s["doc_sources"]:
            cite_str += f" ({'; '.join(d for d in s['doc_sources'] if d)})"
        sources.append(cite_str)
        matches.append({"file": s["file"], "title": s["title"], "section": s["section"], "content": s["content"]})
    return {"found": True, "topic": topic, "matches": matches, "source": sources}
