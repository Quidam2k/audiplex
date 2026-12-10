"""#5848 A2: every HTTP route Pantheon calls (contracts/pantheon_seam.json) is a route this
server registers, with that method. Renaming or dropping one breaks Pantheon silently otherwise."""
import json
import re
from pathlib import Path

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "pantheon_seam.json"


def _norm(path: str) -> str:
    return re.sub(r"\{[^}]*\}", "{id}", path)


def test_every_contract_route_is_registered():
    from audiplex.main import app
    routes = {(m, _norm(r.path)) for r in app.routes for m in (getattr(r, "methods", None) or ())}
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    missing = [f"{e['method']} {e['path']}" for e in contract["http"]
               if (e["method"], _norm(e["path"])) not in routes]
    assert not missing, f"routes Pantheon calls are gone: {missing}"


def test_contract_names_no_drive_paths():
    text = CONTRACT.read_text(encoding="utf-8")
    assert not re.search(r"[A-Za-z]:[\\/]", text)  # public repo
