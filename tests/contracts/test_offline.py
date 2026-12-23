"""A leitura padrão não abre conexão pelo Python.

O limite do que se vê aqui está na fixture `no_network`: o Tesseract, que roda
como subprocesso, fica de fora. A leitura com o PP-OCR de verdade está em
`tests/integration/test_offline_ppocr.py`.
"""

import contextlib
import socket

import pytest
from tests.support import FakeVLM, make_pdf

from docaudit import process

CPF_LINE = "CPF 529.982.247-25"


class ConnectingReader(FakeVLM):
    """Um leitor que se declara local e abre conexão, calado sobre a recusa."""

    def __init__(self, connect):
        super().__init__(text=CPF_LINE)
        self.connect = connect

    def read(self, view):
        with contextlib.suppress(OSError):
            self.connect()
        return super().read(view)


def test_default_read_opens_no_connection(no_network):
    result = process(make_pdf(f"BT /F1 12 Tf 100 400 Td ({CPF_LINE}) Tj ET"))
    assert [e.value for e in result.entities] == ["529.982.247-25"]
    assert no_network == []


def test_cheap_cascade_opens_no_connection(no_network, scanned_doc):
    """Sem texto na página, a cascata passa da camada ao leitor seguinte."""
    reader = FakeVLM(text=CPF_LINE)
    result = process(scanned_doc, cheap=["text_layer", reader])
    assert reader.calls == 5
    assert [e.value for e in result.entities] == ["529.982.247-25"] * 5
    assert no_network == []


def _connect_by_socket():
    with socket.socket() as s:
        s.connect(("127.0.0.1", 9))


def _connect_by_error_code():
    with socket.socket() as s:
        s.connect_ex(("127.0.0.1", 9))


@pytest.mark.parametrize(
    ("connect", "seen"),
    [
        (_connect_by_socket, "connect"),
        (_connect_by_error_code, "connect_ex"),
        (lambda: socket.create_connection(("127.0.0.1", 9)), "create_connection"),
        (lambda: socket.getaddrinfo("exemplo.invalid", 443), "getaddrinfo"),
        (lambda: socket.gethostbyname("exemplo.invalid"), "gethostbyname"),
        (lambda: socket.gethostbyname_ex("exemplo.invalid"), "gethostbyname_ex"),
    ],
)
def test_a_reader_that_connects_is_seen(no_network, scanned_doc, connect, seen):
    """A leitura termina igual, e só a lista de tentativas denuncia o leitor."""
    result = process(scanned_doc, cheap=[ConnectingReader(connect)], pages={0})
    assert result.entities
    assert no_network == [seen]
