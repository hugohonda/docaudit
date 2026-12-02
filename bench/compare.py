# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Compara duas medidas de `bench/measure.py` das mesmas páginas: a de antes e a de depois.

Para a tarja, a folha e o diário, conta por substrato as páginas em que o
valor ficou igual, apareceu, sumiu ou trocou. Conta também as páginas que
perderam linhas e as que perderam um valor conferido pelo dígito. Soma as
entidades por campo e estado, as leituras da camada, as renderizações e os
segundos por etapa.

A perda de linhas só é julgada na página que ficou na mesma etapa, barata ou
cara: a página que passou a escalar, ou deixou de escalar, é lida por outro
leitor, e sai contada à parte.

Com `--strict`, sai com 1 quando alguma página perdeu ou trocou a tarja, a
folha ou o diário, perdeu linhas ou perdeu um valor conferido, quando uma
página medida antes falta depois, ou quando um documento falhou numa das
medidas. Uma perda de linhas esperada, como a cópia da tarja que sai para a
linha da camada, aparece na lista e pede leitura de quem mede.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

__all__ = ["compare", "passes", "render"]

_FIELDS = ("stamp", "folha", "gazette")
_OUTCOMES = ("igual", "ganhou", "perdeu", "trocou")
_LINE_OUTCOMES = ("igual", "mais linhas", "menos linhas", "mudou de etapa")

type _Pages = dict[tuple[str, int], dict[str, Any]]


def _pages(measured: dict[str, Any]) -> _Pages:
    return {
        (document["name"], page["index"]): page
        for document in measured["documents"]
        for page in document["pages"]
    }


def _value(field: str, page: dict[str, Any]) -> Any:
    """O que identifica o valor do campo: o código e o processo da tarja, o número da folha."""
    found = page.get(field)
    if found is None:
        return None
    if field == "stamp":
        return f"{found['code']} ({found['process']})"
    if field == "folha":
        return found["value"]
    return found


def _outcome(before: Any, after: Any) -> str | None:
    if before is None and after is None:
        return None
    if before == after:
        return "igual"
    if before is None:
        return "ganhou"
    return "perdeu" if after is None else "trocou"


def _line_outcome(old: dict[str, Any], new: dict[str, Any]) -> str:
    """O que houve com as linhas da página; a que mudou de etapa foi lida por outro leitor."""
    if old["tier"] != new["tier"]:
        return "mudou de etapa"
    delta = new["lines"] - old["lines"]
    return "igual" if delta == 0 else "mais linhas" if delta > 0 else "menos linhas"


def _by_source(page: dict[str, Any]) -> str:
    """As linhas da página por leitor, como texto; a medida antiga só traz o total."""
    by_source = page.get("lines_by_source")
    if by_source is None:
        return str(page["lines"])
    return ", ".join(f"{source} {count}" for source, count in sorted(by_source.items()))


def _lost(old: dict[str, Any], new: dict[str, Any]) -> list[tuple[str, Any, Any]]:
    """O que a página perdeu além da tarja, da folha e do diário: linhas e valores conferidos."""
    lost: list[tuple[str, Any, Any]] = []
    if _line_outcome(old, new) == "menos linhas":
        lost.append(("lines", _by_source(old), _by_source(new)))
    lost.extend(
        (key, count, new["entities"].get(key, 0))
        for key, count in sorted(old["entities"].items())
        if key.endswith(":confirmed") and new["entities"].get(key, 0) < count
    )
    return lost


def _totals(pages: _Pages, keys: set[tuple[str, int]]) -> dict[str, Any]:
    entities: Counter[str] = Counter()
    seconds: Counter[str] = Counter()
    layer = [pages[k]["layer_reads"] for k in keys]
    renders = [pages[k]["renders"] for k in keys]
    for key in keys:
        entities.update(pages[key]["entities"])
        seconds.update(pages[key]["seconds"])
    return {
        "entities": dict(sorted(entities.items())),
        "seconds": {k: round(v, 2) for k, v in sorted(seconds.items())},
        "layer_reads": {"total": sum(layer), "max": max(layer, default=0)},
        "renders": {"total": sum(renders), "max": max(renders, default=0)},
    }


def compare(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """As diferenças entre duas medidas, nas páginas que as duas têm."""
    old, new = _pages(before), _pages(after)
    both = set(old) & set(new)
    fields: dict[str, dict[str, Counter[str]]] = {f: {} for f in _FIELDS}
    changed: list[dict[str, Any]] = []
    lines: dict[str, Counter[str]] = {}
    for key in sorted(both):
        substrate = new[key]["substrate"]
        lines.setdefault(substrate, Counter())[_line_outcome(old[key], new[key])] += 1
        found = [(field, "perdeu", was, now) for field, was, now in _lost(old[key], new[key])]
        for field in _FIELDS:
            was, now = _value(field, old[key]), _value(field, new[key])
            outcome = _outcome(was, now)
            if outcome is None:
                continue
            fields[field].setdefault(substrate, Counter())[outcome] += 1
            if outcome != "igual":
                found.append((field, outcome, was, now))
        changed.extend(
            {
                "document": key[0],
                "page": key[1],
                "substrate": substrate,
                "field": field,
                "outcome": outcome,
                "before": was,
                "after": now,
            }
            for field, outcome, was, now in found
        )
    return {
        "versions": {"before": before["docaudit"], "after": after["docaudit"]},
        "failed": {
            "before": [d["name"] for d in before["documents"] if "error" in d],
            "after": [d["name"] for d in after["documents"] if "error" in d],
        },
        "pages": {
            "both": len(both),
            "only_before": len(set(old) - both),
            "only_after": len(set(new) - both),
        },
        "fields": {
            field: {substrate: dict(counts) for substrate, counts in sorted(by.items())}
            for field, by in fields.items()
        },
        "lines": {substrate: dict(counts) for substrate, counts in sorted(lines.items())},
        "changed": changed,
        "before": {**_totals(old, both), "peak_rss_mb": before.get("peak_rss_mb")},
        "after": {**_totals(new, both), "peak_rss_mb": after.get("peak_rss_mb")},
    }


def passes(report: dict[str, Any]) -> bool:
    """Se nada sumiu nem trocou, nenhuma página de antes falta e nenhum documento falhou.

    Conta como perda a tarja, a folha e o diário, as linhas da página que
    ficou na mesma etapa e o valor conferido pelo dígito.
    """
    lost = [c for c in report["changed"] if c["outcome"] != "ganhou"]
    failed = report["failed"]["before"] or report["failed"]["after"]
    return not lost and not failed and report["pages"]["only_before"] == 0


def _pair(title: str, before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    rows = [f"\n{title:<50}{'antes':>12}{'depois':>12}"]
    for key in sorted(set(before) | set(after)):
        was, now = before.get(key, 0), after.get(key, 0)
        mark = "" if was == now else "  *"
        rows.append(f"  {key:<48}{was:>12}{now:>12}{mark}")
    return rows


def render(report: dict[str, Any], limit: int = 40) -> str:
    """O relatório de `compare` como texto, com até `limit` páginas que mudaram."""
    versions, pages = report["versions"], report["pages"]
    out = [
        f"antes: {versions['before']}   depois: {versions['after']}",
        f"páginas nas duas: {pages['both']}   só antes: {pages['only_before']}"
        f"   só depois: {pages['only_after']}",
    ]
    for side, names in report["failed"].items():
        if names:
            out.append(f"documentos que falharam ({side}): {len(names)}")
    for field, by_substrate in report["fields"].items():
        out.append(f"\n{field:<34}" + "".join(f"{o:>9}" for o in _OUTCOMES))
        for substrate, counts in by_substrate.items():
            out.append(f"  {substrate:<32}" + "".join(f"{counts.get(o, 0):>9}" for o in _OUTCOMES))
    out.append(f"\n{'linhas':<34}" + "".join(f"{k:>16}" for k in _LINE_OUTCOMES))
    for substrate, counts in report["lines"].items():
        out.append(
            f"  {substrate:<32}" + "".join(f"{counts.get(k, 0):>16}" for k in _LINE_OUTCOMES)
        )
    before, after = report["before"], report["after"]
    out += _pair("entidades", before["entities"], after["entities"])
    out += _pair("segundos por etapa", before["seconds"], after["seconds"])
    out += _pair("leituras da camada", before["layer_reads"], after["layer_reads"])
    out += _pair("renderizações", before["renders"], after["renders"])
    out.append(f"\npico de memória (MB): {before['peak_rss_mb']} -> {after['peak_rss_mb']}")
    changed = report["changed"]
    if changed:
        out.append(f"\npáginas que mudaram ({len(changed)}):")
        out += [
            f"  {c['document']} p{c['page']} [{c['substrate']}] {c['field']} {c['outcome']}: "
            f"{c['before']} -> {c['after']}"
            for c in changed[:limit]
        ]
        if len(changed) > limit:
            out.append(f"  ... e mais {len(changed) - limit}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    """Lê as duas medidas e imprime a comparação."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--json", action="store_true", help="imprime o relatório em JSON")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="sai com 1 se uma página perdeu tarja, folha, diário, linha ou valor conferido",
    )
    args = parser.parse_args(argv)
    report = compare(json.loads(args.before.read_text()), json.loads(args.after.read_text()))
    print(json.dumps(report, indent=1, ensure_ascii=False) if args.json else render(report))
    return 1 if args.strict and not passes(report) else 0


if __name__ == "__main__":
    sys.exit(main())
