"""A broken picture installs nothing (src/services/ultralytics_import.py)."""

import ast
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
OWN_PROCESS = {"example_finder_model.py", "field_prepare.py"}  # they run in a process of their own, closed off (OFFLINE_ENV)


def test_pillow_keeps_its_own_opener_and_nothing_is_installed():
    code = ("import io\nfrom PIL import Image\nopener = Image.open\n"
            "from src.services.ultralytics_import import ultralytics\nultralytics().FastSAM\n"
            "from ultralytics.utils import AUTOINSTALL\n"
            "try:\n    Image.open(io.BytesIO(b'no picture'))\nexcept Exception as e:\n    print(type(e).__name__, AUTOINSTALL, Image.open is opener)\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, cwd=SRC.parent)
    assert done.stdout.strip().splitlines()[-1:] == ["UnidentifiedImageError False True"], done.stderr[-1500:]


def test_nobody_else_brings_it_into_the_app():
    found = set()
    for path in SRC.rglob("*.py"):
        if path.name.startswith("test_") or path.name == "ultralytics_import.py":
            continue
        assert "__import__(" not in path.read_text(), f"{path.name}: to ask for a version, runtime_audit.package_status loads nothing"
        for node in ast.walk(ast.parse(path.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            if any(name.split(".")[0] == "ultralytics" for name in names):
                found.add(path.name)
    assert found <= OWN_PROCESS, "import it with ultralytics_import.ultralytics()"
