"""Paths and settings. Everything stays on this machine."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get("LABUKDB_LAB_DATA", ROOT / "data"))  # made on first run; never committed
UI = ROOT / "frontend" / "dist"
TESTS = ROOT / "tests"  # the Lab's own tests: SQL files with their answers, and the baseline a run is judged against
LABUKDB = Path(os.environ.get("LABUKDB_LAB_SERVER", ROOT / "server" / "target"))  # the Java agent, built by Maven from server/pom.xml


def _settings():
    """lab.json, your own paths. Not committed; lab.example.json shows the format."""
    try:
        return json.loads((ROOT / "lab.json").read_text("utf8"))
    except FileNotFoundError:
        return {}


# A folder of Delta tables to read, such as labuk-library's data/lake. Read-only: the Lab never writes there.
_library = os.environ.get("LABUKDB_LAB_LIBRARY") or _settings().get("library")
LIBRARY = (ROOT / _library).resolve() if _library else None

# labukDB's own Flight server, the jar labukDB ships: `mvn install` (or package) in labukDB makes it. The Lab runs this jar as it is.
_jar = os.environ.get("LABUKDB_SERVER_JAR") or _settings().get("server_jar")
SERVER_JAR = (ROOT / _jar).resolve() if _jar else ROOT.parent / "labukDB" / "labukdb-server-app" / "target" / "labukdb-server-app.jar"

DATA.mkdir(parents=True, exist_ok=True)

# Test each new build of labukDB by itself while the web Lab is open (see watch.py). On unless lab.json says "watch": false.
WATCH = os.environ.get("LABUKDB_LAB_WATCH", "1") != "0" and _settings().get("watch", True) is not False
