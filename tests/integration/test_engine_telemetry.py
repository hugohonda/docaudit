"""Uma digitalização lida pelo PP-OCR, nos dois motores, sem a telemetria deles.

A leitura roda num processo novo, com uma pasta pessoal vazia. O ONNX Runtime
guarda nela o identificador do aparelho e a fila de eventos quando a
telemetria está ligada. O OpenVINO envia o evento pelo pacote
`openvino_telemetry`, que não pode ter carregado.

Os dois motores desligam a telemetria sozinhos sob CI. Por isso o processo
roda sem as variáveis de CI que eles consultam: sem isso o teste não
distinguiria nada.

Marcado `slow`: usa o PP-OCR de verdade, e baixa os pesos se faltarem.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from importlib.util import find_spec

import pytest
from tests.support.fixtures import make_notice_pdf

from docaudit.cache import default_cache_path

pytestmark = [pytest.mark.slow, pytest.mark.integration]
pytest.importorskip("rapidocr", reason="precisa do extra `ppocr`")

CI_VARIABLES = (
    "CI",
    "TF_BUILD",
    "GITHUB_ACTIONS",
    "GITLAB_CI",
    "CIRCLECI",
    "TRAVIS",
    "JENKINS_URL",
    "CODEBUILD_BUILD_ID",
    "BUILDKITE",
    "TEAMCITY_VERSION",
    "APPVEYOR",
    "BITBUCKET_BUILD_NUMBER",
    "SYSTEM_TEAMFOUNDATIONCOLLECTIONURI",
)

READ = """
import json, sys
import docaudit
from docaudit.backends.ppocr import PPOCR

result = docaudit.process(sys.argv[1], cheap=[PPOCR(engine=sys.argv[2])])
print(json.dumps({
    "sources": sorted({c.source for c in result.chunks}),
    "entities": [e.value for e in result.entities],
    "engine_loaded": sys.argv[2] in sys.modules,
    "openvino_telemetry": sys.modules.get("openvino_telemetry") is not None,
}))
"""


@pytest.mark.parametrize("engine", ["onnxruntime", "openvino"])
def test_a_scan_is_read_with_engine_telemetry_off(tmp_path, engine) -> None:
    if find_spec(engine) is None:
        pytest.skip(f"precisa do motor {engine}")
    pdf = tmp_path / "edital.pdf"
    pdf.write_bytes(make_notice_pdf(["CPF 529.982.247-25"]))
    home = tmp_path / "home"
    home.mkdir()
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in CI_VARIABLES and k != "ORT_DISABLE_TELEMETRY"
    }
    env |= {
        "HOME": str(home),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "DOCAUDIT_CACHE_DIR": str(default_cache_path().parent),
    }

    run = subprocess.run(
        [sys.executable, "-c", READ, str(pdf), engine],
        capture_output=True,
        text=True,
        timeout=600,
        env=env,
    )

    assert run.returncode == 0, run.stderr
    seen = json.loads(run.stdout.splitlines()[-1])
    assert seen["sources"] == ["ppocr-v5-latin"]
    assert seen["entities"] == ["529.982.247-25"]
    assert seen["engine_loaded"]
    assert not seen["openvino_telemetry"]
    assert list(home.rglob(".onnxruntime")) == [], "o ONNX Runtime gravou o estado da telemetria"
