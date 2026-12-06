"""
Dopisuje agenta do ~/.jetbrains/acp.json (konfiguracja agentów ACP w JetBrains IDE / Air).
Istniejące wpisy zostają; poprzednia wersja pliku zapisywana jest jako acp.json.bak.

    python scripts/install_acp.py
"""
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Python z wirtualnego środowiska projektu (.venv) – tam są zainstalowane biblioteki.
# Nie używamy .resolve(): zamieniłoby ścieżkę .venv na systemowego Pythona bez bibliotek.
venv_python = next((p for p in (ROOT / ".venv" / "bin" / "python",
                                ROOT / ".venv" / "Scripts" / "python.exe") if p.exists()), None)
python = venv_python if venv_python else Path(sys.executable)
cfg_path = Path.home() / ".jetbrains" / "acp.json"
cfg_path.parent.mkdir(parents=True, exist_ok=True)

cfg = {}
if cfg_path.exists():
    shutil.copy(cfg_path, cfg_path.with_suffix(".json.bak"))
    cfg = json.loads(cfg_path.read_text(encoding="utf-8") or "{}")

cfg.setdefault("agent_servers", {})["Koordynator Ewakuacji"] = {
    "command": str(python),
    "args": [str(ROOT / "main.py")],
    "env": {"PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
}
cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"Zapisano {cfg_path}:\n{json.dumps(cfg, ensure_ascii=False, indent=2)}")
print("\nW IDE: AI Chat / Air → wybierz agenta „Koordynator Ewakuacji” (w razie potrzeby zrestartuj IDE).")
