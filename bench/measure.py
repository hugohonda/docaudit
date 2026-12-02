# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Mede uma execução de `process()` sobre uma pasta de PDFs e grava o que ela produziu.

Mede o pacote do interpretador que o chama. Para comparar duas versões, rode
o mesmo arquivo com o interpretador de cada uma e passe as duas saídas a
`bench/compare.py`:

```bash
/caminho/da/main/.venv/bin/python bench/measure.py pdfs/ -o antes.json
.venv/bin/python bench/measure.py pdfs/ -o depois.json
python bench/compare.py antes.json depois.json
```

O que decide uma mudança são os contadores: a tarja, a folha, as entidades e as
linhas de cada página, e quantas vezes a camada foi lida e a página
renderizada. O relógio fica na saída, mas varia com a carga da máquina.

Uma amostra ao acaso de documentos sai quase toda nato-digital. `--per-substrate N`
sorteia até N páginas de cada substrato, com `--seed`, para a digitalização
entrar na medida. `--options arquivo.py` lê as opções de `process()` do
dicionário `OPTIONS` desse arquivo, quando elas pedem uma instância: um leitor
com pesos próprios, uma política com outros sinais.

A saída traz o nome de cada arquivo medido. Ela é de quem mediu e não entra
no repositório.
"""

from __future__ import annotations

import argparse
import json
import random
import resource
import runpy
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import docaudit
from docaudit import pdf as _pdf

__all__ = ["measure", "measure_document", "sample"]


class _Calls:
    """Conta, por página, as chamadas a uma função de `docaudit.pdf` que recebe o índice dela."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.original = getattr(_pdf, name)
        self.by_page: Counter[int] = Counter()

    def __enter__(self) -> _Calls:
        def counted(document: Any, index: int, *args: Any, **kwargs: Any) -> Any:
            self.by_page[index] += 1
            return self.original(document, index, *args, **kwargs)

        setattr(_pdf, self.name, counted)
        return self

    def __exit__(self, *exc: object) -> None:
        setattr(_pdf, self.name, self.original)


def _stamp(page: Any) -> dict[str, Any] | None:
    stamp = page.stamp
    if stamp is None:
        return None
    return {"format": stamp.format, "code": stamp.code, "process": stamp.process}


def _folha(page: Any) -> dict[str, Any] | None:
    folha = page.folha
    if folha is None:
        return None
    return {"value": folha.value, "in_sequence": folha.in_sequence}


def _gazette(page: Any) -> str | None:
    # O campo não existe em toda versão medida.
    gazette = getattr(page, "gazette", None)
    return None if gazette is None else gazette.edition


def measure_document(
    path: Path, options: dict[str, Any], pages: list[int] | None = None
) -> dict[str, Any]:
    """O que `process(path, **options)` produziu, página a página, e o que gastou.

    `pages` restringe a medida a esses índices do documento.
    """
    started = time.perf_counter()
    with _Calls("drawn_lines_of") as layer, _Calls("pixels_of") as renders:
        if pages is None:
            result = docaudit.process(path, **options)
        else:
            result = docaudit.process(path, **options, pages=pages)
    seconds = time.perf_counter() - started

    decisions = {d.page: d for d in result.decisions}
    sources: dict[int, Counter[str]] = {}
    for chunk in result.chunks:
        sources.setdefault(chunk.page, Counter())[chunk.source] += 1
    entities: dict[int, Counter[str]] = {}
    for entity in result.entities:
        entities.setdefault(entity.page, Counter())[f"{entity.kind}:{entity.state.value}"] += 1

    measured: list[dict[str, Any]] = []
    for page in result.pages:
        decision = decisions.get(page.index)
        by_source = sources.get(page.index, Counter())
        measured.append(
            {
                "index": page.index,
                "substrate": page.substrate.value,
                "tier": None if decision is None else decision.tier.value,
                "seconds": {} if decision is None else dict(decision.seconds),
                "sources": sorted(by_source),
                "lines": sum(by_source.values()),
                "lines_by_source": dict(sorted(by_source.items())),
                "stamp": _stamp(page),
                "folha": _folha(page),
                "gazette": _gazette(page),
                "entities": dict(sorted(entities.get(page.index, Counter()).items())),
                "layer_reads": layer.by_page[page.index],
                "renders": renders.by_page[page.index],
            }
        )
    return {"pages": measured, "spent": result.spent.model_dump(), "seconds": round(seconds, 3)}


def _described(value: Any) -> Any:
    """Uma opção como ela vai para o JSON: a instância de leitor ou de política pelo `name` dela."""
    if isinstance(value, (list, tuple)):
        return [_described(item) for item in value]
    return getattr(value, "name", value)


def _peak_rss_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # O macOS conta em bytes; o Linux, em kilobytes.
    return round(peak / (1024 * 1024 if sys.platform == "darwin" else 1024), 1)


def sample(paths: dict[str, Path], per_substrate: int, seed: int) -> dict[str, list[int]]:
    """Até `per_substrate` páginas de cada substrato, sorteadas entre as de `paths`.

    O substrato vem de `pages_of`, que não renderiza nem lê a página. O
    sorteio depende só de `seed` e dos nomes: duas versões do pacote que
    classificam igual medem as mesmas páginas. Devolve, por documento, os
    índices sorteados; o documento sem página sorteada fica de fora.
    """
    by_substrate: dict[str, list[tuple[str, int]]] = {}
    for name, path in sorted(paths.items()):
        try:
            # Só o substrato: `load_pages` leria o arquivo inteiro para o id do documento.
            with _pdf.opened(path) as handle:
                classified = _pdf.pages_of(handle, "")
        except docaudit.DocumentError:
            continue
        for page in classified:
            by_substrate.setdefault(page.substrate.value, []).append((name, page.index))
    chosen: dict[str, list[int]] = {}
    for substrate, units in by_substrate.items():
        picked = random.Random(f"{seed}:{substrate}").sample(units, min(per_substrate, len(units)))
        for name, index in picked:
            chosen.setdefault(name, []).append(index)
    return {name: sorted(indices) for name, indices in chosen.items()}


def measure(
    paths: dict[str, Path],
    options: dict[str, Any],
    pages: dict[str, list[int]] | None = None,
) -> dict[str, Any]:
    """A medida de cada PDF de `paths`, pelo nome dele, com a versão do pacote e as opções usadas.

    O arquivo que `process()` recusa como documento fica na saída com o erro, e a
    medida segue. Uma opção recusada vale para todos e interrompe a medida.
    Com `pages`, mede só os documentos e os índices dele, como `sample` os devolve.
    """
    documents: list[dict[str, Any]] = []
    for name, path in paths.items():
        if pages is not None and name not in pages:
            continue
        try:
            measured = measure_document(path, options, None if pages is None else pages[name])
        except docaudit.DocumentError as exc:
            measured = {"pages": [], "error": f"{type(exc).__name__}: {exc}"}
        documents.append({"name": name, **measured})
    return {
        "docaudit": docaudit.__version__,
        "options": {key: _described(value) for key, value in options.items()},
        "documents": documents,
        "peak_rss_mb": _peak_rss_mb(),
    }


def _pdfs(sources: list[Path]) -> dict[str, Path]:
    """Os PDFs pedidos, cada um pelo caminho dentro da pasta dada, que casa as duas medidas."""
    found: dict[str, Path] = {}
    for source in sources:
        if source.is_dir():
            found.update({str(p.relative_to(source)): p for p in sorted(source.rglob("*.pdf"))})
        else:
            found[source.name] = source
    return found


def _names(value: str) -> list[str]:
    return [name for name in value.split(",") if name]


def _options(args: argparse.Namespace) -> dict[str, Any]:
    """As opções de `process()` pedidas na linha de comando; o que não foi pedido fica no padrão."""
    options: dict[str, Any] = {"policy": args.policy, "trust_layer": args.trust_layer}
    for key in ("cheap", "stamps", "gazettes", "folhas"):
        value = getattr(args, key)
        if value is not None:
            options[key] = _names(value)
    for key in ("strong", "confirm", "dpi", "reread"):
        value = getattr(args, key)
        if value is not None:
            options[key] = value
    if args.workers != 1:
        options["workers"] = args.workers
    if args.options is not None:
        options.update(runpy.run_path(str(args.options))["OPTIONS"])
    return options


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("sources", nargs="+", type=Path, help="PDFs ou pastas com PDFs")
    parser.add_argument("-o", "--output", type=Path, required=True, help="o JSON da medida")
    parser.add_argument("--policy", default="evidence")
    parser.add_argument("--cheap", help="leitores da cascata, por nome, separados por vírgula")
    parser.add_argument("--strong", help="o leitor caro, por nome registrado")
    parser.add_argument("--confirm", help="o leitor da releitura, por nome registrado")
    parser.add_argument("--stamps", help="formatos de tarja, por nome, separados por vírgula")
    parser.add_argument("--gazettes", help="formatos de diário, por nome, separados por vírgula")
    parser.add_argument("--folhas", help="formas de folha, por nome, separadas por vírgula")
    parser.add_argument("--trust-layer", default="visible", choices=["visible", "always"])
    parser.add_argument("--reread", choices=["page", "region"])
    parser.add_argument("--dpi", type=int)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument(
        "--options", type=Path, help="arquivo Python com o dicionário OPTIONS de process()"
    )
    parser.add_argument("--per-substrate", type=int, help="páginas sorteadas de cada substrato")
    parser.add_argument("--seed", type=int, default=0, help="a semente do sorteio")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Mede os PDFs pedidos e grava o JSON."""
    args = _parser().parse_args(argv)
    paths = _pdfs(args.sources)
    if not paths:
        print("nenhum PDF encontrado", file=sys.stderr)
        return 2
    pages = None
    if args.per_substrate is not None:
        pages = sample(paths, args.per_substrate, args.seed)
    measured = measure(paths, _options(args), pages)
    args.output.write_text(json.dumps(measured, indent=1, ensure_ascii=False) + "\n")
    count = sum(len(d["pages"]) for d in measured["documents"])
    print(f"{len(measured['documents'])} documento(s), {count} página(s): {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
