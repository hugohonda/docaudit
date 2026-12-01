# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Leitor que serve linhas já guardadas, sem ler a página.

Uma leitura paga, de qualquer leitor, pode ser servida de novo sem chamar o
leitor. Quem chama guarda as linhas e diz onde encontrá-las: `lookup` recebe a
página e devolve as linhas dela, nas coordenadas da página inteira, como
`Result.chunks` as traz. O formato guardado é o do docaudit, e não o de um
fornecedor. A leitura feita fora do docaudit vira linhas com `Chunk.make`.

O leitor serve só as linhas cujo `source` é o nome dele. Assim, `lookup` pode
devolver todas as linhas de uma página de um `Result`, e o leitor fica com as
do leitor que ele substitui.

A página pode chegar num recorte ou girada, porque a leitura barata a leu
assim. As linhas cujo centro cai no recorte são levadas a ele por
`RegionView.from_page`, e o giro de cada linha é descontado do giro da vista.
`process()` as leva de volta à página, como faz com as de qualquer leitor.

Nada sai da máquina, e o leitor não conta gasto: a leitura já foi paga.
Entra como instância, e não pelo nome.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from docaudit.types import Chunk

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from docaudit.pdf import PageView, RegionView
    from docaudit.types import Page

__all__ = ["StoredRead"]


class StoredRead:
    """Serve as linhas que `lookup` guardou para a página, no recorte e no giro da vista."""

    external = False

    def __init__(
        self,
        name: str,
        output_version: str,
        lookup: Callable[[Page], Sequence[Chunk] | None],
    ) -> None:
        """Diz de que leitor são as linhas e onde encontrá-las.

        Args:
            name: o `source` das linhas guardadas. É também o nome do leitor.
            output_version: a versão do que foi guardado. Entra na chave do
                cache: outra leitura guardada com o mesmo nome precisa de
                outra versão.
            lookup: recebe a página (`Page.doc_id` e `Page.index` a
                identificam) e devolve as linhas dela, nas coordenadas da
                página inteira, ou None quando não há leitura guardada. Sem
                linhas, o leitor devolve uma lista vazia: na cascata barata,
                o leitor seguinte lê a página; como leitor caro, a página
                fica com a leitura barata. Com `cache=`, a lista vazia também
                vai para o cache: a linha guardada depois só aparece com
                outra `output_version`.

        Raises:
            ValueError: `name` ou `output_version` vazio.
        """
        if not name or not output_version:
            raise ValueError("name e output_version são obrigatórios")
        self.name = name
        self.output_version = output_version
        self.lookup = lookup

    def read(self, view: PageView) -> Sequence[Chunk]:
        """As linhas guardadas da página, como o leitor de origem as devolveria para `view`."""
        stored = [c for c in self.lookup(view.page) or () if c.source == self.name]
        if view.box is None:
            return stored
        region = cast("RegionView", view)
        box = view.box
        out: list[Chunk] = []
        for chunk in stored:
            middle_x = (chunk.bbox.x0 + chunk.bbox.x1) / 2
            middle_y = (chunk.bbox.y0 + chunk.bbox.y1) / 2
            if not (box.x0 <= middle_x <= box.x1 and box.y0 <= middle_y <= box.y1):
                continue
            bbox = region.from_page(chunk.bbox)
            # Como em `read_region`, que faz o caminho inverso: a caixa e o giro mudam,
            # o id é cunhado de novo sobre a caixa, e o recorte não tem ordem de leitura.
            out.append(
                chunk.model_copy(
                    update={
                        "bbox": bbox,
                        "id": Chunk.make_id(
                            Chunk.key_of(view.page), bbox, chunk.source, chunk.text, page=chunk.page
                        ),
                        "reading_order": None,
                        "region": None,
                        "turn": (chunk.turn - view.turn) % 360,
                    }
                )
            )
        return out
