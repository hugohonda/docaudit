"""Testes da régua de `bench/`: o que ela conta numa execução e o que ela aponta entre duas."""

from pathlib import Path

from bench.compare import compare, render
from bench.measure import measure
from tests.support import make_pdf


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
    assert "stamp perdeu: AbCd1234 -> None" in render(report)
