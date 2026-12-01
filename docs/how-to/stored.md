# Reler uma leitura guardada

Uma leitura paga, de qualquer leitor, pode servir de novo sem chamar o leitor.
O [cache](../glossary.md#cache) já faz isso na máquina que leu. Para levar a
leitura a outra máquina, a outro processo ou a outro sistema, guarde as linhas
e sirva-as com `StoredRead`.

O formato guardado é o do docaudit: a lista de `Chunk` da página. Não depende
do fornecedor que leu.

## Guardar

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
cascata recusou não volta.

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
  Quando não há linhas, ele devolve `None`, e a cascata segue para o leitor
  seguinte.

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
