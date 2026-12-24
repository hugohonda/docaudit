"""Testes da demonstração de `examples/`: os cinco desfechos e o que a saída não mostra."""

import re

import pytest
from examples import demonstrate
from examples.demonstrate import CASES, Outcome, build_document, main, outcome, read_stored, report
from tests.support import make_scanned_pdf

from docaudit import process
from docaudit.backends.stored import StoredRead
from docaudit.types import BBox, Chunk, EntityState, Read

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


def test_pages_in_a_row_with_the_same_outcome_share_a_line(monkeypatch):
    right, wrong, lost = CASES[0], CASES[2], CASES[4]
    cases = (right, right, lost, lost, lost, wrong, wrong, lost, right)
    monkeypatch.setattr(demonstrate, "CASES", cases)
    result, readers = read_stored(build_document())
    text = "\n".join(report(result, readers, stored=False))

    def starts(title: str) -> list[str]:
        lines = _block(text, title).splitlines()
        return [line.split("(")[0].strip() for line in lines if line.startswith("  página")]

    assert starts("1. Leitura") == [
        "páginas 1 a 2: 6 linha",
        "páginas 3 a 5: 9 linha",
        "página 6: 3 linha",
        "página 7: 3 linha",
        "página 8: 3 linha",
        "página 9: 3 linha",
    ]
    assert starts("3. Veredito") == [
        "páginas 1 a 2: confirmado",
        "páginas 3 a 5: sem alerta",
        "página 6: erro do documento",
        "página 7: erro do documento",
        "página 8: sem alerta",
        "página 9: confirmado",
    ]
    checked = _block(text, "2. Verificação")
    assert "páginas 1 a 2: CPF: leitor-a leu ***.***.***-25 (confere)" in checked
    assert "página 6: CPF: leitor-a leu" in checked
    assert "página 7: CPF: leitor-a leu" in checked
    assert "sem valor que a regra confirme ou acuse: página(s) 3 a 5, 8" in checked


def test_the_reading_separates_the_pages_other_readers_read():
    box = BBox(x0=0.1, y0=0.1, x1=0.9, y1=0.13)
    names = ("leitor-a", "leitor-a", "leitor-b", "leitor-a", "leitor-a")

    def reader(name: str) -> StoredRead:
        return StoredRead(
            name,
            "1",
            lambda page: (
                [Chunk.make(page, box, name, "sem valor")] if names[page.index] == name else None
            ),
        )

    readers = [reader("leitor-a"), reader("leitor-b")]
    result = process(build_document(), policy="evidence", cheap=readers)
    text = "\n".join(report(result, readers, stored=False))
    assert "páginas 1 a 2: 2 linha(s) de leitor-a" in _block(text, "1. Leitura")
    assert "página 3: 1 linha(s) de leitor-b" in _block(text, "1. Leitura")
    assert "páginas 1 a 5: sem alerta" in _block(text, "3. Veredito")


def test_the_corrected_pages_in_a_row_stay_one_per_line(monkeypatch):
    monkeypatch.setattr(demonstrate, "CASES", (CASES[1], CASES[1]))
    result, readers = read_stored(build_document())
    verdict = _block("\n".join(report(result, readers, stored=False)), "3. Veredito")
    assert "página 1: erro da leitura, corrigido" in verdict
    assert "página 2: erro da leitura, corrigido" in verdict


def test_the_pages_in_a_row_that_nobody_read_share_a_line():
    empty = StoredRead("leitor-a", "1", lambda _page: None)
    result = process(build_document(), policy="evidence", cheap=[empty])
    text = "\n".join(report(result, [empty], stored=False))
    assert "páginas 1 a 5: 0 linha(s) de nenhum leitor" in _block(text, "1. Leitura")
    assert "páginas 1 a 5: sem veredito" in _block(text, "3. Veredito")


class _LeavesUnread(StoredRead):
    """Serve as linhas guardadas e, nas páginas de `unread`, detecta outras sem conseguir lê-las."""

    def __init__(self, stored: StoredRead, unread: dict[int, int]) -> None:
        super().__init__(stored.name, stored.output_version, stored.lookup)
        self.unread = unread

    def read(self, view):
        boxes = [
            BBox(x0=0.1, y0=0.5 + 0.05 * i, x1=0.9, y1=0.52 + 0.05 * i)
            for i in range(self.unread.get(view.page.index, 0))
        ]
        return Read(super().read(view), unread=boxes)


def test_the_verdict_of_a_page_with_unread_lines_carries_the_warning_and_the_count(stored):
    """O valor foi resolvido, e o desfecho fica: o resto da página é que ninguém leu."""
    _, (first, second) = stored
    readers = [_LeavesUnread(first, {1: 6, 2: 4, 3: 5}), second]
    result = process(
        build_document(), policy="evidence", cheap=readers[:1], confirm=second, spans=True
    )
    assert [p for p, why in result.review().items() if "unread_lines" in why] == [1, 2, 3]
    assert [outcome(result, page) for page in (1, 2, 3)] == [
        Outcome.CORRECTED,
        Outcome.PRINTED,
        Outcome.UNDECIDED,
    ]
    verdict = _block("\n".join(report(result, readers, stored=False)), "3. Veredito").splitlines()

    def line(number: int) -> str:
        (found,) = [text for text in verdict if text.startswith(f"  página {number}: ")]
        return found

    assert line(2).startswith("  página 2: erro da leitura, corrigido (")
    assert line(2).endswith("; aviso: 6 linha(s) não lida(s)")
    assert line(3).startswith("  página 3: erro do documento (")
    assert line(3).endswith("; aviso: 4 linha(s) não lida(s)")
    assert line(4).endswith("; aviso: 5 linha(s) não lida(s)")
    assert "aviso" not in line(1)
    assert "aviso" not in line(5)


def test_a_page_with_unread_lines_leaves_the_group_of_pages_without_alert():
    box = BBox(x0=0.1, y0=0.1, x1=0.9, y1=0.13)
    reader = _LeavesUnread(_reader("leitor-a", "sem valor", box), {2: 6})
    result = process(build_document(), policy="all_cheap", cheap=[reader])
    assert {outcome(result, page.index) for page in result.pages} == {Outcome.NO_ALERT}
    verdict = _block("\n".join(report(result, [reader], stored=False)), "3. Veredito").splitlines()
    pages = [text for text in verdict if text.startswith("  página")]
    assert [text.split(":")[0].strip() for text in pages] == [
        "páginas 1 a 2",
        "página 3",
        "páginas 4 a 5",
    ]
    assert [text.endswith("; aviso: 6 linha(s) não lida(s)") for text in pages] == [
        False,
        True,
        False,
    ]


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
    assert "leitores configurados" in _block(shown(), "6. Soberania")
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


def _reader(name: str, text: str, box: BBox) -> StoredRead:
    """Um leitor que serve uma linha só, em `box`."""
    return StoredRead(name, "1", lambda page: [Chunk.make(page, box, name, text)])


def test_a_value_only_the_replaced_line_had_is_not_credited_to_the_line_that_entered():
    box = BBox(x0=0.1, y0=0.1, x1=0.9, y1=0.13)
    first = _reader("leitor-a", "CNPJ 11.222.333/0001-81 CPF 529.982.247-26", box)
    second = _reader("leitor-b", "CNPJ 11.222.333/0001-8 CPF 529.982.247-25", box)
    result = process(make_scanned_pdf(), policy="evidence", cheap=[first], confirm=second)
    text = "\n".join(report(result, [first, second], stored=False, show_values=True))
    assert "leitor-a leu 11.222.333/0001-81 (confere); leitor-b leu outra coisa" in text


def test_an_amount_the_hidden_layer_reads_otherwise_leaves_the_page_without_a_verdict():
    document = make_scanned_pdf(["Total R$ 1.234,56"])
    layer = process(document, policy="all_cheap", cheap=["text_layer"], trust_layer="always")
    reader = _reader("leitor-a", "Total R$ 1.284,56", layer.chunks[0].bbox)
    result = process(document, policy="evidence", cheap=[reader])
    assert outcome(result, 0) is Outcome.UNDECIDED
    text = _block("\n".join(report(result, [reader], stored=False)), "2. Verificação")
    assert "outro leitor leu outro valor no mesmo lugar: página(s) 1" in text


def test_the_fictitious_page_has_only_letters_the_default_font_draws():
    assert all(line.isascii() for line in demonstrate._lines(0, CASES[0].printed))


@pytest.mark.parametrize("cause", [None, OSError("sem rede")])
def test_an_engine_that_does_not_load_ends_with_a_message(monkeypatch, capsys, cause):
    """A instalação quebrada chega como `ImportError`; o download, com tipo próprio e a causa."""

    def fail(_document):
        raise (ImportError if cause is None else Exception)("o motor não carregou") from cause

    monkeypatch.setattr(demonstrate, "read_live", fail)
    assert main([]) == 2
    assert "o motor não carregou" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("first", "second", "said"),
    [
        (
            ["R$ 1.O00,00"],
            ["R$ 1.000,00"],
            "leitor-a leu R$ 1.O00,00 (não confere); leitor-b leu R$ 1.000,00 (só a forma confere)",
        ),
        (
            ["R$ 1.O00,00"],
            ["R$ 7.000,00"],
            "leitor-a leu R$ 1.O00,00 (não confere); leitor-b leu R$ 7.000,00 (só a forma confere)",
        ),
        (
            ["R$", "1.O00,00"],
            ["R$", "1.O00,00"],
            "leitor-a leu R$ 1.O00,00 (não confere); leitor-b leu R$ 1.O00,00 (não confere)",
        ),
    ],
    ids=["corrigido", "outro valor", "partido em duas linhas"],
)
def test_the_verification_says_what_each_reader_read_of_an_amount(first, second, said):
    """O valor em reais não tem dígito verificador: a leitura bem escrita só tem a forma certa."""

    def reader(name: str, texts: list[str]) -> StoredRead:
        boxes = [BBox(x0=0.1 + 0.3 * i, y0=0.1, x1=0.3 + 0.3 * i, y1=0.13) for i in range(2)]
        return StoredRead(
            name,
            "1",
            lambda page: [
                Chunk.make(page, box, name, text, reading_order=i)
                for i, (box, text) in enumerate(zip(boxes, texts, strict=False))
            ],
        )

    readers = [reader("leitor-a", first), reader("leitor-b", second)]
    result = process(make_scanned_pdf(), policy="evidence", cheap=readers[:1], confirm=readers[1])
    text = _block(
        "\n".join(report(result, readers, stored=False, show_values=True)), "2. Verificação"
    )
    assert said in text
    assert "sem valor que a regra confirme ou acuse" not in text
