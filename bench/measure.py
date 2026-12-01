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

O que decide uma mudança são os contadores: a tarja, a folha e as entidades de
cada página, e quantas vezes a camada foi lida e a página renderizada. O
relógio fica na saída, mas varia com a carga da máquina.

A saída traz o nome de cada arquivo medido. Ela é de quem mediu e não entra
no repositório.
"""

from __future__ import annotations

import argparse
import json
import resource
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import docaudit
from docaudit import pdf as _pdf

__all__ = ["measure", "measure_document"]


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


def measure_document(path: Path, options: dict[str, Any]) -> dict[str, Any]:
    """O que `process(path, **options)` produziu, página a página, e o que gastou."""
    started = time.perf_counter()
    with _Calls("drawn_lines_of") as layer, _Calls("pixels_of") as renders:
        result = docaudit.process(path, **options)
    seconds = time.perf_counter() - started

    decisions = {d.page: d for d in result.decisions}
    sources: dict[int, set[str]] = {}
    lines: Counter[int] = Counter()
    for chunk in result.chunks:
        sources.setdefault(chunk.page, set()).add(chunk.source)
        lines[chunk.page] += 1
    entities: dict[int, Counter[str]] = {}
    for entity in result.entities:
        entities.setdefault(entity.page, Counter())[f"{entity.kind}:{entity.state.value}"] += 1

    pages: list[dict[str, Any]] = []
    for page in result.pages:
        decision = decisions.get(page.index)
        pages.append(
            {
                "index": page.index,
                "substrate": page.substrate.value,
                "tier": None if decision is None else decision.tier.value,
                "seconds": {} if decision is None else dict(decision.seconds),
                "sources": sorted(sources.get(page.index, ())),
                "lines": lines[page.index],
                "stamp": _stamp(page),
                "folha": _folha(page),
                "gazette": _gazette(page),
                "entities": dict(sorted(entities.get(page.index, Counter()).items())),
                "layer_reads": layer.by_page[page.index],
                "renders": renders.by_page[page.index],
            }
        )
    return {"pages": pages, "spent": result.spent.model_dump(), "seconds": round(seconds, 3)}


def _described(value: Any) -> Any:
    """Uma opção como ela vai para o JSON: a instância de leitor ou de política pelo `name` dela."""
    if isinstance(value, (list, tuple)):
        return [_described(item) for item in value]
    return getattr(value, "name", value)


def _peak_rss_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # O macOS conta em bytes; o Linux, em kilobytes.
    return round(peak / (1024 * 1024 if sys.platform == "darwin" else 1024), 1)


def measure(paths: dict[str, Path], options: dict[str, Any]) -> dict[str, Any]:
    """A medida de cada PDF de `paths`, pelo nome dele, com a versão do pacote e as opções usadas.

    O arquivo que `process()` recusa como documento fica na saída com o erro, e a
    medida segue. Uma opção recusada vale para todos e interrompe a medida.
    """
    documents: list[dict[str, Any]] = []
    for name, path in paths.items():
        try:
            measured = measure_document(path, options)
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
    for key in ("strong", "confirm", "dpi"):
        value = getattr(args, key)
        if value is not None:
            options[key] = value
    if args.reread is not None:
        options["reread"] = args.reread
    if args.workers != 1:
        options["workers"] = args.workers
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
    return parser


def main(argv: list[str] | None = None) -> int:
    """Mede os PDFs pedidos e grava o JSON."""
    args = _parser().parse_args(argv)
    paths = _pdfs(args.sources)
    if not paths:
        print("nenhum PDF encontrado", file=sys.stderr)
        return 2
    measured = measure(paths, _options(args))
    args.output.write_text(json.dumps(measured, indent=1, ensure_ascii=False) + "\n")
    pages = sum(len(d["pages"]) for d in measured["documents"])
    print(f"{len(paths)} documento(s), {pages} página(s): {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
