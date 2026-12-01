# Reler uma leitura guardada

Uma leitura paga, de qualquer leitor, pode servir de novo sem chamar o leitor.
O [cache](../glossary.md#cache) já faz isso na máquina que leu. Para levar a
leitura a outra máquina, a outro processo ou a outro sistema, guarde as linhas
e sirva-as com `StoredRead`.

O formato guardado é o do docaudit: a lista de `Chunk` da página. Não depende
do fornecedor que leu.

## Guardar

### Durante a leitura

Um leitor que envolve o seu guarda cada página inteira que ele lê. Os outros
atributos são os do leitor envolvido: o nome, a versão e o gasto. O exemplo
supõe um leitor que conta o gasto em `usage`, como o `AzureRead`; para um
leitor sem `usage`, tire a propriedade.

```python
from docaudit.pdf import RegionView
from docaudit.types import BBox, Chunk

WHOLE = BBox(x0=0.0, y0=0.0, x1=1.0, y1=1.0)


class Keep:
    def __init__(self, reader, save):
        self.reader, self.save = reader, save
        self.name, self.external = reader.name, reader.external
        self.output_version = reader.output_version

    @property
    def usage(self):
        return self.reader.usage

    def read(self, view):
        lines = self.reader.read(view)
        # A página girada chega como um recorte da página inteira, em outro giro.
        if view.box is None:
            self.save(view.page, list(lines))
        elif isinstance(view, RegionView) and view.box == WHOLE:
            self.save(
                view.page,
                [
                    Chunk.make(
                        view.page,
                        view.to_page(c.bbox),
                        c.source,
                        c.text,
                        confidence=c.confidence,
                        turn=(view.turn + c.turn) % 360,
                    )
                    for c in lines
                ],
            )
        return lines
```

`save` recebe a página e as linhas nas coordenadas da página inteira. O
recorte de uma linha, com `reread="region"`, não é guardado: ele não é a
página. Guarde só o que veio de um leitor pago: `Keep` vale para qualquer um.

### Depois da leitura

`Result.chunks` traz as linhas de cada leitor nas coordenadas da página
inteira, com o giro de cada linha. Guarde as do leitor que custou:

```python
import json

from docaudit import process

result = process("autos.pdf", policy="evidence", strong=reader, allow_external=True)
lines = [c.model_dump(mode="json") for c in result.chunks if c.source == reader.name]
with open("leitura.json", "w") as f:
    json.dump(lines, f)
```

Só a linha que ficou no resultado é guardada. A linha do leitor caro que a
cascata recusou não volta: para guardar tudo o que o leitor leu, guarde
durante a leitura.

## Reler

```python
import json

from docaudit import process
from docaudit.backends.stored import StoredRead
from docaudit.types import Chunk

with open("leitura.json") as f:
    kept = [Chunk.model_validate(c) for c in json.load(f)]
by_page = {}
for chunk in kept:
    by_page.setdefault(chunk.page, []).append(chunk)

stored = StoredRead(reader.name, reader.output_version, lambda page: by_page.get(page.index))
result = process("autos.pdf", policy="evidence", strong=stored)
```

- **`name`** é o `source` das linhas guardadas. O leitor serve só essas: as
  linhas de outros leitores no mesmo arquivo ficam de fora.
- **`output_version`** entra na chave do cache. Outra leitura guardada com o
  mesmo nome precisa de outra versão.
- **`lookup`** recebe a `Page`. `Page.doc_id` e `Page.index` a identificam.
  Quando não há linhas, ele devolve `None`. Na cascata barata, como em
  `cheap=[stored, "ppocr"]`, o leitor seguinte lê a página. Como leitor caro,
  a página fica com a leitura barata.

!!! warning "A falta de linhas também vai para o cache"
    Com `cache=`, a página sem linhas guardadas fica no cache como uma leitura
    vazia. Quando as linhas dela forem guardadas depois, mude a
    `output_version`, ou elas não aparecem.

A página pode chegar ao leitor caro num recorte, com `reread="region"`, ou
girada, quando a leitura barata a leu de lado. O `StoredRead` leva as linhas a
esse recorte e a esse giro, e `process()` as devolve à página. O resultado tem
as mesmas caixas e o mesmo `Chunk.turn` da leitura direta.

## Uma leitura feita fora do docaudit

Uma leitura antiga, no formato de um fornecedor, vira linhas no código de quem
a tem. `lookup` recebe a página e monta as linhas com `Chunk.make`:

```python
from docaudit.types import BBox, Chunk


def lookup(page):
    old = old_reading(page.index)  # o formato que o fornecedor gravou
    if old is None:
        return None
    return [
        Chunk.make(
            page,
            BBox.from_pixels(*line.box, width_px=old.width, height_px=old.height),
            "leitor-antigo",
            line.text,
            confidence=line.confidence,
        )
        for line in old.lines
    ]


stored = StoredRead("leitor-antigo", "1", lookup)
```

A caixa vai normalizada, no sistema da imagem da página em pé. Se o
fornecedor diz o giro de cada linha, ele vai em `turn=`.
