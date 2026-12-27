"""Os ids com dígito verificador que entram por escolha: PIS, título de eleitor e CNH."""

import pytest
from tests.support.fixtures import make_page, make_pdf

import docaudit
from docaudit import EntityState
from docaudit.policies import (
    AMOUNT_BRL,
    ARRECADACAO,
    BOLETO,
    CNH,
    CNJ,
    CNPJ,
    CPF,
    DATE_DMY,
    DEFAULT_ENTITIES,
    DEFAULT_SIGNALS,
    IDENTIFIERS,
    NFE_KEY,
    PIS,
    VOTER_ID,
    EvidenceRouter,
    FailsCheck,
    entities_of,
    failures,
)
from docaudit.types import BBox, Chunk


def _line(page, y: float, text: str) -> Chunk:
    return Chunk.make(page, BBox(x0=0.1, y0=y, x1=0.9, y1=y + 0.02), "fake", text)


@pytest.mark.parametrize(
    ("check", "good", "bad"),
    [
        (PIS, "252.27986.42-9", "252.27986.42-8"),
        (PIS, "649.35981.46-9", "649.35981.4b-9"),
        (VOTER_ID, "7513 1377 2879", "7513 1377 2878"),
        (VOTER_ID, "6249 8494 2801", "6249 8494 28O1"),
        (CNH, "CNH 98765432100", "CNH 98765432101"),
        (CNH, "Registro nº 98765432100", "Registro nº 9876543210O"),
    ],
)
def test_each_identifier_confirms_a_true_value_and_fails_a_swapped_one(check, good, bad):
    assert failures(check, f"ver {good} e {bad}.") == 1
    assert failures(check, f"ver {good}.") == 0


def test_the_label_stays_out_of_the_value_and_a_bare_number_is_not_an_id():
    page = make_page(0)
    labeled = _line(page, 0.1, "PIS/PASEP: 25227986429 e Título de Eleitor nº 751313772879")
    with_label_in_form = _line(page, 0.2, "CNH 98765432100 e RENAVAM: 00639884962")
    bare = _line(page, 0.3, "protocolo 25227986429 e telefone 751313772879 e registro 1234")
    found = entities_of(list(IDENTIFIERS), page, [labeled, with_label_in_form, bare])
    assert [(e.kind, e.value, e.state) for e in found] == [
        ("PIS", "25227986429", EntityState.CONFIRMED),
        ("título de eleitor", "751313772879", EntityState.CONFIRMED),
        ("CNH", "98765432100", EntityState.CONFIRMED),
    ], "o RENAVAM não é identificador da biblioteca"


def test_the_thirteen_digit_voter_id_of_sao_paulo_enters_by_the_label():
    # Nove de sequência, UF 01, e os dois dígitos calculados sobre os oito primeiros.
    page = make_page(0)
    line = _line(page, 0.1, "Título de Eleitor 1234567890191 e Título de Eleitor 1234567890281")
    found = entities_of([VOTER_ID], page, [line])
    assert [(e.value, e.state) for e in found] == [
        ("1234567890191", EntityState.CONFIRMED),
        ("1234567890281", EntityState.FAILED),
    ], "treze dígitos valem só em São Paulo e Minas Gerais"
    assert VOTER_ID.is_valid("1234 5678 0191"), "o mesmo título com oito de sequência"


def test_thirteen_digits_from_another_state_fail_even_with_the_right_check_digits():
    # UF 03, com os dois dígitos certos: com doze dígitos confere, com treze não.
    assert VOTER_ID.is_valid("1234 5678 0396")
    page = make_page(0)
    found = entities_of([VOTER_ID], page, [_line(page, 0.1, "Título de Eleitor 1234567890396")])
    assert [(e.value, e.state) for e in found] == [("1234567890396", EntityState.FAILED)]


def test_the_identifiers_stay_out_of_the_defaults_and_enter_by_choice():
    assert not set(IDENTIFIERS) & set(DEFAULT_ENTITIES)
    assert not any(isinstance(s, FailsCheck) and s.check in IDENTIFIERS for s in DEFAULT_SIGNALS)
    policy = EvidenceRouter([*DEFAULT_SIGNALS, *map(FailsCheck, IDENTIFIERS)])
    assert [c.check.name for c in policy.checks[-3:]] == ["PIS", "título de eleitor", "CNH"]


def test_process_reports_the_chosen_identifiers_with_the_line_they_came_from():
    pdf = make_pdf("BT /F1 12 Tf 72 700 Td (PIS 252.27986.42-9 RENAVAM 86769597308) Tj ET")
    result = docaudit.process(pdf, cheap=["text_layer"], entities=[*DEFAULT_ENTITIES, *IDENTIFIERS])
    kinds = {(e.kind, e.value, e.state) for e in result.entities}
    assert ("PIS", "252.27986.42-9", EntityState.CONFIRMED) in kinds
    assert not any(kind == "RENAVAM" for kind, _, _ in kinds)


_NFE = "35240311222333000181550010000123451123456789"
_ALL = (CPF, CNPJ, CNJ, PIS, VOTER_ID, CNH, NFE_KEY, BOLETO, ARRECADACAO, AMOUNT_BRL, DATE_DMY)


def _kinds(text: str) -> list[str]:
    return sorted(c.name for c in _ALL for _ in c.pattern.finditer(f"ver {text} fim"))


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("529.982.247-25", "CPF"),
        ("11.222.333/0001-81", "CNPJ"),
        ("9001087-60.2022.8.26.0390", "CNJ"),
        ("252.27986.42-9", "PIS"),
        ("7513 1377 2879", "título de eleitor"),
        ("CNH 98765432100", "CNH"),
        (_NFE, "chave de acesso"),
        (" ".join(_NFE[i : i + 4] for i in range(0, 44, 4)), "chave de acesso"),
        ("23793.38128 60007.827136 95000.063305 4 84660000002603", "linha digitável de boleto"),
        ("81670000001-0 23456789999-7 99999999999-1 99999999999-1", "código de arrecadação"),
        ("R$ 12.500,00", "valor em reais"),
        ("10/03/2024", "data"),
    ],
)
def test_each_printed_value_matches_only_its_own_field(text, kind):
    assert _kinds(text) == [kind]


@pytest.mark.parametrize(
    "text",
    ["2019 2020 2021 2022 2023", "4111 1111 1111 1111", "(11) 98765-4321", "01310-100"],
)
def test_a_run_of_number_groups_or_a_phone_matches_no_field(text):
    assert _kinds(text) == []


def test_a_voter_id_next_to_a_word_still_matches():
    assert _kinds("Título 7513 1377 2879 Zona 012") == ["título de eleitor"]


def test_a_year_followed_by_two_words_is_not_a_voter_id():
    assert _kinds("em 2019 para cada caso") == []


def test_a_voter_id_with_one_misread_digit_per_group_still_matches():
    assert _kinds("7S13 1377 2879") == ["título de eleitor"]
