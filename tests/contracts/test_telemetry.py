"""A telemetria dos motores está desligada quando o leitor pede o motor.

Cada caso roda num interpretador novo: no processo do pytest, outro teste já
pode ter importado o motor. Um localizador de módulos anota o ambiente no
primeiro pedido de cada motor e recusa o import. Nada carrega, nada baixa.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

ENGINES = ("rapidocr", "onnxruntime", "openvino")

RECORD = """
import json, os, sys

seen = {}

class Recorder:
    def find_spec(self, name, path=None, target=None):
        if name in %(engines)r:
            seen.setdefault(name, {
                "ort": os.environ.get("ORT_DISABLE_TELEMETRY"),
                "openvino_telemetry_blocked": sys.modules.get("openvino_telemetry", 0) is None,
            })
            raise ModuleNotFoundError(name)

for name in %(engines)r:
    sys.modules.pop(name, None)
sys.meta_path.insert(0, Recorder())

from docaudit.backends.%(module)s import %(reader)s

try:
    %(reader)s(%(args)s)._load()
except ModuleNotFoundError:
    pass
print(json.dumps(seen))
"""


def _record(module: str, reader: str, args: str = "", ort: str | None = None) -> dict:
    """O que o leitor encontrou no ambiente ao pedir cada motor, num processo novo."""
    env = {k: v for k, v in os.environ.items() if k != "ORT_DISABLE_TELEMETRY"}
    if ort is not None:
        env["ORT_DISABLE_TELEMETRY"] = ort
    code = RECORD % {"engines": ENGINES, "module": module, "reader": reader, "args": args}
    run = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, env=env
    )
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


@pytest.mark.parametrize(
    ("module", "reader", "args", "first"),
    [
        ("ppocr", "PPOCR", "engine='onnxruntime'", "rapidocr"),
        ("layout", "PPDocLayout", "", "onnxruntime"),
    ],
)
def test_telemetry_is_off_before_the_engine_is_imported(module, reader, args, first) -> None:
    seen = _record(module, reader, args)

    assert first in seen, f"o leitor não pediu {first}: {seen}"
    for name, state in seen.items():
        assert state == {"ort": "1", "openvino_telemetry_blocked": True}, name


def test_a_value_the_caller_set_is_kept() -> None:
    seen = _record("layout", "PPDocLayout", ort="0")

    assert seen["onnxruntime"]["ort"] == "0"
