# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Mostra, num comando, a leitura, a verificação, o veredito, o inventário, o custo e a soberania.

O documento padrão é fictício: cinco páginas só de imagem, desenhadas em
memória, uma por desfecho. Com `--stored`, as leituras também são fictícias. Os
erros delas são simulados, e a saída é a mesma em toda máquina. Sem a opção, o
PP-OCR lê e o Tesseract relê.

```bash
uv run just demo --stored
uv run just demo
uv run just demo documento.pdf
```

A saída é um exemplo, e não uma medida. Os valores saem mascarados: de um CPF
ou CNPJ ficam à vista os dois dígitos verificadores, que mostram em que duas
leituras diferem. `--show-values` mostra os valores inteiros, menos no
inventário. Páginas seguidas de mesmo desfecho, sem valor que falhou nem aviso de
linhas não lidas, saem numa linha só. O comando não grava o resultado em disco.
Com leitores reais, o Tesseract escreve a imagem da página num arquivo temporário
e o apaga, e o PP-OCR guarda os pesos que baixa na primeira leitura.
"""

from __future__ import annotations

import argparse
import io
import platform
import re
import sys
from collections.abc import Callable, Iterable, Sequence
from datetime import date
from enum import StrEnum
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from docaudit import BBox, Chunk, DocumentError, EntityState, Tier, process
from docaudit.backends.stored import StoredRead
from docaudit.policies import DEFAULT_ENTITIES, FailsCheck

if TYPE_CHECKING:
    from docaudit import Entity, Page, Reader, Result

__all__ = ["CASES", "Outcome", "build_document", "main", "outcome", "read_live", "read_stored"]


class Case(NamedTuple):
    """Uma página do documento fictício: o CPF impresso e o que cada leitor guardado leu."""

    printed: str
    first: str
    second: str | None


CASES = (
    Case("529.982.247-25", "529.982.247-25", None),
    Case("529.982.247-25", "529.982.247-26", "529.982.247-25"),
    Case("111.444.777-30", "111.444.777-30", "111.444.777-30"),
    Case("529.982.247-25", "529.982.247-26", "529.982.247-75"),
    Case("529.982.247-25", "529.982", None),
)
"""`second` é None na página que não é relida."""


class Outcome(StrEnum):
    """O que se conclui de uma página, com o nome que vai à saída."""

    CONFIRMED = "confirmado"
    CORRECTED = "erro da leitura, corrigido"
    PRINTED = "erro do documento"
    UNDECIDED = "sem veredito"
    NO_ALERT = "sem alerta"


_MEANING = {
    Outcome.CONFIRMED: "o valor lido confere",
    Outcome.CORRECTED: "a outra leitura trouxe, no mesmo lugar, um valor que confere",
    Outcome.PRINTED: "o valor que não confere é tomado como impresso assim",
    Outcome.UNDECIDED: "nada resolveu a dúvida: a página pede um leitor caro ou uma pessoa",
    Outcome.NO_ALERT: "nenhum valor falhou, e isso não quer dizer que a leitura está certa",
}

_WIDTH, _HEIGHT, _DPI = 1240, 1754, 150
_LEFT, _RIGHT, _LINE_HEIGHT = 0.12, 0.88, 0.03
_TOPS = (0.10, 0.16, 0.24)


def _lines(index: int, value: str) -> tuple[str, ...]:
    """As linhas de uma página fictícia, uma por posição de `_TOPS`.

    O texto não leva acento: a fonte padrão do Pillow não tem essas letras.
    """
    return ("DOCUMENTO INVENTADO", f"Caso {index + 1} de {len(CASES)}", f"CPF: {value}")


def build_document() -> bytes:
    """O PDF fictício, só de imagem, com uma página por caso de `CASES`."""
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.load_default(size=36)
    pages: list[Image.Image] = []
    for index, case in enumerate(CASES):
        page = Image.new("L", (_WIDTH, _HEIGHT), 255)
        draw = ImageDraw.Draw(page)
        for top, text in zip(_TOPS, _lines(index, case.printed), strict=True):
            draw.text((_LEFT * _WIDTH, top * _HEIGHT), text, fill=0, font=font)
        pages.append(page)
    out = io.BytesIO()
    pages[0].save(out, format="PDF", save_all=True, append_images=pages[1:], resolution=_DPI)
    return out.getvalue()


def _stored_reader(name: str, values: Sequence[str | None]) -> StoredRead:
    """Um leitor que serve, em cada página, as linhas dela com o valor de `values`."""

    def lookup(page: Page) -> list[Chunk] | None:
        value = values[page.index]
        if value is None:
            return None
        return [
            Chunk.make(page, BBox(x0=_LEFT, y0=top, x1=_RIGHT, y1=top + _LINE_HEIGHT), name, text)
            for top, text in zip(_TOPS, _lines(page.index, value), strict=True)
        ]

    return StoredRead(name, "1", lookup)


def read_stored(document: bytes) -> tuple[Result, list[Reader]]:
    """Lê o documento de `build_document` com as leituras de `CASES`; devolve também os leitores."""
    first = _stored_reader("leitor-a", [case.first for case in CASES])
    second = _stored_reader("leitor-b", [case.second for case in CASES])
    result = process(document, policy="evidence", cheap=[first], confirm=second, spans=True)
    return result, [first, second]


def read_live(document: Path | bytes) -> tuple[Result, list[Reader]]:
    """Lê com a camada de texto e o PP-OCR, e relê com o Tesseract; devolve também os leitores."""
    from docaudit.backends.ppocr import PPOCR
    from docaudit.backends.tesseract import TesseractOCR
    from docaudit.backends.textlayer import TextLayerReader

    cheap: list[Reader] = [TextLayerReader(), PPOCR(engine="onnxruntime")]
    second = TesseractOCR()
    # Perguntar a versão acusa o binário que falta antes da leitura barata do documento inteiro.
    _ = second.output_version
    result = process(document, policy="evidence", cheap=cheap, confirm=second, spans=True)
    return result, [*cheap, second]


def _disagreeing(result: Result) -> set[int]:
    """As páginas em que outro leitor leu outro valor no lugar de um que não falha."""
    return {o.reading.page for o in result.others if o.check is not None}


def outcome(result: Result, page: int) -> Outcome:
    """O desfecho da página de índice `page`, pelos campos do resultado.

    Uma página com vários valores leva o desfecho que mais pede atenção: sem
    veredito, depois erro do documento, depois corrigido.
    """
    entities = [e for e in result.entities if e.page == page]
    failed = [e for e in entities if e.state is EntityState.FAILED]
    decision = next(d for d in result.decisions if d.page == page)
    # A página encaminhada sem valor que falha, como a de leitura vazia, também fica sem veredito.
    if decision.tier is Tier.STRONG or decision.incomplete or any(not e.printed for e in failed):
        return Outcome.UNDECIDED
    if page in _disagreeing(result):
        return Outcome.UNDECIDED
    if failed:
        return Outcome.PRINTED
    # Sem sinal, a linha trocada não é correção: a camada de texto também entra no lugar de pixels.
    if decision.signals and any(o.replaced and o.reading.page == page for o in result.others):
        return Outcome.CORRECTED
    if any(e.state is EntityState.CONFIRMED for e in entities):
        return Outcome.CONFIRMED
    return Outcome.NO_ALERT


def _unread(result: Result) -> dict[int, int]:
    """Quantas linhas ficaram sem leitura, nas páginas que `Result.review` marca por isso.

    O desfecho sai dos valores e não diz isto: a página de valor resolvido pode
    ter quase todo o resto sem leitura.
    """
    review = result.review()
    return {
        p.index: len(p.unread_lines)
        for p in result.pages
        if "unread_lines" in review.get(p.index, ())
    }


def _shown(kind: str, value: str, show_values: bool) -> str:
    """O valor como vai à saída: inteiro só a pedido; de CPF e CNPJ, os dígitos verificadores."""
    if show_values:
        return value
    if kind not in ("CPF", "CNPJ"):
        return re.sub(r"\d", "*", value)
    whole = sum(c.isalnum() for c in value) >= 11
    hidden, kept = (value[:-2], value[-2:]) if whole else (value, "")
    return re.sub(r"[^\W_]", "*", hidden) + kept


def _pages(indices: Iterable[int]) -> str:
    """Os números das páginas, a partir de 1, em ordem; as seguidas viram um intervalo."""
    out: list[str] = []
    # Entre páginas seguidas, o índice e a posição crescem juntos, e a diferença não muda.
    for _, group in groupby(enumerate(sorted(set(indices))), lambda item: item[1] - item[0]):
        run = [index + 1 for _, index in group]
        out.append(str(run[0]) if len(run) == 1 else f"{run[0]} a {run[-1]}")
    return ", ".join(out)


def _named(run: Sequence[int]) -> str:
    """O nome de um grupo de páginas, como vai ao começo da linha."""
    return f"{'página' if len(run) == 1 else 'páginas'} {_pages(run)}"


def _runs(
    result: Result, stored: bool, key: Callable[[int], object]
) -> list[tuple[str, list[int]]]:
    """As páginas seguidas de mesmo desfecho e mesma `key`, com o nome que vai à saída.

    Fica sozinha a página em que um valor falhou, mesmo que a releitura o tenha
    corrigido, a que tem aviso de linhas não lidas, que traz a contagem dela, e a
    do documento fictício, que traz o valor impresso. A página sem leitura nem
    aviso não tem detalhe a mostrar e se agrupa como as outras.
    """
    detailed = {e.page for e in result.entities if e.state is EntityState.FAILED}
    detailed.update(_unread(result))

    def same(page: int) -> object:
        concluded = outcome(result, page)
        alone = stored or page in detailed or concluded is Outcome.CORRECTED
        return page if alone else (concluded, key(page))

    runs = [list(group) for _, group in groupby((p.index for p in result.pages), same)]
    return [(_named(run), run) for run in runs]


def _decimal(value: float, places: int) -> str:
    return f"{value:.{places}f}".replace(".", ",")


def _reading(result: Result, stored: bool, show_values: bool) -> list[str]:
    lines = result.by_page()
    out: list[str] = []

    def readers(page: int) -> frozenset[str]:
        return frozenset(c.source for c in lines.get(page, []))

    for name, run in _runs(result, stored, readers):
        read = [c for page in run for c in lines.get(page, [])]
        sources = " e ".join(dict.fromkeys(c.source for c in read)) or "nenhum leitor"
        text = f"{name}: {len(read)} linha(s) de {sources}"
        if stored:
            case = CASES[run[0]]
            printed, first = (_shown("CPF", v, show_values) for v in (case.printed, case.first))
            text += f"; impresso {printed}, leitor-a leu {first}"
        out.append(text)
    return out


def _check_of(entity: Entity) -> FailsCheck:
    """A verificação do campo de um valor."""
    return FailsCheck(next(c for c in DEFAULT_ENTITIES if c.name == entity.kind))


def _corrected(result: Result, entity: Entity) -> bool:
    """Se a linha do valor entrou no lugar de outra em que um valor do mesmo campo falhava."""
    values = _check_of(entity).values
    return any(
        not valid
        for other in result.readings(entity)
        if other.replaced
        for _, valid in values(other.reading)
    )


def _checked(result: Result, entity: Entity, show_values: bool) -> list[str]:
    """As leituras de um valor, na ordem em que foram feitas, e se cada uma confere."""
    check = _check_of(entity)
    line = next(c for c in result.chunks if c.id == entity.chunk_ids[0])
    own = [(entity.value, entity.state is not EntityState.FAILED)]

    def values(chunks: Iterable[Chunk]) -> list[tuple[str, bool]]:
        # Um valor pode quebrar entre linhas: as de um leitor são vistas juntas, uma vez cada.
        lines = list({c.id: c for c in chunks}.values())
        whole = lines[0].model_copy(update={"text": "\n".join(c.text for c in lines)})
        # `FailsCheck.values` não vê o valor que só o rótulo distingue.
        return check.values(whole) or (own if entity.is_in(whole.text) else [])

    def others(replaced: bool) -> list[tuple[str, list[tuple[str, bool]]]]:
        read: dict[str, list[Chunk]] = {}
        for other in result.readings(entity):
            if other.replaced is replaced:
                read.setdefault(other.reading.source, []).append(other.reading)
        return [(source, values(chunks)) for source, chunks in read.items()]

    def says(value: str, valid: bool) -> str:
        if not valid:
            return "não confere"
        return "confere" if check.check.proves(value) else "só a forma confere"

    readings = [
        *others(replaced=True),
        # O valor que veio de uma linha substituída não está na linha que entrou no lugar.
        (line.source, own if entity.from_replaced is None else values([line])),
        *others(replaced=False),
    ]
    out: list[str] = []
    for reader, read in readings:
        found = [
            f"{_shown(entity.kind, ' '.join(value.split()), show_values)} ({says(value, valid)})"
            for value, valid in read
        ]
        out.append(f"{reader} leu {', '.join(found) or 'outra coisa'}")
    return out


def _verification(result: Result, show_values: bool) -> list[str]:
    out = ["a regra do campo, como o dígito verificador do CPF, confere o valor lido"]
    checked = [
        e
        for e in result.entities
        if e.state is not EntityState.WELL_FORMED or _corrected(result, e)
    ]
    details: dict[int, list[str]] = {}
    for e in checked:
        detail = f"{e.kind}: {'; '.join(_checked(result, e, show_values))}"
        details.setdefault(e.page, []).append(detail)
    alone = {e.page for e in checked if e.state is EntityState.FAILED or _corrected(result, e)}

    def same(page: int) -> object:
        return page if page in alone else details.get(page)

    # As páginas seguidas em que a saída seria a mesma, sem valor que falhou, saem uma vez só.
    for _, group in groupby((p.index for p in result.pages), same):
        run = list(group)
        out += [f"{_named(run)}: {detail}" for detail in details.get(run[0], [])]
    without = {p.index for p in result.pages} - {e.page for e in checked}
    if without:
        out.append(f"sem valor que a regra confirme ou acuse: página(s) {_pages(without)}")
    if doubted := _disagreeing(result):
        out.append(f"outro leitor leu outro valor no mesmo lugar: página(s) {_pages(doubted)}")
    # A mensagem do leitor pode trazer texto da página: ela fica no aviso, e aqui vai só a página.
    broken = [d.page for d in result.decisions if d.failures]
    if broken:
        out.append(f"um leitor falhou, e o aviso diz qual: página(s) {_pages(broken)}")
    return out


def _verdict(result: Result, stored: bool, show_values: bool) -> list[str]:
    unread = _unread(result)
    out: list[str] = []
    for name, run in _runs(result, stored, lambda _page: None):
        concluded = outcome(result, run[0])
        text = f"{name}: {concluded.value} ({_MEANING[concluded]})"
        if run[0] in unread:
            text += f"; aviso: {unread[run[0]]} linha(s) não lida(s)"
        out.append(text)
        if stored and concluded is Outcome.NO_ALERT:
            printed = _shown("CPF", CASES[run[0]].printed, show_values)
            out.append(f"  perda sem aviso: o método não vê este caso; o impresso era {printed}")
    if not stored:
        out.append("o que se perde sem sinal não aparece aqui")
    return out


def _state(entity: Entity) -> str:
    if entity.state is EntityState.CONFIRMED:
        return "confere"
    if entity.state is EntityState.WELL_FORMED:
        return "só a forma confere"
    return f"não confere, {(Outcome.PRINTED if entity.printed else Outcome.UNDECIDED).value}"


def _inventory(result: Result) -> list[str]:
    """O tipo, o estado e a página de cada valor; nenhum dígito dele."""
    found: dict[tuple[str, str], list[int]] = {}
    for entity in result.entities:
        found.setdefault((entity.kind, _state(entity)), []).append(entity.page)
    return [
        f"{kind}: {state}: página(s) {_pages(pages)}" for (kind, state), pages in found.items()
    ] or ["nenhum valor com forma conhecida"]


def _cost(
    result: Result, readers: Sequence[Reader], stored: bool, price: tuple[float, date] | None
) -> list[str]:
    spent = result.spent
    strong = sum(d.tier is Tier.STRONG for d in result.decisions)
    undecided = sum(e.state is EntityState.FAILED and not e.printed for e in result.entities)
    out = [
        f"páginas lidas pelo leitor barato: {spent.pages_cheap}",
        f"releituras de página por outro leitor: {spent.pages_confirmed}",
        f"páginas que iriam ao leitor caro: {strong} de {spent.pages_total}"
        " (este comando não chama leitor caro)",
        f"valores sem veredito: {undecided}",
    ]
    if price is not None:
        per_thousand, day = price
        total = strong * per_thousand / 1000
        out.append(
            f"preço informado por quem rodou, de {day.isoformat()}: {_decimal(per_thousand, 2)}"
            f" por mil páginas; as que iriam ao leitor caro: {_decimal(total, 4)}"
        )
    if stored:
        out.append("tempo: não se aplica; as leituras são guardadas, e nenhum motor leu")
    else:
        out.append(
            f"tempo: {_decimal(spent.seconds_cheap, 1)} s na leitura barata,"
            f" {_decimal(spent.seconds_confirm, 1)} s na releitura,"
            f" {_decimal(spent.seconds, 1)} s no total, com a carga dos motores"
        )
        # O PP-OCR roda em mais de um motor, e o tempo muda com ele.
        engines = [f"{r.name} em {e}" for r in readers if (e := getattr(r, "engine", None))]
        out.append(f"motor: {', '.join(engines)}")
        versions = result.run.versions if result.run is not None else {}
        out += [f"versão de {name}: {version}" for name, version in versions.items()]
        out.append(f"máquina: {platform.system()} {platform.machine()}")
    out.append(f"versão do docaudit: {result.library_version}")
    return out


def _sovereignty(readers: Sequence[Reader]) -> list[str]:
    external = [r.name for r in readers if r.external]
    if external:
        return [f"leitores externos: {', '.join(external)}; a página que eles leem sai da máquina"]
    return [
        "0 páginas enviadas a leitor externo",
        f"nenhum dos {len(readers)} leitores configurados se declara externo; "
        "a rede não foi medida",
    ]


def report(
    result: Result,
    readers: Sequence[Reader],
    *,
    stored: bool,
    show_values: bool = False,
    price: tuple[float, date] | None = None,
) -> list[str]:
    """As linhas da saída: o modo e os seis blocos.

    `stored` diz que o resultado é o de `read_stored`: só ali o valor impresso
    é conhecido. `price` é o preço de mil páginas no leitor caro e a data dele.
    """
    mode = "leituras guardadas, com erros simulados" if stored else "leitores reais"
    blocks = {
        "1. Leitura": _reading(result, stored, show_values),
        "2. Verificação": _verification(result, show_values),
        "3. Veredito": _verdict(result, stored, show_values),
        "4. Inventário": _inventory(result),
        "5. Custo": _cost(result, readers, stored, price),
        "6. Soberania": _sovereignty(readers),
    }
    out = [f"Modo: {mode}. Isto é um exemplo, não é medida."]
    for title, lines in blocks.items():
        out += ["", title, *(f"  {line}" for line in lines)]
    return out


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("document", nargs="?", type=Path, help="um PDF; sem ele, o fictício")
    parser.add_argument("--stored", action="store_true", help="usa as leituras guardadas")
    parser.add_argument("--show-values", action="store_true", help="mostra os valores inteiros")
    parser.add_argument("--price-per-thousand", type=float, help="preço de mil páginas")
    parser.add_argument("--price-date", type=date.fromisoformat, help="data do preço, AAAA-MM-DD")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Lê o documento pedido e imprime o relatório."""
    parser = _parser()
    args = parser.parse_args(argv)
    if args.stored and args.document is not None:
        parser.error("--stored só vale para o documento fictício")
    if (args.price_per_thousand is None) != (args.price_date is None):
        parser.error("--price-per-thousand e --price-date vêm juntos")
    price = None if args.price_date is None else (args.price_per_thousand, args.price_date)
    try:
        if args.stored:
            result, readers = read_stored(build_document())
        else:
            result, readers = read_live(args.document or build_document())
    except Exception as exc:
        # O RapidOCR dá tipo próprio ao erro de download dos pesos, e a causa dele é o erro de rede.
        known = isinstance(exc, DocumentError | ImportError | OSError)
        if not known and not isinstance(exc.__cause__, OSError):
            raise
        print(exc, file=sys.stderr)
        return 2
    lines = report(result, readers, stored=args.stored, show_values=args.show_values, price=price)
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
