"""Testes da demonstração de `examples/`: os cinco desfechos e o que a saída não mostra."""

import re

import pytest
from examples.demonstrate import CASES, Outcome, build_document, main, outcome, read_stored, report

from docaudit.backends.stored import StoredRead
from docaudit.types import EntityState

WHOLE_CPF = re.compile(r"\d{3}\.?\d{3}\.?\d{3}-?\d{2}")

BLOCKS = (
    "1. Leitura",
    "2. Verificação",
    "3. Veredito",
    "4. Inventário",
    "5. Custo",
    "6. Soberania",
)


class _External(StoredRead):
    """Um leitor que declara enviar a página para fora; nada é lido nem enviado."""

    external = True


@pytest.fixture(scope="module")
def stored():
    return read_stored(build_document())


@pytest.fixture
def shown(capsys):
    """A saída do comando com as leituras guardadas e as opções dadas."""

    def run(*options: str) -> str:
        assert main(["--stored", *options]) == 0
        return capsys.readouterr().out

    return run


def _block(text: str, title: str) -> str:
    """O texto de um bloco, do título dele ao do seguinte."""
    rest = text.split(title, 1)[1]
    following = BLOCKS[BLOCKS.index(title) + 1 :]
    return rest.split(following[0], 1)[0] if following else rest


def test_each_page_of_the_fictitious_document_has_its_own_outcome(stored):
    result, _ = stored
    assert [outcome(result, page.index) for page in result.pages] == [
        Outcome.CONFIRMED,
        Outcome.CORRECTED,
        Outcome.PRINTED,
        Outcome.UNDECIDED,
        Outcome.NO_ALERT,
    ]


def test_the_result_carries_the_fields_the_outcomes_come_from(stored):
    result, _ = stored
    found = {e.page: (e.value, e.state, e.printed) for e in result.entities}
    assert found == {
        0: (CASES[0].printed, EntityState.CONFIRMED, None),
        1: (CASES[1].printed, EntityState.CONFIRMED, None),
        2: (CASES[2].printed, EntityState.FAILED, "leitor-b"),
        3: (CASES[3].first, EntityState.FAILED, None),
    }


def test_the_first_line_says_the_mode_and_that_it_is_not_a_measure(shown):
    first = shown().splitlines()[0]
    assert "leituras guardadas" in first
    assert "exemplo, não é medida" in first


def test_the_output_has_the_six_blocks_in_order(shown):
    text = shown()
    places = [text.index(title) for title in BLOCKS]
    assert places == sorted(places)


def test_the_output_has_no_whole_cpf_and_no_piece_of_one(shown):
    text = shown()
    assert WHOLE_CPF.search(text) is None
    assert not [piece for piece in ("529.982", "982.247", "111.444", "444.777") if piece in text]


def test_the_values_appear_only_when_asked_and_never_in_the_inventory(shown):
    text = shown("--show-values")
    assert CASES[0].printed in text
    inventory = _block(text, "4. Inventário")
    assert "CPF" in inventory
    assert "***" not in inventory
    # O único número do inventário é o da página.
    assert {int(n) for n in re.findall(r"\d+", inventory)} <= {1, 2, 3, 4, 5}


def test_the_lost_value_is_named_only_when_the_printed_one_is_known(shown, stored):
    lost = shown().split("página 5: sem alerta", 1)[1]
    assert "perda sem aviso: o método não vê este caso" in lost
    result, readers = stored
    unknown = "\n".join(report(result, readers, stored=False))
    assert "leitores reais" in unknown.splitlines()[0]
    assert "perda sem aviso" not in unknown
    assert "o que se perde sem sinal não aparece aqui" in unknown


def test_the_cost_counts_the_page_that_would_go_to_the_expensive_reader(shown):
    cost = _block(shown("--price-per-thousand", "10", "--price-date", "2026-12-23"), "5. Custo")
    assert "iriam ao leitor caro: 1" in cost
    assert "0,01" in cost
    assert "2026-12-23" in cost


def test_a_reader_that_failed_is_said_in_the_verification(stored):
    result, readers = stored
    decisions = [
        d.model_copy(update={"failures": ("leitor-b: mensagem do motor",)}) if d.page == 3 else d
        for d in result.decisions
    ]
    broken = result.model_copy(update={"decisions": tuple(decisions)})
    text = _block("\n".join(report(broken, readers, stored=True)), "2. Verificação")
    assert "um leitor falhou, e o aviso diz qual: página(s) 4" in text
    assert "mensagem do motor" not in text


def test_a_price_without_its_date_is_refused(capsys):
    with pytest.raises(SystemExit):
        main(["--stored", "--price-per-thousand", "10"])
    assert "--price-date" in capsys.readouterr().err


def test_sovereignty_counts_the_external_readers_it_was_given(shown, stored):
    assert "0 páginas enviadas a leitor externo" in _block(shown(), "6. Soberania")
    result, readers = stored
    text = "\n".join(
        report(result, [*readers, _External("hospedado", "1", lambda _page: None)], stored=True)
    )
    assert "0 páginas enviadas" not in text
    assert "hospedado" in _block(text, "6. Soberania")


def test_the_output_promises_nothing_it_does_not_show(shown):
    text = shown().lower()
    words = ("anonimiza", "garante", "prova", "vezes", "conexões")
    assert not [word for word in words if word in text]
