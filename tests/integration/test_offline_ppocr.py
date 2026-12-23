"""Com os pesos já baixados, o PP-OCR lê uma digitalização sem buscá-los de novo na rede.

O teste não cobre a telemetria dos motores, que não passa pelo `socket` deste
processo. O OpenVINO envia um evento de uso ao ser importado, por um processo
filho. O ONNX Runtime tem um remetente próprio, em código nativo.

Marcado `slow`: usa o PP-OCR de verdade, e baixa os pesos se faltarem.
"""

from __future__ import annotations

import pytest
from tests.support.fixtures import make_notice_pdf

import docaudit

pytestmark = [pytest.mark.slow, pytest.mark.integration]
pytest.importorskip("rapidocr", reason="precisa do extra `ppocr`")

from docaudit.backends.ppocr import PPOCR  # noqa: E402


@pytest.fixture(scope="module")
def weights() -> None:
    """Os pesos no disco. O escopo de módulo os põe lá antes de `no_network` fechar a rede."""
    PPOCR().prepare()


@pytest.mark.usefixtures("weights")
def test_default_cascade_reads_a_scan_without_fetching_weights(no_network) -> None:
    """A cascata padrão monta um leitor novo: a carga dos pesos também corre sem rede."""
    result = docaudit.process(make_notice_pdf(["CPF 529.982.247-25"]))
    assert {c.source for c in result.chunks} == {"ppocr-v5-latin"}
    assert [e.value for e in result.entities] == ["529.982.247-25"]
    assert no_network == []
