"""Testes da régua de `bench/`: o que ela conta numa execução e o que ela aponta entre duas."""

from pathlib import Path

import pytest
from bench.compare import compare, passes, render
from bench.measure import measure, sample
from tests.support import make_pdf, make_scanned_pdf

from docaudit.backends.textlayer import TextLayerReader


def _measured(tmp_path: Path, *lines: str, name: str = "doc.pdf") -> dict:
    ops = " ".join(
        f"BT /F1 9 Tf 40 {800 - 14 * n} Td ({line}) Tj ET" for n, line in enumerate(lines)
    )
    path = tmp_path / name
    path.write_bytes(make_pdf(ops))
    return measure({path.name: path}, {"policy": "all_cheap", "cheap": ["text_layer"]})


def test_a_measure_counts_what_each_page_carries_and_how_often_it_was_read(tmp_path):
    measured = _measured(tmp_path, "CPF 111.444.777-35", "fls. 12")
    (page,) = measured["documents"][0]["pages"]
    assert page["substrate"] == "born_digital"
    assert page["sources"] == ["text_layer"]
    assert page["entities"]["CPF:confirmed"] == 1
    assert page["layer_reads"] >= 1
    assert page["renders"] == 0
    assert measured["options"] == {"policy": "all_cheap", "cheap": ["text_layer"]}


def test_a_reader_given_as_an_instance_goes_to_the_measure_by_its_name(tmp_path):
    path = tmp_path / "doc.pdf"
    path.write_bytes(make_pdf("BT /F1 9 Tf 40 800 Td (x) Tj ET"))
    measured = measure({path.name: path}, {"policy": "all_cheap", "cheap": [TextLayerReader()]})
    assert measured["options"]["cheap"] == ["text_layer"]


def test_a_document_that_is_refused_stays_in_the_measure_with_its_error(tmp_path):
    path = tmp_path / "broken.pdf"
    path.write_bytes(b"not a pdf")
    measured = measure({path.name: path}, {"policy": "all_cheap", "cheap": ["text_layer"]})
    assert measured["documents"][0]["pages"] == []
    assert "error" in measured["documents"][0]


def test_two_measures_of_the_same_pages_say_what_was_lost_gained_and_changed(tmp_path):
    before = _measured(tmp_path, "CPF 111.444.777-35")
    after = _measured(tmp_path, "CPF 111.444.777-35")
    page = before["documents"][0]["pages"][0]
    page["stamp"] = {"format": "e-saj", "code": "AbCd1234", "process": None}
    page["folha"] = {"value": 12, "in_sequence": True}
    after["documents"][0]["pages"][0]["folha"] = {"value": 13, "in_sequence": True}
    after["documents"][0]["pages"][0]["gazette"] = "123"

    report = compare(before, after)

    assert report["pages"] == {"both": 1, "only_before": 0, "only_after": 0}
    assert report["fields"]["stamp"]["born_digital"] == {"perdeu": 1}
    assert report["fields"]["folha"]["born_digital"] == {"trocou": 1}
    assert report["fields"]["gazette"]["born_digital"] == {"ganhou": 1}
    assert [c["outcome"] for c in report["changed"]] == ["perdeu", "trocou", "ganhou"]
    assert "stamp perdeu: AbCd1234 (None) -> None" in render(report)


def test_an_option_that_is_refused_stops_the_measure(tmp_path):
    path = tmp_path / "doc.pdf"
    path.write_bytes(make_pdf("BT /F1 9 Tf 40 800 Td (x) Tj ET"))
    with pytest.raises(ValueError, match="desconhecido"):
        measure({path.name: path}, {"policy": "all_cheap", "stamps": ["no-such-format"]})


def test_a_comparison_does_not_pass_when_a_page_is_missing_or_a_document_failed(tmp_path):
    before = _measured(tmp_path, "CPF 111.444.777-35")
    same = _measured(tmp_path, "CPF 111.444.777-35")
    assert passes(compare(before, same))

    empty = {**same, "documents": [{"name": "doc.pdf", "pages": [], "error": "DocumentError: x"}]}
    report = compare(before, empty)
    assert report["pages"]["only_before"] == 1
    assert report["failed"]["after"] == ["doc.pdf"]
    assert not passes(report)


def test_a_stamp_that_keeps_the_code_and_loses_the_process_number_has_changed(tmp_path):
    before = _measured(tmp_path, "CPF 111.444.777-35")
    after = _measured(tmp_path, "CPF 111.444.777-35")
    before["documents"][0]["pages"][0]["stamp"] = {"format": "e-saj", "code": "Ab", "process": "1"}
    after["documents"][0]["pages"][0]["stamp"] = {"format": "e-saj", "code": "Ab", "process": None}
    report = compare(before, after)
    assert report["fields"]["stamp"]["born_digital"] == {"trocou": 1}
    assert not passes(report)


def test_a_page_that_loses_lines_or_a_checked_value_does_not_pass(tmp_path):
    before = _measured(tmp_path, "CPF 111.444.777-35", "Peticao")
    same = _measured(tmp_path, "CPF 111.444.777-35", "Peticao")
    fewer = _measured(tmp_path, "CPF 111.444.777-35")
    report = compare(before, fewer)
    assert report["lines"]["born_digital"] == {"menos linhas": 1}
    assert [(c["field"], c["before"], c["after"]) for c in report["changed"]] == [
        ("lines", "text_layer 2", "text_layer 1")
    ]
    assert not passes(report)

    same["documents"][0]["pages"][0]["entities"] = {"CPF:failed": 1}
    report = compare(before, same)
    assert [(c["field"], c["outcome"]) for c in report["changed"]] == [("CPF:confirmed", "perdeu")]
    assert "lines perdeu: text_layer 2 -> text_layer 1" in render(compare(before, fewer))
    assert not passes(report)


def test_a_page_that_changed_tier_is_counted_apart_and_its_lines_are_not_judged(tmp_path):
    before = _measured(tmp_path, "CPF 111.444.777-35", "Peticao")
    after = _measured(tmp_path, "CPF 111.444.777-35")
    after["documents"][0]["pages"][0]["tier"] = "strong"
    report = compare(before, after)
    assert report["lines"]["born_digital"] == {"mudou de etapa": 1}
    assert passes(report)
    assert "mudou de etapa" in render(report)


def test_a_sample_draws_pages_of_each_substrate_and_is_the_same_for_a_seed(tmp_path):
    paths = {}
    for n in range(4):
        paths[f"born{n}.pdf"] = tmp_path / f"born{n}.pdf"
        paths[f"born{n}.pdf"].write_bytes(make_pdf("BT /F1 9 Tf 40 800 Td (x) Tj ET"))
    paths["scan.pdf"] = tmp_path / "scan.pdf"
    paths["scan.pdf"].write_bytes(make_scanned_pdf())
    chosen = sample(paths, per_substrate=2, seed=7)
    assert chosen == sample(paths, per_substrate=2, seed=7)
    assert "scan.pdf" in chosen
    assert len([name for name in chosen if name.startswith("born")]) == 2
    measured = measure(paths, {"policy": "all_cheap", "cheap": ["text_layer"]}, chosen)
    assert sorted(d["name"] for d in measured["documents"]) == sorted(chosen)


def test_the_options_of_a_measure_can_come_from_a_file(tmp_path):
    from bench.measure import main

    (tmp_path / "doc.pdf").write_bytes(make_pdf("BT /F1 9 Tf 40 800 Td (x) Tj ET"))
    options = tmp_path / "options.py"
    options.write_text('OPTIONS = {"policy": "all_cheap", "cheap": ["text_layer"]}\n')
    out = tmp_path / "out.json"
    assert main([str(tmp_path / "doc.pdf"), "-o", str(out), "--options", str(options)]) == 0
    measured = __import__("json").loads(out.read_text())
    assert measured["options"]["policy"] == "all_cheap"
    assert measured["documents"][0]["pages"][0]["lines_by_source"] == {"text_layer": 1}
