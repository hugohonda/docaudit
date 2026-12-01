"""`StoredRead`: as linhas guardadas de um leitor, servidas de novo sem ler a página."""

from __future__ import annotations

import pytest
from tests.support import ReaderContract

from docaudit.backends.stored import StoredRead
from docaudit.types import BBox, Chunk

_LINE = BBox(x0=0.1, y0=0.2, x1=0.6, y1=0.25)


class TestStoredReadContract(ReaderContract):
    @pytest.fixture
    def reader(self, scanned_view):
        """Uma linha guardada para a página com texto; nada para as outras."""
        page = scanned_view.page
        kept = [Chunk.make(page, _LINE, "guardado", "uma linha", confidence=0.9)]
        return StoredRead("guardado", "1", lambda asked: kept if asked == page else None)


def test_only_the_lines_of_the_reader_it_stands_for_are_served(scanned_view):
    """`lookup` pode devolver todas as linhas de um `Result`: ficam as do leitor de origem."""
    page = scanned_view.page
    mixed = [
        Chunk.make(page, _LINE, "caro", "lida pelo caro"),
        Chunk.make(page, _LINE, "text_layer", "lida pela camada"),
    ]
    reader = StoredRead("caro", "1", lambda _page: mixed)
    assert [c.text for c in reader.read(scanned_view)] == ["lida pelo caro"]


def test_a_page_without_a_stored_reading_gives_no_lines(scanned_view):
    """Sem leitura guardada, a lista vazia deixa a cascata seguir para o leitor seguinte."""
    assert StoredRead("caro", "1", lambda _page: None).read(scanned_view) == []


def test_a_crop_gets_only_the_lines_inside_it_in_its_own_coordinates(scanned_view):
    """No recorte, a linha de fora fica de fora, e a de dentro volta à página sem mudar."""
    page = scanned_view.page
    lines = [
        Chunk.make(page, _LINE, "caro", "dentro"),
        Chunk.make(page, BBox(x0=0.1, y0=0.8, x1=0.6, y1=0.85), "caro", "fora"),
    ]
    crop = scanned_view.region(BBox(x0=0.0, y0=0.1, x1=1.0, y1=0.4), turn=180)
    (served,) = StoredRead("caro", "1", lambda _page: lines).read(crop)

    assert served.text == "dentro"
    assert served.turn == 180
    back = crop.to_page(served.bbox)
    assert (back.x0, back.y0, back.x1, back.y1) == pytest.approx(
        (_LINE.x0, _LINE.y0, _LINE.x1, _LINE.y1)
    )


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_from_page_undoes_to_page(scanned_view, turn):
    """Uma caixa do recorte, levada à página e trazida de volta, é a mesma caixa."""
    crop = scanned_view.region(BBox(x0=0.2, y0=0.1, x1=0.8, y1=0.5), turn=turn)
    box = BBox(x0=0.1, y0=0.3, x1=0.4, y1=0.35)
    again = crop.from_page(crop.to_page(box))
    assert (again.x0, again.y0, again.x1, again.y1) == pytest.approx(
        (box.x0, box.y0, box.x1, box.y1)
    )


def test_a_name_and_a_version_are_required():
    """A versão entra na chave do cache: sem ela, outra leitura guardada serviria a antiga."""
    with pytest.raises(ValueError, match="obrigatórios"):
        StoredRead("caro", "", lambda _page: None)
