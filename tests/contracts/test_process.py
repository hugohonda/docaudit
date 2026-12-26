"""Ponta a ponta de `process` com backends falsos.

Valida o que a biblioteca promete sem depender de nenhum peso de modelo: que
páginas nativas digitais saem da camada de texto sem tocar no OCR, que o
orçamento é respeitado, que o cache evita a segunda chamada e que o portão de
anonimização barra um backend externo.
"""

import re
import time
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Literal

import pytest
from tests.support import FakeVLM, ReaderContract, make_page, make_pdf, make_scanned_pdf
from tests.support.fixtures import EMPTY_PAGE, TEXT_CENTRAL

from docaudit import Budget, mark_furniture, process
from docaudit.backends.stored import StoredRead
from docaudit.backends.textlayer import TextLayerReader
from docaudit.cache import ModelCallCache
from docaudit.pdf import PageView, RegionView, drawn_lines_of, load_pages, opened, pages_of
from docaudit.policies import (
    AMOUNT_BRL,
    CPF,
    ESAJ_STAMP,
    GAZETTE_FORMATS,
    Check,
    EvidenceRouter,
    FailsCheck,
    StampFormat,
)
from docaudit.process import (
    RASTER_MARGIN,
    _in_place_of_pixels,
    _read_cached,
    _read_cascade,
    folhas_of,
    stamps_of,
)
from docaudit.types import BBox, Chunk, EntityState, ExternalBackendError, Read, Region, Tier


def _is_blank(image: bytes) -> bool:
    """Um motor de verdade não inventa texto numa página branca; o fake também não."""
    if not image:
        return True
    import io

    from PIL import Image

    lo, hi = Image.open(io.BytesIO(image)).convert("L").getextrema()
    return lo == hi


class FakeOCR:
    """Devolve uma caixa fixa com texto previsível, e conta as chamadas."""

    name = "fake-ocr"
    external = False
    output_version = "v1"

    def __init__(self):
        self.calls = 0

    def read(self, view):
        self.calls += 1
        # A imagem primeiro: é ela que carimba o hash na página.
        image = view.image()
        page = view.page
        bbox = BBox(x0=0.1, y0=0.1, x1=0.9, y1=0.2)
        text = "" if _is_blank(image) else f"ocr pagina {page.index}"
        return [
            Chunk(
                id=Chunk.make_id(Chunk.key_of(page), bbox, self.name, text, page=page.index),
                page=page.index,
                bbox=bbox,
                text=text,
                source=self.name,
                confidence=0.8,
                reading_order=0,
            )
        ]


@pytest.fixture
def scanned_doc():
    """Cinco páginas sem texto: o caso que o padrão just-in-time não cobre."""
    return make_pdf(*[EMPTY_PAGE] * 5)


def test_text_layer_wins_the_cascade_on_born_digital():
    """Cascata declarativa: a camada de texto aceita a página e o OCR nem é chamado."""
    ocr = FakeOCR()
    result = process(make_pdf(TEXT_CENTRAL), policy="all_cheap", cheap=["text_layer", ocr])
    assert ocr.calls == 0
    assert {c.source for c in result.chunks} == {"text_layer"}
    assert "EDITAL" in " ".join(c.text for c in result.chunks)


def test_text_layer_declines_a_scan_and_the_cascade_falls_through(scanned_doc):
    """Num escaneado a camada de texto recusa, e o próximo leitor assume."""
    ocr = FakeOCR()
    result = process(scanned_doc, policy="all_cheap", cheap=["text_layer", ocr])
    assert ocr.calls == 5
    assert {c.source for c in result.chunks} == {"fake-ocr"}


def test_cascade_order_is_the_callers():
    """Invertida a ordem, o OCR vence mesmo numa página nativa digital."""
    ocr = FakeOCR()
    result = process(make_pdf(TEXT_CENTRAL), policy="all_cheap", cheap=[ocr, "text_layer"])
    assert ocr.calls == 1
    assert {c.source for c in result.chunks} == {"fake-ocr"}


class _FailsOnPage(FakeOCR):
    """Um leitor cujo motor falha numa página: o erro nativo vira `RuntimeError`."""

    name = "falha"

    def __init__(self, page: int | None):
        """`page` é a página que falha; `None`, todas, como um motor quebrado."""
        super().__init__()
        self.page = page

    def read(self, view):
        if self.page in (None, view.page.index):
            raise RuntimeError("motor caiu")
        return super().read(view)


def test_a_reader_failing_on_one_page_hands_it_to_the_next(scanned_doc):
    """A falha fica na página: o seguinte da cascata a lê, o gasto a conta e a decisão a diz."""
    backup = FakeOCR()
    with pytest.warns(RuntimeWarning, match="falha falhou na página 2"):
        result = process(scanned_doc, policy="all_cheap", cheap=[_FailsOnPage(2), backup])
    assert backup.calls == 1
    assert {c.page for c in result.chunks if c.source == "fake-ocr"} == {2}
    assert result.spent.pages_cheap_failed == 1.0
    failures = {d.page: d.failures for d in result.decisions}
    assert failures[2] == ("falha: motor caiu",)
    assert all(not f for page, f in failures.items() if page != 2)


@pytest.mark.parametrize(("page", "expected"), [(2, [2]), (None, [0, 1, 2, 3, 4])])
def test_a_reader_that_fails_keeps_the_read_and_marks_the_pages(scanned_doc, page, expected):
    """A falha não derruba o documento: a decisão diz cada página que ficou sem leitor."""
    with pytest.warns(RuntimeWarning, match="falha falhou na página"):
        result = process(scanned_doc, policy="all_cheap", cheap=[_FailsOnPage(page)])
    assert [d.page for d in result.decisions if d.incomplete] == expected


def test_a_failure_another_reader_covered_is_not_incomplete(scanned_doc):
    """O seguinte da cascata leu: a nota fica em `failures`, e a página está inteira."""
    with pytest.warns(RuntimeWarning):
        result = process(scanned_doc, policy="all_cheap", cheap=[_FailsOnPage(2), FakeOCR()])
    assert not any(d.incomplete for d in result.decisions)
    assert next(d for d in result.decisions if d.page == 2).failures


def test_a_blank_page_nobody_failed_on_is_not_incomplete(scanned_doc):
    """Página que o leitor leu e achou vazia é uma leitura, e não uma falha."""

    result = process(scanned_doc, policy="all_cheap", cheap=[_Says("vazio", {})])
    assert not any(d.incomplete for d in result.decisions)


def test_a_layer_line_does_not_hide_a_reader_that_failed_on_the_raster():
    """A tarja da camada não faz a página parecer lida: o corpo ficou sem leitor."""
    doc = make_scanned_pdf(["Num. 41560374 - Pag. 2"], render_mode=0, text_y=30)
    with pytest.warns(RuntimeWarning, match="falha falhou"):
        result = process(doc, policy="all_cheap", cheap=["text_layer", _FailsOnPage(None)])
    assert [c.source for c in result.chunks] == ["text_layer"]
    assert result.decisions[0].incomplete


def test_a_raster_reader_with_nothing_stored_passes_the_raster_to_the_next_one():
    """A leitura guardada sem a página não encerra a cascata: o corpo vai ao OCR seguinte."""
    doc = make_scanned_pdf(["Num. 41560374 - Pag. 2"], render_mode=0, text_y=30)
    nothing = StoredRead("guardada", "v1", lambda page: None)
    result = process(doc, cheap=["text_layer", nothing, FakeOCR()])
    assert result.read_by() == {0: ("fake-ocr", "text_layer")}


def test_a_raster_reader_that_fails_passes_the_raster_to_the_next_one():
    """A falha no raster é como a mão vazia: o seguinte lê, e a página não fica incompleta."""
    doc = make_scanned_pdf(["Num. 41560374 - Pag. 2"], render_mode=0, text_y=30)
    cheap = ["text_layer", _FailsOnPage(None), FakeOCR()]
    with pytest.warns(RuntimeWarning, match="falha falhou"):
        result = process(doc, policy="all_cheap", cheap=cheap)
    assert result.read_by() == {0: ("fake-ocr", "text_layer")}
    assert not result.decisions[0].incomplete
    assert result.decisions[0].failures


def test_a_costly_reader_failing_keeps_the_cheap_read_whole():
    """A leitura barata ficou inteira: a falha do leitor caro não a torna incompleta."""
    doc = make_scanned_pdf(["CPF 529.982.247-27"])

    class Broken(FakeVLM):
        def read(self, view):
            raise RuntimeError("servidor caiu")

    with pytest.warns(RuntimeWarning):
        result = process(
            doc, policy="evidence", cheap=["text_layer"], strong=Broken(), trust_layer="always"
        )
    assert result.chunks
    assert not result.decisions[0].incomplete
    assert result.decisions[0].failures


def test_read_by_says_who_read_a_page_the_substrate_calls_digital():
    """A tarja vem da camada e o corpo dos pixels: a classe da página não diz isso."""
    doc = make_scanned_pdf(["Num. 41560374 - Pag. 2"], render_mode=0, text_y=30)
    result = process(doc, cheap=["text_layer", FakeOCR()])
    assert result.read_by() == {0: ("fake-ocr", "text_layer")}


def test_read_by_of_a_page_nobody_read_is_empty(scanned_doc):
    result = process(scanned_doc, policy="all_cheap", cheap=[_Says("vazio", {})])
    assert set(result.read_by().values()) == {()}


def test_verification_counts_each_check_by_state_and_the_printed_errors():
    """O CPF que outra família lê igual falha e conta em `printed`; o válido só no estado."""
    doc = make_scanned_pdf(["CPF 529.982.247-27", "CPF 529.982.247-25"])
    result = process(
        doc,
        policy="evidence",
        cheap=["text_layer"],
        confirm=FakeVLM(text="CPF 529.982.247-27 CPF 529.982.247-25"),
        trust_layer="always",
    )
    assert result.verification() == {0: {"CPF": {"failed": 1, "printed": 1, "confirmed": 1}}}


def test_review_names_the_printed_error_and_leaves_a_clean_page_out():
    """O erro que outra família repete é do documento; a página sem motivo não entra."""
    doc = make_scanned_pdf(["CPF 529.982.247-27", "CPF 529.982.247-25"])
    result = process(
        doc,
        policy="evidence",
        cheap=["text_layer"],
        confirm=FakeVLM(text="CPF 529.982.247-27 CPF 529.982.247-25"),
        trust_layer="always",
    )
    assert result.review() == {0: ("printed_invalid",)}
    failed = next(e for e in result.entities if e.state.value == "failed")
    assert [o.same for o in result.readings(failed)] == [True]
    valid = next(e for e in result.entities if e.state.value == "confirmed")
    assert result.readings(valid) == ()


def test_review_separates_the_page_nobody_read_from_the_one_another_reader_covered(scanned_doc):
    with pytest.warns(RuntimeWarning):
        lost = process(scanned_doc, policy="all_cheap", cheap=[_FailsOnPage(2)])
    assert lost.review() == {2: ("incomplete",)}
    with pytest.warns(RuntimeWarning):
        covered = process(scanned_doc, policy="all_cheap", cheap=[_FailsOnPage(2), FakeOCR()])
    assert covered.review() == {2: ("reader_failed",)}


def test_review_marks_the_value_that_fails_with_no_other_reading(scanned_doc):
    cheap = _Says("cheap", {0: "CPF 529.982.247-26", 1: "texto limpo"})
    result = process(scanned_doc, policy="all_cheap", cheap=[cheap])
    assert result.review() == {0: ("failed_value",)}


def test_verification_leaves_out_a_page_without_values(scanned_doc):
    assert process(scanned_doc, policy="all_cheap", cheap=[FakeOCR()]).verification() == {}


def test_scanned_pages_go_through_the_cheap_ocr(scanned_doc):
    ocr = FakeOCR()
    process(scanned_doc, policy="all_cheap", cheap=[ocr])
    assert ocr.calls == 5


def test_budget_caps_escalation(scanned_doc):
    """Cinco páginas em branco voltam vazias do OCR; o orçamento deixa escalar duas."""
    vlm = FakeVLM()
    result = process(
        scanned_doc,
        policy="evidence",
        budget=Budget(max_strong_fraction=0.4),
        cheap=[FakeOCR()],
        strong=vlm,
    )
    assert vlm.calls == 2
    assert result.spent.pages_strong == 2.0
    assert result.spent.pages_cheap == 5.0, "a política precisa da leitura barata de todas"
    assert sum(d.tier is Tier.STRONG for d in result.decisions) == 2


def test_the_cap_holds_for_a_policy_that_sends_every_page(scanned_doc):
    """`all_strong` não corta sozinha: o teto é de `process`, e o que sobra é lido no barato."""
    ocr, vlm = FakeOCR(), FakeVLM()
    result = process(
        scanned_doc,
        policy="all_strong",
        budget=Budget(max_strong_pages=2),
        cheap=[ocr],
        strong=vlm,
    )
    tiers = [d.tier for d in result.decisions]
    assert vlm.calls == 2
    assert tiers == [Tier.STRONG, Tier.STRONG, Tier.CHEAP, Tier.CHEAP, Tier.CHEAP]
    assert ocr.calls == 3, "as três páginas fora do teto ficam com a leitura barata"
    assert result.decisions[2].reason.endswith("fora do teto de 2 página(s)")


def test_the_fraction_cap_counts_the_selected_pages(scanned_doc):
    """Com `pages=`, a fração vale sobre as páginas pedidas, e não sobre o documento."""
    vlm = FakeVLM()
    result = process(
        scanned_doc,
        policy="all_strong",
        budget=Budget(max_strong_fraction=0.5),
        cheap=[FakeOCR()],
        strong=vlm,
        pages={0, 1},
    )
    assert vlm.calls == 1
    assert [d.tier for d in result.decisions] == [Tier.STRONG, Tier.CHEAP]


def test_without_a_vlm_nothing_escalates(scanned_doc):
    result = process(scanned_doc, policy="all_strong", cheap=[FakeOCR()])
    assert result.spent.pages_strong == 0.0
    assert all(c.source == "fake-ocr" for c in result.chunks)


def test_cache_prevents_the_second_call(tmp_path):
    doc = make_pdf(*[f"BT /F1 24 Tf 100 400 Td (pagina {i}) Tj ET" for i in range(5)])
    vlm = FakeVLM()
    cache = ModelCallCache(tmp_path / "c.sqlite")
    kwargs = {"policy": "all_strong", "cheap": [FakeOCR()], "strong": vlm, "cache": cache}
    first = process(doc, **kwargs)
    assert vlm.calls == 5
    second = process(doc, **kwargs)
    assert vlm.calls == 5, "a segunda passada tinha de sair toda do cache"
    assert [c.text for c in first.chunks] == [c.text for c in second.chunks]
    cache.close()


def test_cache_key_is_per_document_page(scanned_doc, tmp_path):
    """Cinco páginas de bytes idênticos são cinco leituras, e cinco entradas.

    A chave identifica a página pelo documento e pelo índice, não pelos pixels,
    para que consultar o cache não custe renderizar. O que se perde é partilhar
    a entrada entre páginas idênticas, raras num auto.
    """
    vlm = FakeVLM()
    cache = ModelCallCache(tmp_path / "c.sqlite")
    result = process(scanned_doc, policy="all_strong", cheap=[FakeOCR()], strong=vlm, cache=cache)
    assert vlm.calls == 5
    assert len(cache) == 5
    assert [c.page for c in result.chunks] == [0, 1, 2, 3, 4]
    assert len({c.id for c in result.chunks}) == 5
    cache.close()


def test_cache_serves_the_cheap_tier_too(scanned_doc, tmp_path):
    """OCR barato de mil páginas é caro de repetir: a segunda passada não o chama."""
    ocr = FakeOCR()
    cache = ModelCallCache(tmp_path / "c.sqlite")
    first = process(scanned_doc, cheap=[ocr], cache=cache)
    assert ocr.calls == 5
    assert first.spent.pages_cheap_cached == 0.0
    second = process(scanned_doc, cheap=[ocr], cache=cache)
    assert ocr.calls == 5
    assert second.spent.pages_cheap_cached == 5.0
    assert [c.id for c in first.chunks] == [c.id for c in second.chunks]
    cache.close()


def test_result_carries_the_library_version(scanned_doc):
    result = process(scanned_doc, policy="all_cheap", cheap=[FakeOCR()])
    assert result.library_version


def test_a_reread_that_fails_is_told_and_the_page_goes_on_to_the_costly_reader(scanned_doc):
    """O leitor da outra família caiu: a falha fica no resultado, e a página segue sem veredito."""
    cheap = _Says("cheap", {0: "CPF 529.982.247-26"})
    vlm = FakeVLM(text="CPF 529.982.247-25")
    with pytest.warns(RuntimeWarning, match="o leitor falha falhou na página 0"):
        result = process(
            scanned_doc,
            policy="evidence",
            cheap=[cheap],
            confirm=_FailsOnPage(None),
            strong=vlm,
            pages={0},
        )
    (decision,) = result.decisions
    assert decision.tier is Tier.STRONG
    assert any(step.startswith("releitura por falha falhou") for step in decision.steps)
    assert vlm.calls == 1
    (failure,) = decision.failures
    assert "falha" in failure
    assert "reader_failed" in result.review()[0]


def test_the_run_names_every_reader_that_read_a_line_with_its_version(scanned_doc):
    """Cada `Chunk.source` é chave de `run.versions`, e os argumentos estão no registro."""
    cheap = _Says("cheap", {0: "CPF 529.982.247-26", 1: "CPF 529.982.247-26", 2: "limpo"})
    other = _Says("other", {0: "CPF 529.982.247-27", 1: "CPF 529.982.247-25"})
    vlm = FakeVLM()
    result = process(
        scanned_doc,
        policy="evidence",
        budget=Budget(max_strong_pages=3),
        cheap=[cheap],
        confirm=other,
        strong=vlm,
        pages={0, 1, 2},
    )
    run = result.run
    assert run is not None
    sources = {c.source for c in result.chunks} | {o.reading.source for o in result.others}
    assert sources == {"cheap", "other", "fake-vlm"}
    assert run.versions == {
        "cheap": "v1",
        "other": "v1",
        "fake-vlm": vlm.output_version,
    }
    assert (run.policy, run.cheap, run.confirm, run.strong) == (
        "evidence",
        ("cheap",),
        "other",
        "fake-vlm",
    )
    assert run.budget == Budget(max_strong_pages=3)
    assert (run.reread, run.trust_layer, run.dpi) == ("page", "visible", None)
    assert "CPF" in run.entities
    assert run.started_at.tzinfo is not None
    again = type(result).model_validate_json(result.model_dump_json())
    assert again.run == run


def test_a_reader_that_read_nothing_has_no_version_in_the_run(scanned_doc):
    """A versão de um leitor caro nunca chamado não é pedida: pode custar uma consulta."""

    class _NoVersion(FakeVLM):
        @property
        def output_version(self):
            raise AssertionError("versão pedida sem leitura")

    result = process(scanned_doc, policy="all_cheap", cheap=[FakeOCR()], strong=_NoVersion())
    assert result.run is not None
    assert result.run.versions == {"fake-ocr": "v1"}
    assert result.run.strong == "fake-vlm"


def test_a_result_saved_before_the_run_record_still_loads(scanned_doc):
    """O JSON de uma versão sem `run` valida, com `run` vazio."""
    result = process(scanned_doc, policy="all_cheap", cheap=[FakeOCR()])
    old = result.model_dump(mode="json", exclude={"run"})
    assert type(result).model_validate(old).run is None


class TestFakeOCRContract(ReaderContract):
    """A suíte pública tem de passar no leitor de exemplo."""

    @pytest.fixture
    def reader(self):
        return FakeOCR()


# --- Custo: o que a biblioteca promete não gastar -----------------------------


def test_baseline_policies_never_pay_for_the_cheap_pass(scanned_doc):
    """`all_strong` descarta o texto barato, logo não pode mandar rodar OCR.

    Antes, a passagem barata era ansiosa: num auto de mil páginas isso era
    renderização mais Tesseract em TODAS elas, guardados num dict que a política
    jogava fora. Uma biblioteca sobre orçamento de leitura não pode gastar
    leitura que ninguém pediu.
    """
    ocr, vlm = FakeOCR(), FakeVLM()
    process(scanned_doc, policy="all_strong", cheap=[ocr], strong=vlm)
    assert ocr.calls == 0
    assert vlm.calls == 5


def test_escalated_page_is_rendered_once(monkeypatch, scanned_doc):
    """Uma página escalada era renderizada duas vezes: na passagem barata e na cara."""
    from docaudit import pdf as pdf_mod

    renders: list[int] = []
    real = pdf_mod.pixels_of

    def counting(pdf, index, **kw):
        renders.append(index)
        return real(pdf, index, **kw)

    monkeypatch.setattr(pdf_mod, "pixels_of", counting)
    process(scanned_doc, policy="all_strong", cheap=[FakeOCR()], strong=FakeVLM())
    assert sorted(renders) == [0, 1, 2, 3, 4]
    assert len(renders) == len(set(renders)), "nenhuma página renderizada duas vezes"


def test_an_escalated_page_keeps_its_render_across_the_stages(monkeypatch):
    """A leitura barata, a releitura e a leitura cara de uma página usam a mesma renderização."""
    from docaudit import pdf as pdf_mod

    renders: list[tuple[int, bool]] = []
    real = pdf_mod.pixels_of

    def counting(pdf, index, **kw):
        renders.append((index, kw.get("grayscale", True)))
        return real(pdf, index, **kw)

    monkeypatch.setattr(pdf_mod, "pixels_of", counting)
    cheap = _Says("cheap", {0: "CPF 529.982.247-26", 1: "limpo"})
    other = _Says("other", {0: "CPF 529.982.247-27"})
    doc = make_pdf(EMPTY_PAGE, EMPTY_PAGE)
    result = process(doc, policy="evidence", cheap=[cheap], confirm=other, strong=FakeVLM())
    assert result.decisions[0].tier is Tier.STRONG
    assert sorted(renders) == [(0, False), (0, True), (1, True)], (
        "a página escalada: cinza uma vez para os três leitores de cinza, RGB uma vez para o caro"
    )


def test_a_page_that_cannot_escalate_releases_its_render_during_the_cheap_stage():
    """Só a página com por onde escalar guarda a renderização; a memória não cresce com o auto."""
    import gc
    import weakref

    seen: dict[int, weakref.ref] = {}
    alive: dict[str, dict[int, bool]] = {}

    def snapshot(moment: str) -> None:
        gc.collect()
        alive[moment] = {i: ref() is not None for i, ref in seen.items()}

    class Recording(_Says):
        def read(self, view):
            if view.page.index == 2:
                snapshot("cheap")
            seen[view.page.index] = weakref.ref(view)
            return super().read(view)

    class Probe(FakeVLM):
        def read(self, view):
            snapshot("strong")
            return super().read(view)

    cheap = Recording("cheap", {0: "limpo", 1: "CPF 529.982.247-26", 2: "limpo"})
    doc = make_pdf(EMPTY_PAGE, EMPTY_PAGE, EMPTY_PAGE)
    result = process(doc, policy="evidence", cheap=[cheap], strong=Probe())
    assert [d.tier for d in result.decisions] == [Tier.CHEAP, Tier.STRONG, Tier.CHEAP]
    assert alive["cheap"] == {0: False, 1: True}, "a página limpa solta a renderização na hora"
    assert alive["strong"] == {0: False, 1: True, 2: False}


def test_a_hosted_strong_reader_reads_pages_in_parallel_with_the_same_result(scanned_doc):
    """Um leitor fora da máquina espera a rede: as páginas vão em paralelo, na mesma ordem."""
    alone = process(
        scanned_doc,
        policy="all_strong",
        cheap=[FakeOCR()],
        strong=ExternalVLM(),
        allow_external=True,
    )
    together = process(
        scanned_doc,
        policy="all_strong",
        cheap=[FakeOCR()],
        strong=ExternalVLM(),
        allow_external=True,
        workers=3,
    )
    assert [c.id for c in together.chunks] == [c.id for c in alone.chunks]
    assert [d.steps for d in together.decisions] == [d.steps for d in alone.decisions]
    assert together.spent.pages_strong == 5


def test_document_is_opened_once(monkeypatch, scanned_doc):
    """Cada função pública de pdf.py abria o documento de novo: ~3N aberturas."""
    from docaudit import pdf as pdf_mod

    opens = []
    real = pdf_mod._open

    def counting(document):
        opens.append(1)
        return real(document)

    monkeypatch.setattr(pdf_mod, "_open", counting)
    process(scanned_doc, policy="all_strong", cheap=[FakeOCR()], strong=FakeVLM())
    assert len(opens) == 1


def test_output_version_reaches_the_cache_key(tmp_path):
    """Dois leitores de mesmo nome e versões diferentes não partilham entrada."""
    from docaudit.cache import call_key

    cache = ModelCallCache(tmp_path / "c.sqlite")
    doc = make_pdf(EMPTY_PAGE)
    result = process(doc, policy="all_strong", cheap=[FakeOCR()], strong=FakeVLM(), cache=cache)
    page_dpi = load_pages(doc)[0].dimensions.dpi
    assert cache.get(call_key(result.doc_id, 0, page_dpi, "fake-vlm", "v1")) is not None
    assert cache.get(call_key(result.doc_id, 0, page_dpi, "fake-vlm", "v2")) is None
    cache.close()


def test_unknown_backend_name_fails_at_resolution_not_mid_read(monkeypatch, scanned_doc):
    """Um entry point mal registrado tem de falhar nomeando o contrato."""
    from docaudit import registry

    class NotABackend:
        pass

    class _EntryPoint:
        name = "quebrado"

        def load(self):
            return NotABackend

    monkeypatch.setattr(registry, "entry_points", lambda group: [_EntryPoint()])
    with pytest.raises(TypeError, match="não satisfaz o contrato Reader"):
        process(scanned_doc, policy="all_cheap", cheap=["quebrado"])


def test_a_reader_class_in_place_of_an_instance_fails_before_any_read(scanned_doc):
    """`strong=FakeVLM` sem os parênteses falharia só depois de pagar o tier barato."""
    # A classe no lugar da instância é o erro que o teste exercita, e o pyright o pega antes.
    strong = FakeVLM
    with pytest.raises(TypeError, match="passe uma instância, não a classe"):
        process(scanned_doc, policy="all_strong", cheap=["text_layer"], strong=strong)  # pyright: ignore[reportArgumentType]


# --- O que sai da máquina só sai com autorização -----------------------------


class ExternalVLM(FakeVLM):
    name = "vlm-externo"
    external = True


class ExternalReader(FakeOCR):
    name = "ocr-externo"
    external = True


def test_external_vlm_is_refused_by_default(scanned_doc):
    with pytest.raises(ExternalBackendError, match="vlm-externo"):
        process(scanned_doc, policy="all_strong", cheap=[FakeOCR()], strong=ExternalVLM())


def test_external_cheap_reader_is_refused_too(scanned_doc):
    """O portão vale para a cascata barata, não só para o tier caro."""
    with pytest.raises(ExternalBackendError, match="ocr-externo"):
        process(scanned_doc, policy="all_cheap", cheap=[ExternalReader()])


def test_external_is_allowed_with_explicit_consent(scanned_doc):
    vlm = ExternalVLM()
    result = process(
        scanned_doc, policy="all_strong", cheap=[FakeOCR()], strong=vlm, allow_external=True
    )
    assert vlm.calls == 5
    assert result.spent.pages_strong == 5.0


def test_refusal_happens_before_the_document_is_opened(monkeypatch, scanned_doc):
    """Um erro que só aparece na página 300 é pior que inútil."""
    from docaudit import pdf as pdf_mod

    def never_open(_document):
        raise AssertionError("o documento não deveria ter sido aberto")

    monkeypatch.setattr(pdf_mod, "_open", never_open)
    with pytest.raises(ExternalBackendError):
        process(scanned_doc, policy="all_cheap", cheap=[ExternalReader()])


def test_default_arguments_work():
    """`process(doc)` sem mais nada tem de funcionar.

    O padrão de `policy` era `signal_router`, que levanta `NotImplementedError`:
    a assinatura anunciava um padrão que não funcionava.
    """
    result = process(make_pdf(TEXT_CENTRAL))
    assert result.chunks
    assert {c.source for c in result.chunks} == {"text_layer"}
    assert result.spent.pages_strong == 0.0


# --- Paralelismo -------------------------------------------------------------


def test_parallel_gives_the_same_chunks_in_the_same_order():
    """`workers` é só velocidade: a saída tem de ser idêntica, ids e ordem."""
    doc = make_pdf(*[TEXT_CENTRAL] * 12)
    um = process(doc, cheap=["text_layer"], workers=1)
    oito = process(doc, cheap=["text_layer"], workers=8)
    assert [c.id for c in um.chunks] == [c.id for c in oito.chunks]
    assert [c.page for c in um.chunks] == [c.page for c in oito.chunks]


def test_every_page_is_read_exactly_once_in_parallel():
    doc = make_pdf(*[EMPTY_PAGE] * 9)
    ocr = FakeOCR()
    result = process(doc, cheap=[ocr], workers=4)
    assert ocr.calls == 9
    assert sorted(c.page for c in result.chunks) == list(range(9))


def test_workers_one_creates_no_pool():
    """O padrão não paga nada: sem pool e sem thread."""
    doc = make_pdf(*[EMPTY_PAGE] * 3)
    ocr = FakeOCR()
    assert process(doc, cheap=[ocr], workers=1).spent.pages_cheap == 3.0
    assert ocr.calls == 3


# --- Seleção de páginas e contabilidade de cache ------------------------------


def test_pages_restricts_what_is_read():
    """A etapa de zoom do padrão just-in-time: ler duas páginas, não o auto."""
    doc = make_pdf(*[EMPTY_PAGE] * 10)
    ocr = FakeOCR()
    result = process(doc, cheap=[ocr], pages={2, 7})
    assert ocr.calls == 2
    assert result.spent.pages_total == 2.0
    assert sorted(c.page for c in result.chunks) == [2, 7]


def test_unselected_pages_are_not_even_classified(monkeypatch):
    """Classificar mil páginas para ler duas é o custo que a triagem evita."""
    from docaudit import pdf as pdf_mod

    seen: list[int] = []
    real = pdf_mod._substrate_of

    def counting(page, **kw):
        seen.append(1)
        return real(page, **kw)

    monkeypatch.setattr(pdf_mod, "_substrate_of", counting)
    process(make_pdf(*[EMPTY_PAGE] * 10), cheap=[FakeOCR()], pages={3})
    assert len(seen) == 1


def test_spent_separates_cache_hits_from_real_calls(scanned_doc, tmp_path):
    """Uma execução servida pelo cache não pode reportar o mesmo gasto de uma real."""
    cache = ModelCallCache(tmp_path / "c.sqlite")
    kwargs = {"policy": "all_strong", "cheap": [FakeOCR()], "cache": cache}

    vlm = FakeVLM()
    first_page = process(scanned_doc, strong=vlm, **kwargs)
    assert vlm.calls == 5
    assert first_page.spent.pages_strong_cached == 0.0

    segunda = process(scanned_doc, strong=FakeVLM(), **kwargs)
    assert segunda.spent.pages_strong == 5.0
    assert segunda.spent.pages_strong_cached == 5.0, "tudo do cache, nenhum modelo tocado"
    cache.close()


def test_parallel_reading_is_stable_over_many_pages():
    """Exercita o laço paralelo com páginas suficientes para expor corrida.

    O pdfium não é seguro para uso concorrente, e `PdfPage` tem finalizador: um
    objeto coletado noutra thread fecharia a página fora do lock. Com poucas
    páginas o laço não interleava o bastante para o problema aparecer.
    """
    doc = make_pdf(*[TEXT_CENTRAL] * 60)
    serial = process(doc, cheap=["text_layer"], workers=1)
    for _ in range(3):
        parallel = process(doc, cheap=["text_layer"], workers=8)
        assert [c.id for c in parallel.chunks] == [c.id for c in serial.chunks]
        assert parallel.spent.pages_total == 60.0


# --- Política que decide sobre a leitura barata --------------------------------


def test_the_hidden_layer_of_a_searchable_scan_is_not_a_read_by_default():
    """A camada que um OCR desconhecido deixou não é leitura: o leitor de pixels lê a página."""
    ocr = FakeOCR()
    result = process(make_scanned_pdf(["EDITAL DE CONVOCACAO"]), cheap=["text_layer", ocr])
    assert ocr.calls == 1
    assert [c.source for c in result.chunks] == ["fake-ocr"]


def test_the_hidden_layer_is_read_as_is_when_trusted():
    ocr = FakeOCR()
    result = process(
        make_scanned_pdf(["EDITAL DE CONVOCACAO"]), cheap=["text_layer", ocr], trust_layer="always"
    )
    assert ocr.calls == 0
    assert [c.text for c in result.chunks] == ["EDITAL DE CONVOCACAO"]


def test_the_hidden_layer_is_the_first_family_of_the_reread():
    """A camada que confere no mesmo lugar conserta a linha; a que repete o inválido o confirma."""
    vlm = FakeVLM()
    fixed = process(
        make_scanned_pdf(["CPF 529.982.247-25"]),
        policy="evidence",
        cheap=["text_layer", _Says("cheap", {0: "CPF 529.982.247-26"})],
        strong=vlm,
    )
    (decision,) = fixed.decisions
    assert decision.tier is Tier.CHEAP
    assert decision.reason == "corrigido por text_layer"
    assert [c.text for c in fixed.chunks] == ["CPF 529.982.247-25"]
    assert vlm.calls == 0
    assert fixed.spent.pages_confirmed_fixed == 1

    same = process(
        make_scanned_pdf(["CPF 529.982.247-26"]),
        policy="evidence",
        cheap=["text_layer", _Says("cheap", {0: "CPF 529.982.247-26"})],
        strong=vlm,
    )
    assert same.decisions[0].reason == "erro do documento: text_layer leu o mesmo"
    assert vlm.calls == 0


def test_a_layer_tesseract_wrote_does_not_confirm_what_tesseract_read():
    """A camada com `GlyphLessFont` é do Tesseract: não é outra família para o Tesseract."""
    doc = make_scanned_pdf(["CPF 529.982.247-26"], font="GlyphLessFont")
    assert load_pages(doc)[0].hidden_fonts == ("GlyphLessFont",)
    same = process(
        doc, policy="evidence", cheap=["text_layer", _Says("tesseract", {0: "CPF 529.982.247-26"})]
    )
    (decision,) = same.decisions
    assert not decision.reason.startswith("erro do documento")
    assert any("mesmo motor" in s for s in decision.steps)
    (cpf,) = same.entities
    assert cpf.printed is None

    other = process(
        doc, policy="evidence", cheap=["text_layer", _Says("cheap", {0: "CPF 529.982.247-26"})]
    )
    assert other.decisions[0].reason == "erro do documento: text_layer leu o mesmo"
    assert other.entities[0].printed == "text_layer"


def test_a_layer_tesseract_wrote_does_not_fix_what_tesseract_read_but_its_id_still_enters():
    """Sem releitura pela camada, a página escala; o id que confere na camada entra depois."""
    doc = make_scanned_pdf(["CPF 529.982.247-25"], font="GlyphLessFont")
    result = process(
        doc, policy="evidence", cheap=["text_layer", _Says("tesseract", {0: "CPF 529.982.247-26"})]
    )
    (decision,) = result.decisions
    assert decision.tier is Tier.STRONG, "a camada do mesmo motor não conserta"
    assert ("CPF 529.982.247-25", "text_layer") in [(c.text, c.source) for c in result.chunks]


def test_evidence_reads_every_page_cheap_then_escalates_only_the_proven_failures():
    failing_cpf = "BT /F1 24 Tf 100 400 Td (CPF 529.982.247-26) Tj ET"
    doc = make_pdf(TEXT_CENTRAL, failing_cpf, EMPTY_PAGE)
    ocr, vlm = FakeOCR(), FakeVLM()
    result = process(doc, policy="evidence", cheap=["text_layer", ocr], strong=vlm)

    assert ocr.calls == 1, "só a página sem texto vai ao OCR barato"
    assert vlm.calls == 1, "o CPF quebrado está em texto composto: erro do documento"
    assert [d.tier for d in result.decisions] == [Tier.CHEAP, Tier.CHEAP, Tier.STRONG]
    assert {c.page: c.source for c in result.chunks} == {
        0: "text_layer",
        1: "text_layer",
        2: "fake-vlm",
    }
    assert result.spent.pages_cheap == 3.0, "toda página paga a leitura barata"
    assert result.spent.pages_strong == 1.0


def test_evidence_escalates_a_misread_id_on_a_searchable_scan():
    """A camada de OCR de origem leu um CPF errado: a página merece releitura."""
    vlm = FakeVLM(text="CPF 529.982.247-25")
    result = process(
        make_scanned_pdf(["CPF 529.982.247-26"]),
        policy="evidence",
        cheap=["text_layer"],
        strong=vlm,
        trust_layer="always",
    )
    assert vlm.calls == 1
    assert "falha a verificação" in result.decisions[0].reason
    assert [c.source for c in result.chunks] == ["fake-vlm"]


def test_a_region_reader_replaces_only_what_it_read():
    """O leitor caro por região descarta a margem; a linha barata de fora dela fica."""
    body = BBox(x0=0.0, y0=0.5, x1=1.0, y1=1.0)
    vlm = FakeVLM(box=body)
    result = process(
        make_scanned_pdf(["CPF 529.982.247-26"]),
        policy="evidence",
        cheap=["text_layer"],
        strong=vlm,
        trust_layer="always",
    )
    assert vlm.calls == 1
    assert [c.source for c in result.chunks] == ["fake-vlm", "text_layer"]
    assert result.chunks[1].reading_order is None


def test_a_marked_hyphen_and_a_symbol_bullet_do_not_route_the_page():
    """Nenhum dos dois é decodificação quebrada: a página fica no tier barato."""
    doc = make_pdf(
        "BT /F1 12 Tf 100 400 Td (x Responsavel pela im-) Tj 0 -14 Td (plantacao) Tj ET",
        to_unicode={"x": "\uf0b7"},
    )
    result = process(doc, policy="evidence", cheap=["text_layer"])
    assert result.decisions[0].tier is Tier.CHEAP
    (chunk,) = result.chunks
    assert chunk.text == "\u2022 Responsavel pela im-plantacao"
    assert chunk.line_break_hyphens == (21,)


def test_garbled_lines_outside_the_strong_boxes_are_dropped():
    """Escalada por texto mal decodificado, a página não devolve o lixo fora do que o caro leu."""
    doc = make_pdf(
        "BT /F1 12 Tf 100 700 Td (xxxx xxx) Tj ET "
        "BT /F1 12 Tf 100 150 Td (linha limpa no pe da folha) Tj ET "
        "BT /F1 12 Tf 100 100 Td (xxx xxxx) Tj ET",
        to_unicode={"x": "\ufffd"},
    )
    top = BBox(x0=0.0, y0=0.0, x1=1.0, y1=0.5)
    result = process(doc, policy="evidence", cheap=["text_layer"], strong=FakeVLM(box=top))
    assert result.decisions[0].tier is Tier.STRONG
    assert [(c.source, c.text) for c in result.chunks] == [
        ("fake-vlm", "vlm pagina 0"),
        ("text_layer", "linha limpa no pe da folha"),
    ]
    assert any("mal decodificada" in step for step in result.decisions[0].steps)


def test_a_path_given_as_str_is_read_like_a_path(tmp_path):
    path = tmp_path / "doc.pdf"
    path.write_bytes(make_pdf(TEXT_CENTRAL))
    assert load_pages(str(path)) == load_pages(path)


def test_evidence_without_a_vlm_keeps_the_cheap_read():
    doc = make_scanned_pdf(["CPF 529.982.247-26"])
    result = process(doc, policy="evidence", cheap=["text_layer"], trust_layer="always")
    assert [c.source for c in result.chunks] == ["text_layer"]
    assert result.decisions[0].tier is Tier.STRONG, (
        "a decisão fica registrada mesmo sem quem a execute"
    )


# --- A forma da saída ---------------------------------------------------------


def test_result_carries_the_pages_and_the_time_per_tier():
    """Quem recebe o Result não precisa reclassificar o PDF nem cronometrar nada."""
    doc = make_pdf(TEXT_CENTRAL, EMPTY_PAGE)
    result = process(doc, policy="all_strong", cheap=[FakeOCR()], strong=FakeVLM(), pages={1})
    assert [p.index for p in result.pages] == [1]
    assert result.pages[0].substrate_evidence["chars"] == 0.0
    assert result.spent.seconds_strong > 0.0
    assert result.spent.seconds_cheap < result.spent.seconds_strong, "nada foi lido no barato"
    assert result.spent.seconds >= result.spent.seconds_strong


def test_chunk_ids_do_not_depend_on_rendering_or_cache(tmp_path):
    """O mesmo documento, lido com e sem cache, dá os mesmos ids: nenhum pixel entra neles."""
    doc = make_pdf(TEXT_CENTRAL, EMPTY_PAGE)
    cache = ModelCallCache(tmp_path / "c.sqlite")
    first = process(doc, cheap=["text_layer", FakeOCR()], cache=cache)
    second = process(doc, cheap=["text_layer", FakeOCR()], cache=cache)
    assert [c.id for c in first.chunks] == [c.id for c in second.chunks]
    chunk = next(c for c in first.chunks if c.page == 1)
    page = first.pages[1]
    assert chunk.id == Chunk.make_id(Chunk.key_of(page), chunk.bbox, "fake-ocr", chunk.text, page=1)
    cache.close()


def test_a_page_the_expensive_reader_fails_keeps_its_cheap_read_and_is_counted():
    """Um servidor que rejeita uma página em cinquenta não pode derrubar o auto inteiro."""

    class FlakyVLM(FakeVLM):
        def read(self, view):
            if view.page.index == 1:
                raise RuntimeError("llama-server respondeu 500: Failed to parse input")
            return super().read(view)

    doc = make_pdf(TEXT_CENTRAL, EMPTY_PAGE, TEXT_CENTRAL)
    with pytest.warns(RuntimeWarning, match="página 1"):
        result = process(doc, policy="all_strong", cheap=[FakeOCR()], strong=FlakyVLM())
    assert result.spent.pages_strong == 2.0
    assert result.spent.pages_strong_failed == 1.0
    assert {c.page for c in result.chunks} == {0, 2}, "sem leitura barata, a página fica vazia"

    with pytest.warns(RuntimeWarning):
        kept = process(doc, policy="evidence", cheap=[FakeOCR()], strong=FlakyVLM())
    assert {c.source for c in kept.chunks if c.page == 1} == {"fake-ocr"}, "a barata fica"

    class Absent(FakeVLM):
        def read(self, view):
            raise ConnectionError("sem llama-server")

    with pytest.raises(ConnectionError):
        process(doc, policy="all_strong", cheap=[FakeOCR()], strong=Absent())


def test_exports_keep_page_order_and_provenance():
    doc = make_pdf(TEXT_CENTRAL, EMPTY_PAGE)
    result = process(doc, cheap=["text_layer", FakeOCR()])
    md = result.to_markdown()
    assert md.index("página 0 · text_layer") < md.index("página 1 · fake-ocr")
    assert "EDITAL DE CITACAO" in md

    assert list(result.by_page()) == [0, 1]
    assert Chunk.model_validate_json(result.chunks[0].model_dump_json()) == result.chunks[0]


# ── Rasters que a camada de texto não leu ─────────────────────────────────────


def test_a_scan_with_a_stamped_footer_has_its_body_read_as_a_region(tmp_path):
    """O rodapé vem da camada de texto; o corpo, do leitor seguinte, antes dele e sem repeti-lo."""
    doc = make_scanned_pdf(["Num. 41560374 - Pag. 2"], render_mode=0, text_y=30)
    ocr = FakeOCR()
    cache = ModelCallCache(tmp_path / "c.sqlite")
    result = process(doc, cheap=["text_layer", ocr], cache=cache)
    assert [c.source for c in result.chunks] == ["fake-ocr", "text_layer"]
    body, footer = result.chunks
    assert body.text == "ocr pagina 0"
    assert (body.region, footer.region) == (0, None), "o corpo diz de qual raster veio"
    assert (body.reading_order, footer.reading_order) == (0, 1), "o corpo antes do rodapé"
    assert result.spent.regions_cheap == 1.0
    assert ocr.calls == 1

    again = process(doc, cheap=["text_layer", ocr], cache=cache)
    assert [c.text for c in again.chunks] == [c.text for c in result.chunks]
    assert ocr.calls == 1, "a região vem do cache"
    cache.close()


def test_a_region_line_centred_on_a_text_layer_line_is_dropped():
    """O OCR do rodapé carimbado seria o rodapé duas vezes.

    O dublê lê uma linha de 0,1 a 0,9 da largura, centrada em 0,15 da altura;
    a linha da camada passa por esse centro.
    """
    stamp = "Num. 41560374 - Pag. 2 - assinado digitalmente por fulano de tal da silva"
    doc = make_scanned_pdf([stamp], render_mode=0, text_y=712)
    result = process(doc, cheap=["text_layer", FakeOCR()])
    assert [c.source for c in result.chunks] == ["text_layer"]


def test_a_layer_read_on_a_view_already_rendered_leaves_the_rasters_to_the_next_reader(tmp_path):
    """Os pixels que outra etapa pediu não são os que a camada pediu; o cache guarda o do leitor."""
    doc = make_scanned_pdf(["Num. 41560374 - Pag. 2"], render_mode=0, text_y=30)
    cache = ModelCallCache(tmp_path / "c.sqlite")
    with opened(doc) as pdf:
        (page,) = pages_of(pdf, "t")
        rendered = PageView(pdf, page)
        rendered.pixels()
        live = _read_cascade(rendered, [TextLayerReader(), FakeOCR()], cache).chunks
        cached = _read_cascade(PageView(pdf, page), [TextLayerReader(), FakeOCR()], cache).chunks
        assert _read_cached(rendered, FakeOCR(), None)[2], "o leitor de pixels pediu os pixels"
    cache.close()
    assert "ocr pagina 0" in [c.text for c in live]
    assert "ocr pagina 0" in [c.text for c in cached]


def test_a_diagonal_watermark_does_not_hide_the_scan_under_it():
    """A caixa da marca d'água em diagonal cobre quase a folha, mas a marca não leu o corpo."""
    doc = make_scanned_pdf(slanted="COPIA - DOCUMENTO DIGITAL")
    result = process(doc, cheap=["text_layer", FakeOCR()])
    (watermark,) = (c for c in result.chunks if c.source == "text_layer")
    box = watermark.bbox
    assert (box.x0 < 0.5 < box.x1, box.y0 < 0.15 < box.y1) == (True, True), "cobre a linha do OCR"
    assert "ocr pagina 0" in [c.text for c in result.chunks]


def test_a_typeset_page_without_rasters_never_reaches_the_ocr():
    ocr = FakeOCR()
    result = process(make_pdf(TEXT_CENTRAL), cheap=["text_layer", ocr])
    assert ocr.calls == 0
    assert result.spent.regions_cheap == 0.0


def test_a_layer_in_a_font_without_unicode_map_goes_to_the_pixel_reader():
    ocr = FakeOCR()
    result = process(make_pdf(TEXT_CENTRAL, to_unicode={"E": "\x05"}), cheap=["text_layer", ocr])
    assert ocr.calls == 1
    assert {c.source for c in result.chunks} == {ocr.name}


def test_a_line_inside_two_overlapping_unread_regions_comes_back_once():
    """A fonte sem mapa por cima da digitalização: duas regiões sem leitura, uma linha."""
    doc = make_scanned_pdf(["fls. 1"], render_mode=0, text_y=780)
    with opened(doc) as pdf:
        (page,) = pages_of(pdf, "t")
        inner = BBox(x0=0.05, y0=0.05, x1=0.95, y1=0.3)
        view = PageView(pdf, page.model_copy(update={"unread": (*page.unread, inner)}))
        chunks = _read_cascade(view, [TextLayerReader(), FakeOCR()], None).chunks
    assert [c.text for c in chunks].count("ocr pagina 0") == 1


class _ReadsFigure:
    """Leitor de pixels que devolve uma linha centrada no raster de uma página composta."""

    name = "fake-figure"
    external = False
    output_version = "v1"

    def read(self, view):
        view.image()
        page = view.page
        bbox = BBox(x0=0.2, y0=0.44, x1=0.8, y1=0.47)
        return [Chunk.make(page, bbox, self.name, "legenda na figura", reading_order=0)]


class _SeesTheCrop:
    """Um leitor de pixels que anota o tamanho do que viu e lê uma linha no meio dele."""

    name = "sees-the-crop"
    output_version = "1"
    external = False

    def __init__(self) -> None:
        self.seen: list[tuple[int, int]] = []

    def read(self, view):
        view.image()
        dims = view.page.dimensions
        self.seen.append((dims.width_px, dims.height_px))
        # Duas linhas, a um quarto e a três quartos da largura do que viu: num
        # recorte de um raster só, as duas caem nele; num recorte de dois
        # rasters vizinhos, uma em cada.
        return [
            Chunk.make(
                view.page,
                BBox(x0=x, y0=0.45, x1=x + 0.1, y1=0.55),
                self.name,
                text,
                reading_order=n,
            )
            for n, (x, text) in enumerate([(0.2, "um"), (0.7, "dois")])
        ]


def test_the_raster_goes_to_the_pixel_reader_as_a_crop_with_its_margin():
    """O leitor vê o recorte do raster com a folga, não a folha; a linha volta ao raster."""
    reader = _SeesTheCrop()
    doc = make_scanned_pdf(["acima"], render_mode=0, raster_box=(0.3, 0.3, 0.7, 0.5), text_y=780)
    result = process(doc, policy="all_cheap", cheap=["text_layer", reader])
    page = result.pages[0]
    (raster,) = page.unread
    x0, y0, x1, y1 = raster.padded(RASTER_MARGIN).to_pixels(
        page.dimensions.width_px, page.dimensions.height_px
    )
    assert reader.seen == [(x1 - x0, y1 - y0)], "o recorte com a folga, não a folha"
    assert [c.text for c in result.chunks if c.region == 0] == ["um", "dois"]


def test_a_reader_sees_which_rasters_its_crop_reads_and_can_decline_a_small_one():
    """A região diz que imagem da página ela lê: o leitor recusa o logotipo e a página fica
    com a camada, numa chamada só."""
    from docaudit.pdf import RegionView

    class _SkipsSmall(_SeesTheCrop):
        def __init__(self) -> None:
            super().__init__()
            self.rasters: list[tuple[BBox, ...]] = []

        def read(self, view):
            if isinstance(view, RegionView):
                self.rasters.append(view.rasters)
                if max(r.area for r in view.rasters) < 0.15:
                    return []
            return super().read(view)

    reader = _SkipsSmall()
    doc = make_scanned_pdf(["acima"], render_mode=0, raster_box=(0.1, 0.4, 0.3, 0.5), text_y=780)
    result = process(doc, policy="all_cheap", cheap=["text_layer", reader])
    ((raster,),) = reader.rasters
    assert raster == result.pages[0].unread[0], "a imagem da página, na caixa da página"
    assert [c.source for c in result.chunks] == ["text_layer"]
    assert reader.seen == [], "o recorte recusado não é lido"


def test_two_rasters_close_together_are_one_crop_and_each_keeps_its_lines():
    """Dois logotipos vizinhos: um recorte só para o leitor, e cada linha volta ao seu raster."""
    reader = _SeesTheCrop()
    doc = make_scanned_pdf(
        ["acima"],
        render_mode=0,
        raster_box=(0.55, 0.3, 0.75, 0.5),
        extra_raster_boxes=[(0.25, 0.3, 0.45, 0.5)],
        text_y=780,
    )
    result = process(doc, policy="all_cheap", cheap=["text_layer", reader])
    assert len(result.pages[0].unread) == 2
    assert len(reader.seen) == 1, "as folgas se tocam: um recorte"
    assert sorted(c.region for c in result.chunks if c.region is not None) == [0, 1]


def _stamped(*lines: str) -> str:
    """Um content stream com linhas de texto à vista, uma por argumento, como a tarja do e-SAJ."""
    ops = " ".join(
        f"BT /F1 9 Tf 40 {800 - 14 * n} Td ({line}) Tj ET" for n, line in enumerate(lines)
    )
    return ops


def _strip(process_number: str, code: str, *, signer: str = "FULANO DE TAL") -> tuple[str, str]:
    """As duas linhas da tarja de uma peça protocolada, sem acento como a fonte do teste."""
    return (
        f"Este documento e copia do original, assinado digitalmente por {signer}, "
        "protocolado em 23/05/2020 as 15:19 , sob o numero WJMJ20406814970 .",
        "Para conferir o original, acesse o site https://esaj.tjsp.jus.br/pastadigital/pg/"
        f"abrirConferenciaDocumento.do, informe o processo {process_number} e codigo {code}.",
    )


_OWN = "9000705-10.2024.8.26.0354"
_ESAJ = ["e-saj"]
_ESAJ_FORMATS = (ESAJ_STAMP,)


def test_a_gazette_page_carries_its_edition_and_a_cited_gazette_does_not():
    """O cabeçalho de diário dá a edição, a data e a página; a citação no corpo não é cabeçalho."""
    doc = make_pdf(
        _stamped(
            "Disponibilizacao: quinta-feira, 17 de agosto de 2017 Diario da Justica Eletronico - "
            "Caderno Editais e Leiloes Sao Paulo, Ano X - Edicao 2412 138",
            "EDITAL DE CONVOCACAO DE CREDORES",
        ),
        _stamped(
            "Segunda-feira",
            "Ano:4 Edicao:",
            "16 de junho de 2014 Diario Oficial",
            "957 Prefeitura Municipal de Exemplo",
        ),
        _stamped("2 - Ano I - No 137 PREFEITURA MUNICIPAL DE EXEMPLO", "DECRETO"),
        _stamped(
            "publicado no Diario da Justica Eletronico de 19/07/2017, conforme o Ano 4 - No 722"
        ),
        _stamped(
            "Disponibilizacao: segunda-feira, 31 de fevereiro de 2017 Diario da Justica "
            "Eletronico - Caderno Editais Sao Paulo, Ano X - Edicao 1 2"
        ),
    )
    pages = process(
        doc, policy="all_cheap", cheap=["text_layer"], gazettes=list(GAZETTE_FORMATS)
    ).pages
    dje, inner, numbered, cited, impossible = (p.gazette for p in pages)
    assert dje is not None
    assert (dje.format, dje.edition, dje.published, dje.volume, dje.section, dje.page) == (
        "dje-sp",
        "2412",
        date(2017, 8, 17),
        "X",
        "Editais e Leiloes",
        138,
    )
    assert inner is not None
    assert (inner.format, inner.edition, inner.published) == (
        "municipal-ano-edicao",
        "957",
        date(2014, 6, 16),
    )
    assert numbered is not None
    assert (numbered.format, numbered.edition, numbered.volume, numbered.page) == (
        "municipal-ano-numero",
        "137",
        "I",
        2,
    )
    assert cited is None, "a citação do diário no meio da linha não é cabeçalho"
    assert impossible is None, "a data que não existe não é cabeçalho"
    assert (
        process(doc, policy="all_cheap", cheap=["text_layer"], gazettes=[]).pages[0].gazette is None
    )


def test_the_occurrences_of_a_value_link_the_stamp_and_the_body():
    """O número do processo da tarja e o do corpo são o mesmo valor; outro processo não é."""
    doc = make_pdf(
        _stamped(f"Processo {_OWN} e apenso 9166825-29.2024.8.26.0100", *_strip(_OWN, "AbCd1234")),
        _stamped("Segunda pagina", *_strip(_OWN, "AbCd1234")),
    )
    result = process(doc, policy="all_cheap", cheap=["text_layer"])
    own = [e for e in result.entities if e.kind == "CNJ" and e.value == _OWN]
    assert len(own) == 3, "o corpo e a tarja da primeira página, e a tarja da segunda"
    others = result.occurrences(own[0])
    assert [e.id for e in others] == [e.id for e in own[1:]]
    assert {e.page for e in others} == {0, 1}
    assert len({e.id for e in result.entities}) == len(result.entities)
    reloaded = type(result).model_validate_json(result.model_dump_json())
    assert [e.id for e in reloaded.entities] == [e.id for e in result.entities]


def test_the_evidence_of_a_value_lists_the_stamp_the_body_and_a_near_miss():
    """A tarja vem do texto composto e o corpo, de um leitor: o mesmo valor concorda."""
    doc = make_scanned_pdf(list(_strip(_OWN, "AbCd1234")), render_mode=0, text_y=100)
    near = _OWN[:-1] + ("1" if _OWN[-1] != "1" else "2")
    body = _Says("body", {0: f"Processo {_OWN} e apenso {near}"})
    result = process(doc, policy="all_cheap", cheap=["text_layer", body], stamps=_ESAJ)
    assert result.pages[0].stamp is not None
    sources = {c.id: c.source for c in result.chunks}
    read = {e.value: e for e in result.entities if sources[e.chunk_ids[0]] == "body"}
    kinds = [(v.kind, v.agrees, v.source) for v in result.evidence(read[_OWN])]
    assert ("check", True, "CNJ") in kinds
    assert ("same_page", True, "text_layer") in kinds
    assert ("composed_text", True, "text_layer") not in kinds, "o corpo veio de um leitor"
    wrong = result.evidence(read[near])
    assert [(v.kind, v.agrees, v.value) for v in wrong if v.kind == "near_miss"] == [
        ("near_miss", False, _OWN)
    ]
    stamp = next(e for e in result.entities if sources[e.chunk_ids[0]] == "text_layer")
    assert ("composed_text", True, "text_layer") in [
        (v.kind, v.agrees, v.source) for v in result.evidence(stamp)
    ]


def test_a_failed_value_points_to_the_confirmed_value_a_few_characters_away_on_another_page():
    """O número que falha numa página aponta o número que confere, quase igual, nas outras."""
    near = _OWN[:-1] + ("1" if _OWN[-1] != "1" else "2")
    far = "1000000-00.2024.8.26.0100"
    doc = make_pdf(
        _stamped(f"Processo {_OWN}"),
        _stamped(f"Processo {near}"),
        _stamped(f"Processo {far} e {_OWN}"),
    )
    result = process(doc, policy="all_cheap", cheap=["text_layer"])
    by_page = {(e.page, e.value): e for e in result.entities}
    wrong = by_page[(1, near)]
    assert wrong.state is EntityState.FAILED
    pointed = [
        (v.page, v.agrees, v.value) for v in result.evidence(wrong) if v.kind == "near_confirmed"
    ]
    assert pointed == [(0, False, _OWN), (2, False, _OWN)], "o número distante não é parecido"
    right = by_page[(0, _OWN)]
    assert all(v.kind != "near_confirmed" for v in result.evidence(right)), "só o que falha aponta"


def test_an_occurrence_keeps_its_id_when_the_document_is_read_in_windows():
    """O id não depende da janela: lidas uma a uma ou juntas, as ocorrências são as mesmas."""
    doc = make_pdf(
        _stamped(f"Processo {_OWN}", *_strip(_OWN, "AbCd1234")),
        _stamped("Segunda pagina", *_strip(_OWN, "AbCd1234")),
        _stamped("Terceira pagina", *_strip(_OWN, "EfGh5678")),
    )
    whole = process(doc, policy="all_cheap", cheap=["text_layer"])
    windows = [process(doc, policy="all_cheap", cheap=["text_layer"], pages={i}) for i in range(3)]
    assert [e.id for e in whole.entities] == [e.id for w in windows for e in w.entities]
    first = windows[0].entities[0]
    assert windows[0].evidence(first)[-1].kind != "same_document", "a janela só vê as páginas dela"
    assert any(v.kind == "same_document" for v in whole.evidence(whole.entities[0]))


def test_the_page_carries_its_own_stamp():
    """A tarja dá a peça, quem a assinou e quando; a tarja copiada de outro processo não conta."""
    released = (
        "Este documento e copia do original, assinado digitalmente por JUIZ DE DIREITO, "
        "liberado nos autos em 06/08/2024 as 09:40 .",
        _strip(_OWN, "Zz9Yy8Xx")[1],
    )
    two_signers = _strip(_OWN, "Qq1Ww2Ee", signer="BELTRANO e Tribunal de Justica")
    doc = make_pdf(
        _stamped("Peticao inicial", *_strip(_OWN, "AbCd1234")),
        _stamped("Pagina dois da peticao", *_strip(_OWN, "AbCd1234")),
        _stamped(
            "Documento copiado de outro processo",
            *_strip("9166825-29.2024.8.26.0100", "ZzZz9999"),
            *_strip(_OWN, "EfGh5678"),
        ),
        _stamped("Decisao", *released),
        _stamped("Folha sem tarja"),
        _stamped("Dois signatarios", two_signers[0].replace(" .", ""), two_signers[1]),
    )
    result = process(doc, policy="all_cheap", cheap=["text_layer"], stamps=_ESAJ)
    assert [p.stamp.code if p.stamp else None for p in result.pages] == [
        "AbCd1234",
        "AbCd1234",
        "EfGh5678",
        "Zz9Yy8Xx",
        None,
        "Qq1Ww2Ee",
    ]
    grounding = {"bbox", "chunk_ids"}
    first, released = result.pages[0].stamp, result.pages[3].stamp
    assert first is not None
    assert released is not None
    assert first.model_dump(exclude=grounding) == {
        "format": "e-saj",
        "process": _OWN,
        "code": "AbCd1234",
        "signer": "FULANO DE TAL",
        "at": datetime(2020, 5, 23, 15, 19),
        "protocol": "WJMJ20406814970",
    }
    assert (released.signer, released.protocol) == ("JUIZ DE DIREITO", None)
    lines = {c.id: c.text for c in result.chunks}
    assert [lines[i][:13] for i in first.chunk_ids] == ["Este document", "Para conferir"], (
        "a tarja aponta as duas linhas de onde veio"
    )
    two = result.pages[5].stamp
    assert two is not None
    assert two.signer == "BELTRANO e Tribunal de Justica", "sem o ponto antes de Para conferir"
    text = result.to_markdown(annotated=True)
    assert "<!-- página 0 · text_layer · documento AbCd1234 (p0:1, p0:2) -->" in text
    assert "<!-- página 4 · text_layer -->" in text
    assert "· documento" not in result.to_markdown()


def test_each_page_of_a_bundle_keeps_the_stamp_of_its_own_process():
    """Um PDF que junta peças de dois processos: a tarja é da página, não da maioria."""
    other = "9166825-29.2024.8.26.0100"
    doc = make_pdf(
        _stamped("Peca um", *_strip(_OWN, "AbCd1234")),
        _stamped("Peca dois", *_strip(other, "ZzZz9999")),
        _stamped("Peca tres", *_strip(other, "ZzZz9999")),
    )
    result = process(doc, policy="all_cheap", cheap=["text_layer"], stamps=_ESAJ)
    assert [p.stamp.process if p.stamp else None for p in result.pages] == [_OWN, other, other]


def test_no_stamp_and_no_gazette_are_looked_for_unless_asked():
    """A tarja e o diário são de um sistema: sem o formato pedido, nenhum é procurado."""
    doc = make_pdf(_stamped("Peticao inicial", *_strip(_OWN, "AbCd1234")))

    result = process(doc, policy="all_cheap", cheap=["text_layer"])

    assert result.pages[0].stamp is None
    assert result.run is not None
    assert result.run.stamps == ()
    assert result.run.gazettes == ()
    asked = process(doc, policy="all_cheap", cheap=["text_layer"], stamps=["e-saj"])
    assert asked.pages[0].stamp is not None


def test_stamps_are_looked_for_only_in_the_formats_asked():
    """`[]` não procura tarja; um formato próprio acha a tarja de outro sistema."""
    pje = StampFormat("pje", re.compile(r"Num\. (?P<code>\d+) - Pag\. \d+"))
    doc = make_pdf(
        _stamped("Peticao", *_strip(_OWN, "AbCd1234")),
        _stamped("Decisao", "Num. 123456789 - Pag. 1"),
    )
    assert all(p.stamp is None for p in process(doc, cheap=["text_layer"], stamps=[]).pages)
    result = process(doc, policy="all_cheap", cheap=["text_layer"], stamps=[ESAJ_STAMP, pje])
    assert [(p.stamp.format, p.stamp.code) for p in result.pages if p.stamp] == [
        ("e-saj", "AbCd1234"),
        ("pje", "123456789"),
    ]
    assert result.pages[1].stamp is not None
    assert result.pages[1].stamp.process is None
    assert result.run is not None
    assert result.run.stamps == ("e-saj", "pje")
    with pytest.raises(ValueError, match="code"):
        StampFormat("sem-id", re.compile(r"Num\. \d+"))


def test_stamp_formats_come_by_name_and_read_their_own_time():
    """`stamps=` aceita o nome de um formato; o formato lê a hora no layout dele."""
    go = (
        "Documento Assinado e Publicado Digitalmente em 19/08/2019 15:30:31",
        "Assinado por FULANO DE TAL",
        "Localizar pelo codigo: 123456789012345678901234567, no endereco: https://x",
    )
    doc = make_pdf(_stamped("Decisao", *go))
    (page,) = process(doc, policy="all_cheap", cheap=["text_layer"], stamps=["projudi-go"]).pages
    assert page.stamp is not None
    assert (page.stamp.format, page.stamp.code) == ("projudi-go", "123456789012345678901234567")
    assert page.stamp.at == datetime(2019, 8, 19, 15, 30, 31)
    with pytest.raises(ValueError, match="aceitos"):
        process(doc, cheap=["text_layer"], stamps=["sem-nome"])


def test_a_stamp_whose_process_fails_the_check_digit_is_not_a_stamp():
    """A tarja cujo CNJ não confere não é tarja; o formato sem CNJ desliga a conferência."""
    wrong = "9000705-11.2024.8.26.0354"
    doc = make_pdf(_stamped("Peticao", *_strip(wrong, "AbCd1234")))
    assert process(doc, policy="all_cheap", cheap=["text_layer"]).pages[0].stamp is None
    loose = StampFormat(
        "sem-cnj",
        re.compile(r"processo (?P<process>\S+) e codigo (?P<code>\w+)"),
        process_check=None,
    )
    (page,) = process(doc, policy="all_cheap", cheap=["text_layer"], stamps=[loose]).pages
    assert page.stamp is not None
    assert page.stamp.process == wrong


@pytest.mark.parametrize(
    ("name", "lines", "code", "process_number"),
    [
        (
            "pje",
            (
                "Assinado eletronicamente por: FULANO DE TAL - 01/07/2022 11:47:34 "
                "Num. 12345 - Pag. 1",
                "https://pje.tjmg.jus.br:443/pje/Processo/ConsultaDocumento/listView.seam?x=1",
                "Numero do documento: 11111111111111111111111111111",
            ),
            "11111111111111111111111111111",
            None,
        ),
        (
            "projudi-pr",
            (
                "Documento assinado digitalmente, conforme MP n 2.200-2/2001, Lei n 11.419/2006",
                "Validacao deste em https://projudi.tjpr.jus.br - "
                "Identificador: PJAAA BBBBB CCCCC DDDDD",
                "PROJUDI - Processo: 1234567-09.2018.8.16.0033 - Ref. mov. 10.1 - "
                "Assinado digitalmente por FULANO DE TAL",
            ),
            "PJAAA BBBBB CCCCC DDDDD",
            "1234567-09.2018.8.16.0033",
        ),
        (
            "eproc",
            ("Processo 7654321-55.2024.8.21.0019/RS, Evento 10, ANEXO2, Pagina 3",),
            "Evento 10, ANEXO2",
            "7654321-55.2024.8.21.0019",
        ),
    ],
)
def test_each_preset_reads_the_stamp_of_its_own_system(name, lines, code, process_number):
    """A forma das linhas é a vista em páginas reais do sistema, com nomes e números trocados."""
    doc = make_pdf(_stamped("Peca", *lines))
    (page,) = process(doc, policy="all_cheap", cheap=["text_layer"], stamps=[name]).pages
    assert page.stamp is not None
    assert (page.stamp.format, page.stamp.code, page.stamp.process) == (name, code, process_number)
    others = [n for n in ("e-saj", "pje", "projudi-pr", "projudi-go", "eproc") if n != name]
    (alone,) = process(doc, policy="all_cheap", cheap=["text_layer"], stamps=others).pages
    assert alone.stamp is None, "nenhum outro formato casa a tarja deste sistema"


def test_the_stamp_drawn_last_wins_even_when_its_lines_are_drawn_out_of_order():
    """O tribunal desenha a segunda linha da tarja antes da primeira: a tarja casa na ordem
    do texto, e a ordem de desenho só escolhe entre as tarjas."""
    (page,) = load_pages(make_pdf(_stamped("Copia")))
    box = BBox(x0=0.95, y0=0.1, x1=0.99, y1=0.9)
    origin = _strip("9166825-29.2024.8.26.0100", "ZzZz9999", signer="BELTRANO")
    own = _strip(_OWN, "EfGh5678")
    lines = [
        Chunk.make(page, box, "text_layer", text, reading_order=i)
        for i, text in enumerate([*origin, *own])
    ]
    drawn = {lines[1].id: 0, lines[0].id: 1, lines[3].id: 2, lines[2].id: 3}
    (stamp,) = stamps_of({0: lines}, _ESAJ_FORMATS, drawn=lambda _: drawn).values()
    assert stamp.code == "EfGh5678"
    reversed_drawing = {lines[3].id: 0, lines[2].id: 1, lines[1].id: 2, lines[0].id: 3}
    (stamp,) = stamps_of({0: lines}, _ESAJ_FORMATS, drawn=lambda _: reversed_drawing).values()
    assert stamp.code == "ZzZz9999"


def test_the_stamp_of_the_case_wins_even_when_only_the_origin_matches_in_reading_order():
    """A tarja do processo, partida por uma linha do corpo na ordem de leitura, casa no desenho
    e, desenhada por último, vence a da origem, que casava inteira na ordem de leitura."""
    (page,) = load_pages(make_scanned_pdf(["x"]))
    origin = _strip("9166825-29.2024.8.26.0100", "ZzZz9999", signer="BELTRANO")
    own_sign, own_conf = _strip(_OWN, "EfGh5678")
    margin, beside = BBox(x0=0.95, y0=0.1, x1=0.97, y1=0.9), BBox(x0=0.92, y0=0.1, x1=0.94, y1=0.9)
    body = BBox(x0=0.1, y0=0.1, x1=0.5, y1=0.12)
    lines = [
        Chunk.make(page, beside, "text_layer", origin[0], reading_order=0),
        Chunk.make(page, beside, "text_layer", origin[1], reading_order=1),
        Chunk.make(page, margin, "text_layer", own_conf, reading_order=2),
        Chunk.make(page, body, "text_layer", "Excelentissimo", reading_order=3),
        Chunk.make(page, margin, "text_layer", own_sign, reading_order=4),
    ]
    drawn = {lines[0].id: 0, lines[1].id: 1, lines[3].id: 2, lines[2].id: 3, lines[4].id: 4}
    (stamp,) = stamps_of({0: lines}, _ESAJ_FORMATS, drawn=lambda _: drawn).values()
    assert (stamp.code, stamp.process) == ("EfGh5678", _OWN)


def test_two_stamps_in_one_margin_do_not_mix_the_signature_of_one_with_the_check_of_the_other():
    """Na ordem de leitura, a assinatura do processo fica ao lado da conferência da origem; no
    desenho, cada tarja tem as suas duas linhas juntas, e a mistura não vale."""
    (page,) = load_pages(make_scanned_pdf(["x"]))
    origin_sign, origin_conf = _strip("9166825-29.2024.8.26.0100", "ZzZz9999", signer="BELTRANO")
    own_sign, own_conf = _strip(_OWN, "EfGh5678")
    box = BBox(x0=0.95, y0=0.1, x1=0.97, y1=0.9)
    lines = [
        Chunk.make(page, box, "text_layer", text, reading_order=i)
        for i, text in enumerate([own_conf, own_sign, origin_conf, origin_sign])
    ]
    drawn = {lines[2].id: 0, lines[3].id: 1, lines[0].id: 2, lines[1].id: 3}
    (stamp,) = stamps_of({0: lines}, _ESAJ_FORMATS, drawn=lambda _: drawn).values()
    assert (stamp.code, stamp.process) == ("EfGh5678", _OWN)


def test_a_signature_line_closed_by_the_sheet_stamp_still_makes_a_stamp():
    """O carimbo de folha no fim da linha da assinatura não desfaz a tarja."""
    sign, conf = _strip(_OWN, "AbCd1234")
    doc = make_pdf(_stamped("Peca", sign.rstrip(" .") + " . fls. 8", conf))
    (page,) = process(doc, policy="all_cheap", cheap=["text_layer"], stamps=_ESAJ).pages
    assert page.stamp is not None
    assert (page.stamp.format, page.stamp.code) == ("e-saj", "AbCd1234")


def test_a_stamp_with_a_date_that_does_not_exist_is_not_a_stamp():
    line = _strip(_OWN, "AbCd1234")[0].replace("23/05/2020", "31/02/2020")
    doc = make_pdf(_stamped("Peticao", line, _strip(_OWN, "AbCd1234")[1]))
    assert process(doc, policy="all_cheap", cheap=["text_layer"]).pages[0].stamp is None


def _folha_page(*stamps: int, body: str = "Corpo proprio") -> str:
    """Uma página com o carimbo de folha no alto, à direita, e um corpo que cita outra folha.

    Mais de um carimbo é a cópia de outro processo: o da origem vem com a página
    copiada, antes do corpo, e o do tribunal é desenhado por último, no mesmo lugar.
    """
    *origin, own = stamps
    return "\n".join(
        [
            *(f"BT /F1 8 Tf 520 820 Td (fls. {n}) Tj ET" for n in origin),
            f"BT /F1 10 Tf 70 600 Td ({body}, conforme fls. 12) Tj ET",
            f"BT /F1 8 Tf 520 820 Td (fls. {own}) Tj ET",
        ]
    )


def test_the_folha_is_the_stamp_on_a_fixed_line_and_not_the_one_cited_in_the_body():
    """O carimbo repetido no mesmo lugar é a folha; `fls. 12` no corpo é citação.

    A terceira página é a cópia de outro processo: a folha 24 da origem vem antes
    da 103 que o tribunal desenhou por cima."""
    doc = make_pdf(
        _folha_page(101, body="Alfa"),
        _folha_page(102, body="Beta"),
        _folha_page(24, 103, body="Gama"),
        _folha_page(104, body="Delta"),
    )
    result = process(doc, policy="all_cheap", cheap=["text_layer"])
    assert all(p.folha is not None and p.folha.in_sequence for p in result.pages)
    assert [p.folha.value if p.folha else None for p in result.pages] == [101, 102, 103, 104], (
        "a cópia traz o carimbo da origem no mesmo lugar: vale o último desenhado"
    )
    cited = [e for e in result.entities if e.kind == "folha" and e.value == "fls. 12"]
    assert len(cited) == 4, "a citação segue entidade"
    lines = {c.id: c for c in result.chunks}
    assert not any(lines[i].furniture for e in cited for i in e.chunk_ids)
    folha = result.pages[2].folha
    assert folha is not None
    assert lines[folha.chunk_ids[0]].text == "fls. 103", "a folha aponta a linha do carimbo"
    assert "· fls. 102 (p1:1) -->" in result.to_markdown(annotated=True)


def test_a_folha_read_in_the_pixels_counts_when_the_layer_has_none():
    """A tarja fixa vem da camada e não traz folha; o carimbo veio do leitor de pixels."""
    (page,) = load_pages(make_pdf(_stamped("Peticao")))
    box = BBox(x0=0.8, y0=0.0, x1=0.95, y1=0.03)
    strip = Chunk.make(
        page, box, "text_layer", "Este documento e copia do original", reading_order=0
    )
    stamp = Chunk.make(page, box, "ppocr-v5-latin", "fls. 7576", reading_order=0)
    lines = [c.model_copy(update={"furniture": True}) for c in (strip, stamp)]
    folha = folhas_of({0: lines})[0]
    assert (folha.value, folha.chunk_ids) == (7576, (stamp.id,))


def test_the_folha_form_is_chosen_by_the_caller():
    """`folhas=` troca a forma da folha: a página do Projudi, ou nenhuma."""
    pages = [
        "\n".join(
            [
                f"BT /F1 10 Tf 70 600 Td (Corpo {body}) Tj ET",
                f"BT /F1 8 Tf 500 20 Td (Pagina {n}) Tj ET",
            ]
        )
        # Corpos com letras diferentes: páginas que só diferem nos números são cópia.
        for n, body in (("9.118", "Alfa"), ("9.119", "Beta"))
    ]
    doc = make_pdf(*pages)
    page_form = Check("pagina", re.compile(r"Pagina (?P<number>[0-9.]+)"), lambda _: True)
    result = process(doc, policy="all_cheap", cheap=["text_layer"], folhas=[page_form])
    assert [p.folha.value if p.folha else None for p in result.pages] == [9118, 9119]
    assert result.run is not None
    assert result.run.folhas == ("pagina",)
    plain = process(doc, policy="all_cheap", cheap=["text_layer"], folhas=[])
    assert all(p.folha is None for p in plain.pages)
    with pytest.raises(ValueError, match="number"):
        process(doc, cheap=["text_layer"], folhas=[Check("x", re.compile("Pagina"), bool)])


def test_the_last_stamp_is_the_last_drawn_and_not_the_last_in_text_order():
    """Duas folhas fixas na camada: vale a desenhada por último, mesmo fora da ordem do texto."""
    (page,) = load_pages(make_pdf(_stamped("Copia")))
    box = BBox(x0=0.8, y0=0.0, x1=0.95, y1=0.03)
    own = Chunk.make(page, box, "text_layer", "fls. 103", reading_order=0)
    origin = Chunk.make(page, box, "text_layer", "fls. 24", reading_order=1)
    lines = [c.model_copy(update={"furniture": True}) for c in (own, origin)]
    assert folhas_of({0: lines})[0].value == 24, "sem a ordem de desenho, vale a do texto"
    drawn = folhas_of({0: lines}, drawn=lambda _: {origin.id: 0, own.id: 5})[0]
    assert drawn.value == 103


def test_text_lines_carry_their_place_in_the_drawing_order():
    stream = "\n".join(
        [
            "BT /F1 8 Tf 520 820 Td (fls. 24) Tj ET",
            "BT /F1 10 Tf 70 600 Td (Corpo) Tj ET",
            "BT /F1 8 Tf 520 700 Td (fls. 103) Tj ET",
        ]
    )
    with opened(make_pdf(stream)) as pdf:
        assert [(d.line.text, d.drawn, d.visible) for d in drawn_lines_of(pdf, 0)] == [
            ("fls. 24", 0, True),
            ("Corpo", 1, True),
            ("fls. 103", 2, True),
        ]


def test_a_folha_out_of_the_sequence_of_the_run_is_flagged():
    """Um documento juntado com numeração própria no meio do auto sai fora da sequência."""
    doc = make_pdf(
        _folha_page(101, body="Alfa"),
        _folha_page(102, body="Beta"),
        _folha_page(1, body="Anexo"),
        _folha_page(104, body="Delta"),
    )
    result = process(doc, policy="all_cheap", cheap=["text_layer"])
    assert [(p.folha.value, p.folha.in_sequence) for p in result.pages if p.folha] == [
        (101, True),
        (102, True),
        (1, False),
        (104, True),
    ]


def test_two_sequences_of_the_same_length_leave_every_folha_out_of_sequence():
    """Com duas diferenças empatadas, nada diz qual é o auto: o resultado não depende da ordem."""
    doc = make_pdf(
        _folha_page(101, body="Alfa"),
        _folha_page(102, body="Beta"),
        _folha_page(1, body="Anexo"),
        _folha_page(2, body="Anexo continua"),
    )
    result = process(doc, policy="all_cheap", cheap=["text_layer"])
    assert [(p.folha.value, p.folha.in_sequence) for p in result.pages if p.folha] == [
        (101, False),
        (102, False),
        (1, False),
        (2, False),
    ]


def test_a_single_page_has_no_folha():
    doc = make_pdf(_folha_page(101))
    assert process(doc, policy="all_cheap", cheap=["text_layer"]).pages[0].folha is None


def test_lines_read_in_a_raster_say_which_raster_and_take_its_place_in_the_order():
    """A figura entre o texto de cima e o de baixo: as linhas dela ficam entre os dois."""
    doc = make_scanned_pdf(
        ["acima um", "acima dois"],
        render_mode=0,
        raster_box=(0.1, 0.4, 0.9, 0.6),
        text_y=780,
        text_lines_below=["abaixo um", "abaixo dois"],
        text_y_below=250,
    )
    result = process(doc, policy="all_cheap", cheap=["text_layer", _ReadsFigure()])
    assert len(result.pages[0].unread) == 1
    ordered = result.by_page()[0]
    assert [c.text for c in ordered] == [
        "acima um",
        "acima dois",
        "legenda na figura",
        "abaixo um",
        "abaixo dois",
    ]
    assert [c.reading_order for c in ordered] == [0, 1, 2, 3, 4]
    assert [c.region for c in ordered] == [None, None, 0, None, None]
    assert result.spent.regions_cheap == 1.0


def test_the_figure_of_a_composed_page_lists_its_lines_and_enters_the_annotated_text():
    """A figura sai de `unread` e de `region`, e o texto anotado diz que ela existe."""
    doc = make_scanned_pdf(
        ["acima um"],
        render_mode=0,
        raster_box=(0.1, 0.4, 0.9, 0.6),
        text_y=780,
        text_lines_below=["abaixo um"],
        text_y_below=250,
    )
    result = process(doc, policy="all_cheap", cheap=["text_layer", _ReadsFigure()])
    (figure,) = result.figures()
    caption = next(c for c in result.chunks if c.region == 0)
    assert (figure.ref, figure.page, figure.index) == ("p0:f0", 0, 0)
    assert figure.bbox == result.pages[0].unread[0]
    assert figure.chunk_ids == (caption.id,)
    assert "- figura p0:f0: 16% da página · 1 linha(s) lida(s): p0:1" in result.to_markdown(
        annotated=True
    )
    scanned = process(make_scanned_pdf(), policy="all_cheap", cheap=[FakeOCR()])
    assert scanned.figures() == [], "a folha digitalizada não é figura"


def test_figures_without_text_enter_the_annotated_text_as_one_count():
    """Uma página com imagens que nada leu: uma linha de contagem, não uma por imagem."""
    doc = make_scanned_pdf(
        ["acima um"],
        render_mode=0,
        raster_box=(0.1, 0.4, 0.9, 0.6),
        extra_raster_boxes=[(0.1, 0.05, 0.2, 0.1), (0.8, 0.05, 0.9, 0.1)],
        text_y=780,
    )
    result = process(doc, policy="all_cheap", cheap=["text_layer", _ReadsFigure()])
    assert len(result.figures()) == 3
    text = result.to_markdown(annotated=True)
    assert text.count("- figura ") == 1
    assert "- 2 imagem(ns) sem texto lido" in text


class _Says:
    """Leitor de pixels que devolve, por página, o texto combinado numa caixa fixa."""

    external = False
    output_version = "v1"

    def __init__(self, name: str, texts: dict[int, str]):
        self.name = name
        self.texts = texts
        self.calls = 0

    def read(self, view):
        self.calls += 1
        view.image()
        page = view.page
        text = self.texts.get(page.index, "")
        bbox = BBox(x0=0.1, y0=0.1, x1=0.9, y1=0.2)
        if not text:
            return []
        return [
            Chunk(
                id=Chunk.make_id(Chunk.key_of(page), bbox, self.name, text, page=page.index),
                page=page.index,
                bbox=bbox,
                text=text,
                source=self.name,
                reading_order=0,
            )
        ]


def test_a_reader_of_another_family_confirms_or_fixes_before_the_costly_tier(scanned_doc):
    """Mesmo inválido nas duas famílias: erro do documento; válido no mesmo lugar: conserta."""
    cheap = _Says(
        "cheap",
        {
            0: "CPF 529.982.247-26",
            1: "CPF 529.982.247-26",
            2: "CPF 529.982.247-26",
            3: "",
            4: "texto limpo",
        },
    )
    other = _Says(
        "other",
        {0: "CPF 529.982.247-26", 1: "CPF 529.982.247-25", 2: "CPF 529.982.247-27", 3: "lido"},
    )
    vlm = FakeVLM()
    result = process(scanned_doc, policy="evidence", cheap=[cheap], confirm=other, strong=vlm)
    tiers = {d.page: d.tier for d in result.decisions}
    reasons = {d.page: d.reason for d in result.decisions}
    assert tiers[0] is Tier.CHEAP
    assert reasons[0].startswith("erro do documento: other")
    assert tiers[1] is Tier.CHEAP
    assert reasons[1] == "corrigido por other"
    assert tiers[2] is Tier.STRONG, "outro valor inválido: a página sobe"
    assert tiers[3] is Tier.STRONG, "leitura vazia não passa pela releitura"
    assert tiers[4] is Tier.CHEAP
    assert other.calls == 3, "só as páginas encaminhadas por verificação"
    assert vlm.calls == 2
    fixed = [c for c in result.chunks if c.page == 1]
    assert [c.text for c in fixed] == ["CPF 529.982.247-25"]
    assert fixed[0].source == "other"
    assert result.spent.pages_confirmed == 3.0
    assert result.spent.pages_confirmed_same == 1.0
    assert result.spent.pages_confirmed_fixed == 1.0
    others = {
        (o.reading.page, o.reading.source, o.reading.text, o.same, o.replaced)
        for o in result.others
    }
    assert others == {
        (0, "other", "CPF 529.982.247-26", True, False),
        (1, "cheap", "CPF 529.982.247-26", False, True),
        (2, "other", "CPF 529.982.247-27", False, False),
        (2, "fake-vlm", "vlm pagina 2", False, False),
    }, "a linha consertada na página 1 fica ao lado da que a substituiu"
    kept = {c.id for c in result.chunks}
    assert all(o.line in kept for o in result.others)
    assert all(o.reading.id not in kept for o in result.others if o.replaced)
    text = result.to_markdown(annotated=True)
    assert "- CPF: 529.982.247-26 · failed (impresso assim: other) · p0:0" in text
    printed = {e.page: e.printed for e in result.entities if e.kind == "CPF"}
    assert printed[0] == "other", "outra família leu o mesmo valor inválido"
    assert printed[2] is None, "a outra família leu outro valor: pode ser leitura"
    assert "- CPF: 529.982.247-26 · failed · p2:0" in text, "a outra família leu outro valor"


def test_the_cap_counts_only_the_pages_the_other_family_did_not_explain(scanned_doc):
    """A releitura roda em toda página encaminhada; o teto corta o que sobra para o leitor caro."""
    wrong = "CPF 529.982.247-26"
    cheap = _Says("cheap", dict.fromkeys(range(5), wrong))
    other = _Says(
        "other",
        {
            0: wrong,
            1: wrong,
            2: "CPF 529.982.247-25",
            3: "CPF 529.982.247-27",
            4: "CPF 529.982.247-28",
        },
    )
    vlm = FakeVLM()
    result = process(
        scanned_doc,
        policy="evidence",
        budget=Budget(max_strong_pages=1),
        cheap=[cheap],
        confirm=other,
        strong=vlm,
    )
    decisions = {d.page: d for d in result.decisions}
    assert other.calls == 5, "o teto do leitor caro não limita a releitura barata"
    assert [e.printed for e in result.entities if e.chunk_ids and e.value.endswith("-26")][:2] == [
        "other",
        "other",
    ]
    assert decisions[0].reason.startswith("erro do documento: other")
    assert decisions[2].reason == "corrigido por other"
    assert decisions[3].tier is Tier.STRONG, "a primeira página sem explicação gasta o teto"
    assert decisions[4].tier is Tier.CHEAP
    assert decisions[4].reason.endswith("fora do teto de 1 página(s)")
    assert decisions[4].steps[-1].startswith("fora do teto de páginas do leitor caro")
    assert vlm.calls == 1


def test_a_rereading_fixes_an_amount_only_where_it_keeps_the_digits_the_cheap_reader_read(
    scanned_doc,
):
    """Valor em reais não tem redundância: outro dígito bem escrito no lugar não prova nada."""
    cheap = _Says("cheap", {0: "pagar R$ 1.O00,00", 1: "pagar R$ 1.O00,00"})
    other = _Says("other", {0: "pagar R$ 1.000,00", 1: "pagar R$ 7.000,00"})
    result = process(scanned_doc, policy="evidence", cheap=[cheap], confirm=other, strong=FakeVLM())
    decisions = {d.page: d for d in result.decisions}
    assert decisions[0].reason == "corrigido por other", "só a letra trocou de leitura"
    assert decisions[1].tier is Tier.STRONG, "o 1 virou 7: nenhum dos dois está provado"


def test_a_rereading_with_an_unproven_valid_value_fixes_only_where_it_keeps_the_digits(scanned_doc):
    """O CNPJ com letra confere sem prova: não conserta o dígito que a leitura barata leu."""
    cheap = _Says("cheap", {0: "CNPJ 18.236.120/0001-5B", 1: "CNPJ 18.236.120/0001-5B"})
    other = _Says("other", {0: "CNPJ 18.236.120/0001-58", 1: "CNPJ 18.S36.1S0/0001-58"})
    result = process(scanned_doc, policy="evidence", cheap=[cheap], confirm=other, strong=FakeVLM())
    decisions = {d.page: d for d in result.decisions}
    assert decisions[0].reason == "corrigido por other"
    assert decisions[1].tier is Tier.STRONG, "o 2 virou S: o verificador não vê"


class _MeteredSays(_Says):
    """O leitor de outra família como serviço pago: conta uma chamada por leitura."""

    def __init__(self, name: str, texts: dict[int, str]):
        super().__init__(name, texts)
        self.usage = {"calls": 0.0}

    def read(self, view):
        self.usage["calls"] += 1
        return super().read(view)


def test_what_the_rereading_reader_spends_is_in_spent(scanned_doc):
    """Um leitor pago em `confirm=` gasta; o gasto aparece, e uma vez só se é também o caro."""
    cheap = _Says("cheap", dict.fromkeys(range(5), "CPF 529.982.247-26"))
    other = _MeteredSays("other", dict.fromkeys(range(5), "CPF 529.982.247-26"))
    result = process(scanned_doc, policy="evidence", cheap=[cheap], confirm=other, strong=FakeVLM())
    assert result.spent.calls == 5.0, "as cinco releituras"

    both = _MeteredSays("both", dict.fromkeys(range(5), "CPF 529.982.247-26"))
    result = process(scanned_doc, policy="evidence", cheap=[cheap], confirm=both, strong=both)
    assert result.spent.calls == both.usage["calls"], "o mesmo leitor em dois papéis conta uma vez"


class _RecordingVLM(FakeVLM):
    """Guarda a view que recebeu em cada chamada."""

    def __init__(self, text: str | None = None):
        super().__init__(text=text)
        self.views = []

    def read(self, view):
        self.views.append(view)
        return super().read(view)


def test_escalate_by_region_hands_the_costly_reader_only_the_failing_lines(tmp_path):
    """O leitor caro recebe o recorte das linhas com valor inválido; as outras linhas ficam."""
    doc = make_scanned_pdf(["PODER JUDICIARIO", "CPF 529.982.247-27", "Valor R$ 10,00"])
    cheap_only = process(doc, policy="all_cheap", cheap=["text_layer"], trust_layer="always")
    failing = next(c for c in cheap_only.chunks if "CPF" in c.text)

    vlm = _RecordingVLM(text="CPF 529.982.247-25")
    cache = ModelCallCache(tmp_path / "c.sqlite")
    kwargs = {
        "policy": "evidence",
        "cheap": ["text_layer"],
        "strong": vlm,
        "cache": cache,
        "trust_layer": "always",
    }
    result = process(doc, reread="region", **kwargs)
    assert vlm.calls == 1
    view = vlm.views[0]
    assert isinstance(view, RegionView)
    assert view.box == failing.bbox, "o recorte é a caixa da linha"
    assert view.page.dimensions.width_px < cheap_only.pages[0].dimensions.width_px

    assert [c.source for c in result.chunks] == ["fake-vlm", "text_layer", "text_layer"]
    strong = result.chunks[0]
    assert (strong.bbox.x0, strong.bbox.y0, strong.bbox.x1, strong.bbox.y1) == pytest.approx(
        (failing.bbox.x0, failing.bbox.y0, failing.bbox.x1, failing.bbox.y1), abs=1e-3
    )
    assert strong.reading_order is None
    assert {c.text for c in result.chunks[1:]} == {"PODER JUDICIARIO", "Valor R$ 10,00"}
    assert result.spent.regions_strong == 1.0
    assert result.spent.pages_strong == 1.0
    [replaced] = result.others
    assert replaced.replaced
    assert (replaced.line, replaced.reading.id) == (strong.id, failing.id)

    again = process(doc, reread="region", **kwargs)
    assert vlm.calls == 1, "o recorte vem do cache"
    assert [c.id for c in again.chunks] == [c.id for c in result.chunks]
    cache.close()


def test_escalate_by_region_reads_both_lines_of_a_value_split_by_a_line_break():
    """`R$` no fim de uma linha e o número inválido na seguinte: o recorte cobre as duas."""
    doc = make_scanned_pdf(
        ["PODER JUDICIARIO", "o pagamento mensal de R$", "4.000,0o reais", "FIM"]
    )
    cheap_only = process(doc, policy="all_cheap", cheap=["text_layer"], trust_layer="always")
    split = [c for c in cheap_only.chunks if "R$" in c.text or "4.000" in c.text]
    assert len(split) == 2

    vlm = _RecordingVLM(text="o pagamento mensal de R$ 4.000,00 reais")
    result = process(
        doc,
        policy="evidence",
        cheap=["text_layer"],
        strong=vlm,
        reread="region",
        trust_layer="always",
    )
    assert vlm.calls == 1
    box = vlm.views[0].box
    assert box is not None
    assert box.y0 == pytest.approx(min(c.bbox.y0 for c in split))
    assert box.y1 == pytest.approx(max(c.bbox.y1 for c in split))
    assert result.spent.regions_strong == 1.0
    kept = {c.text for c in result.chunks if c.source == "text_layer"}
    assert kept == {"PODER JUDICIARIO", "FIM"}, "só as duas linhas do valor foram trocadas"


def test_escalate_by_region_still_reads_the_whole_page_when_nothing_points_to_a_line(
    scanned_doc,
):
    """Leitura vazia não aponta linha: a página vai inteira mesmo por região."""
    vlm = _RecordingVLM()
    result = process(scanned_doc, policy="evidence", cheap=[FakeOCR()], strong=vlm, reread="region")
    assert vlm.calls == 5
    assert not any(isinstance(v, RegionView) for v in vlm.views)
    assert result.spent.regions_strong == 0.0
    assert result.spent.pages_strong == 5.0


def test_escalate_by_page_is_the_default_and_hands_the_whole_page():
    doc = make_scanned_pdf(["CPF 529.982.247-27"])
    vlm = _RecordingVLM(text="CPF 529.982.247-25")
    result = process(doc, policy="evidence", cheap=["text_layer"], strong=vlm, trust_layer="always")
    assert not isinstance(vlm.views[0], RegionView)
    assert [c.source for c in result.chunks] == ["fake-vlm"]
    assert result.spent.regions_strong == 0.0


def test_escalate_by_region_reads_the_whole_page_when_a_signal_without_a_line_also_fired():
    """Um sinal que não aponta linha disparou junto: o recorte deixaria o resto da falha."""
    from docaudit.policies import CPF, EvidenceRouter, FailsCheck, signal

    doc = make_scanned_pdf(["PODER JUDICIARIO", "CPF 529.982.247-27"])
    policy = EvidenceRouter([signal("termo")(lambda page, chunks: 1), FailsCheck(CPF)])
    vlm = _RecordingVLM(text="CPF 529.982.247-25")
    result = process(
        doc, policy=policy, cheap=["text_layer"], strong=vlm, reread="region", trust_layer="always"
    )
    assert vlm.calls == 1
    assert not isinstance(vlm.views[0], RegionView)
    assert result.spent.regions_strong == 0.0
    assert [c.source for c in result.chunks] == ["fake-vlm"]


def test_two_families_reading_the_same_decimal_point_do_not_prove_it_printed(scanned_doc):
    """O ponto no lugar da vírgula decimal é troca que os leitores de pixels fazem juntos."""
    cheap = _Says(
        "cheap", {0: "total R$ 18.77", 1: "CPF 529.982.247-26", 2: "ok", 3: "ok", 4: "ok"}
    )
    other = _Says("other", {0: "total R$ 18.77", 1: "CPF 529.982.247-26"})
    vlm = FakeVLM()
    result = process(scanned_doc, policy="evidence", cheap=[cheap], confirm=other, strong=vlm)
    tiers = {d.page: d.tier for d in result.decisions}
    assert tiers[0] is Tier.STRONG, "o mesmo ponto lido duas vezes não encerra"
    assert tiers[1] is Tier.CHEAP, "o CPF lido igual continua provando o erro impresso"
    steps = result.decisions[0].steps
    assert "troca que as famílias fazem juntas" in steps[2]
    assert steps[3] == "nenhuma releitura explicou o valor; segue ao leitor caro"

    result = process(scanned_doc, policy="evidence", cheap=[cheap], confirm=other)
    printed = {e.page: e.printed for e in result.entities if e.state is EntityState.FAILED}
    assert printed == {0: None, 1: "other"}


def test_a_signal_told_not_to_count_the_shared_swap_leaves_its_page_cheap(scanned_doc):
    """Só o ponto decimal não encaminha; o valor segue `failed`, e a letra no número ainda conta."""
    cheap = _Says("cheap", {0: "total R$ 18.77", 1: "total R$ 1.O00,00", 2: "ok", 3: "ok", 4: "ok"})
    vlm = FakeVLM()
    policy = EvidenceRouter([FailsCheck(AMOUNT_BRL, alike=False)])

    result = process(scanned_doc, policy=policy, cheap=[cheap], strong=vlm)

    tiers = {d.page: d.tier for d in result.decisions}
    assert (tiers[0], tiers[1]) == (Tier.CHEAP, Tier.STRONG)
    assert result.decisions[0].reason == "sem evidência de falha"
    failed = {e.page: (e.value, e.alike) for e in result.entities if e.state is EntityState.FAILED}
    assert failed == {0: ("R$ 18.77", True), 1: ("R$ 1.O00,00", False)}
    assert result.review()[0] == ("failed_value",), "a página segue na lista de quem revisa"


def test_each_decision_tells_what_happened_to_the_page_in_order(scanned_doc):
    """Os passos saem na ordem: leitura barata, política, releitura, leitor caro."""
    cheap = _Says(
        "cheap", {0: "CPF 529.982.247-26", 1: "CPF 529.982.247-26", 2: "", 3: "ok", 4: "ok"}
    )
    other = _Says("other", {0: "CPF 529.982.247-26", 1: "CPF 529.982.247-25"})
    result = process(scanned_doc, policy="evidence", cheap=[cheap], confirm=other, strong=FakeVLM())
    steps = {d.page: d.steps for d in result.decisions}
    assert steps[0] == (
        "tier barato: cheap leu 1 linha(s)",
        "política: 1 x CPF que falha a verificação",
        "releitura por other: leu o mesmo valor inválido (529.982.247-26); "
        "o erro está impresso no documento, fica a leitura barata",
    )
    assert steps[1][2].startswith(
        "releitura por other: valor que confere no mesmo lugar; 1 linha(s)"
    )
    assert steps[2] == (
        "tier barato: ninguém leu nada",
        "política: 1 x leitura vazia",
        "fake-vlm leu a página inteira: 1 linha(s); substituiu 0 da leitura barata, ficaram 0",
    )
    assert steps[3] == ("tier barato: cheap leu 1 linha(s)", "política: sem evidência de falha")


def test_without_a_costly_reader_the_steps_say_so(scanned_doc):
    result = process(scanned_doc, policy="all_strong", cheap=[FakeOCR()])
    assert result.decisions[0].steps == (
        "política: política all_strong",
        "tier barato: fake-ocr leu 1 linha(s)",
        "sem leitor caro: fica a leitura barata",
    )


class _SecondBlockFirst:
    """Detector falso: o bloco das duas linhas de baixo vem antes do bloco da primeira."""

    output_version = "v1"

    def __init__(self):
        self.calls = 0

    def detect(self, image):
        self.calls += 1
        assert image
        return [
            Region(label="text", bbox=BBox(x0=0.0, y0=0.055, x1=1.0, y1=0.12)),
            Region(label="paragraph_title", bbox=BBox(x0=0.0, y0=0.0, x1=1.0, y1=0.055)),
        ]


class _SlowLayout(_SecondBlockFirst):
    """O detector que custa mais que a leitura da camada de texto."""

    def detect(self, image):
        time.sleep(0.01)
        return super().detect(image)


@pytest.mark.parametrize("workers", [1, 4])
def test_stage_seconds_are_never_negative_and_add_up_to_at_most_the_run(workers):
    """Com várias threads, a detecção de layout corre junto com a leitura, na mesma etapa."""
    doc = make_pdf(*[f"BT /F1 24 Tf 100 400 Td (pagina {i}) Tj ET" for i in range(8)])
    result = process(
        doc, policy="all_cheap", cheap=["text_layer"], layout=_SlowLayout(), workers=workers
    )
    stages = [result.spent.seconds_cheap, result.spent.seconds_confirm, result.spent.seconds_strong]
    assert all(s >= 0.0 for s in stages)
    assert sum(stages) <= result.spent.seconds
    assert result.spent.seconds_cheap >= 0.01, "a detecção conta na etapa barata"
    assert not hasattr(result.spent, "seconds_layout")


def test_layout_reorders_what_every_reader_read_and_is_cached(tmp_path):
    """Três linhas da camada de texto; o detector manda as duas últimas antes da primeira."""
    doc = make_scanned_pdf(["ALTO UM", "ALTO DOIS", "EMBAIXO"], text_y=800)
    layout = _SecondBlockFirst()
    cache = ModelCallCache(tmp_path / "c.sqlite")
    result = process(
        doc,
        policy="all_cheap",
        cheap=["text_layer"],
        layout=layout,
        cache=cache,
        trust_layer="always",
    )
    assert [c.text for c in result.chunks] == ["ALTO DOIS", "EMBAIXO", "ALTO UM"]
    assert [c.reading_order for c in result.chunks] == [0, 1, 2]
    assert [c.kind for c in result.chunks] == ["text", "text", "paragraph_title"]
    assert result.decisions[0].steps[-1] == "layout: 2 bloco(s), linhas na ordem dos blocos"
    assert layout.calls == 1

    again = process(
        doc,
        policy="all_cheap",
        cheap=["text_layer"],
        layout=layout,
        cache=cache,
        trust_layer="always",
    )
    assert layout.calls == 1, "as regiões vêm do cache"
    assert again.spent.pages_layout_cached == 1.0
    assert [c.id for c in again.chunks] == [c.id for c in result.chunks]
    cache.close()


# ── Os elementos fixos da página ───────────────────────────────────────────────────────


def _page_with_furniture(number: int, signer: str) -> str:
    """Cabeçalho e rodapé iguais em toda página, um número de folha, e um corpo próprio."""
    return "\n".join(
        [
            f"BT /F1 8 Tf 500 815 Td ({number}) Tj ET",
            "BT /F1 10 Tf 70 800 Td (TRIBUNAL DE JUSTICA DO ESTADO) Tj ET",
            "BT /F1 10 Tf 70 786 Td (Comarca da Capital) Tj ET",
            f"BT /F1 10 Tf 70 600 Td (Corpo proprio desta folha, assunto {signer}) Tj ET",
            "BT /F1 10 Tf 70 500 Td (Recebido em:) Tj ET",
            f"BT /F1 10 Tf 70 120 Td (Assinado por {signer}) Tj ET",
            f"BT /F1 10 Tf 70 40 Td (Pagina {number} de 3) Tj ET",
        ]
    )


def test_lines_repeated_in_place_from_the_edge_are_furniture_and_the_body_is_not():
    """O cabeçalho e o rodapé repetidos ficam marcados; o número da folha, o corpo, o rótulo
    repetido no meio da página e a assinatura própria de cada página, não."""
    doc = make_pdf(
        *(_page_with_furniture(n, s) for n, s in ((1, "Alfa"), (2, "Beta"), (3, "Gama")))
    )
    result = process(doc, policy="all_cheap", cheap=["text_layer"])
    furniture = sorted({c.text for c in result.chunks if c.furniture})
    assert furniture == [
        "Comarca da Capital",
        "Pagina 1 de 3",
        "Pagina 2 de 3",
        "Pagina 3 de 3",
        "TRIBUNAL DE JUSTICA DO ESTADO",
    ]
    kept = {c.text for c in result.chunks if not c.furniture}
    assert {
        "1",
        "Recebido em:",
        "Assinado por Beta",
        "Corpo proprio desta folha, assunto Beta",
    } <= kept
    body = result.to_markdown(furniture=False)
    assert "TRIBUNAL" not in body
    assert "assunto Beta" in body
    assert "TRIBUNAL" in result.to_markdown(), "a marca não apaga a linha"


def test_a_single_page_has_no_furniture():
    doc = make_pdf(_page_with_furniture(1, "Alfa"))
    assert not any(
        c.furniture for c in process(doc, policy="all_cheap", cheap=["text_layer"]).chunks
    )


_SIGNERS = ("Alfa", "Beta", "Gama", "Delta")


def _lines_by_body(result) -> dict[str, list[tuple[str, bool]]]:
    """Cada página pelo corpo próprio dela: as linhas, em ordem, com a marca de elemento fixo."""
    out: dict[str, list[tuple[str, bool]]] = {}
    for page in result.pages:
        lines = sorted(
            (c for c in result.chunks if c.page == page.index), key=lambda c: c.reading_order or 0
        )
        (body,) = (c.text for c in lines if c.text.startswith("Corpo proprio"))
        out[body] = [(c.text, c.furniture) for c in lines]
    return out


def test_the_page_order_does_not_change_what_is_furniture():
    """As mesmas folhas em ordem inversa: cada página sai com as mesmas linhas e marcas."""
    streams = [_page_with_furniture(n, s) for n, s in enumerate(_SIGNERS, start=1)]
    forward = process(make_pdf(*streams), policy="all_cheap", cheap=["text_layer"])
    backward = process(make_pdf(*reversed(streams)), policy="all_cheap", cheap=["text_layer"])
    assert _lines_by_body(forward) == _lines_by_body(backward)
    assert any(c.furniture for c in forward.chunks)


def test_a_partial_read_marks_the_furniture_it_can_prove_as_the_whole_read_does():
    """Duas páginas com o mesmo cabeçalho e rodapé bastam: a marca é a da leitura inteira."""
    doc = make_pdf(*(_page_with_furniture(n, s) for n, s in enumerate(_SIGNERS, start=1)))
    whole = _lines_by_body(process(doc, policy="all_cheap", cheap=["text_layer"]))
    part = _lines_by_body(process(doc, policy="all_cheap", cheap=["text_layer"], pages={1, 2}))
    assert set(part) == {
        "Corpo proprio desta folha, assunto Beta",
        "Corpo proprio desta folha, assunto Gama",
    }
    assert part == {body: whole[body] for body in part}


def test_a_read_of_one_page_of_a_longer_document_has_no_furniture():
    """O limite documentado: a repetição é vista só sobre as páginas lidas."""
    doc = make_pdf(*(_page_with_furniture(n, s) for n, s in enumerate(_SIGNERS, start=1)))
    result = process(doc, policy="all_cheap", cheap=["text_layer"], pages={1})
    assert result.chunks
    assert not any(c.furniture for c in result.chunks)


def _read_box(y0: float, turn: Literal[0, 90, 180, 270]) -> BBox:
    """A caixa de uma linha larga à altura `y0` da leitura, no sistema da imagem."""
    return BBox(x0=0.1, y0=y0, x1=0.9, y1=y0 + 0.02).unturned(turn)


def _line(page: int, text: str, y0: float, turn: Literal[0, 90, 180, 270]) -> Chunk:
    return Chunk.make(make_page(page), _read_box(y0, turn), "ocr", text, turn=turn)


@pytest.mark.parametrize("turn", [90, 180, 270])
def test_a_page_read_sideways_marks_furniture_as_read_and_not_as_scanned(turn):
    """O cabeçalho e o rodapé repetidos ficam marcados; o rótulo repetido no meio da leitura, não.

    Na imagem, toda linha dessa página é alta, e parece a tarja da margem.
    """
    pages = {
        page: [
            _line(page, "TRIBUNAL DE JUSTICA", 0.05, turn),
            _line(page, f"Corpo proprio {name}", 0.3, turn),
            _line(page, "Recebido em:", 0.5, turn),
            _line(page, f"Assinado por {name}", 0.7, turn),
            _line(page, "Comarca da Capital", 0.95, turn),
        ]
        for page, name in enumerate(("Alfa", "Beta"))
    }
    assert _marked(pages)[0] == {"TRIBUNAL DE JUSTICA", "Comarca da Capital"}


def test_a_checkbox_mark_repeated_in_the_middle_of_the_page_is_not_a_margin_strip():
    """O `x` de uma caixa de seleção é mais alto que largo, mas uma letra só não tem direção."""
    mark = BBox(x0=0.30, y0=0.40, x1=0.31, y1=0.412)
    pages = {
        page: [
            _line(page, f"Cabecalho {name}", 0.05, 0),
            _line(page, f"Motivo da devolucao {name}", 0.3, 0),
            Chunk.make(make_page(page), mark, "ocr", "x"),
            _line(page, f"Assinatura {name}", 0.6, 0),
        ]
        for page, name in enumerate(("Ana", "Bruno"))
    }
    assert not any(c.furniture for chunks in mark_furniture(pages).values() for c in chunks)


def test_a_tall_letter_of_one_page_does_not_break_the_header_below_it():
    """Uma letra solta acima do cabeçalho, alta como um glifo, não é linha própria da página."""
    pages = {
        page: [
            _line(page, "TRIBUNAL DE JUSTICA", 0.05, 0),
            _line(page, f"Corpo proprio {name}", 0.3, 0),
        ]
        for page, name in enumerate(("Alfa", "Beta"))
    }
    pages[0].append(Chunk.make(make_page(0), BBox(x0=0.5, y0=0.01, x1=0.505, y1=0.025), "ocr", "l"))
    marked = {c.text for c in mark_furniture(pages)[0] if c.furniture}
    assert marked == {"TRIBUNAL DE JUSTICA"}


def test_a_line_of_the_layer_stays_at_its_edge_on_a_page_read_sideways():
    """A linha própria no alto da leitura girada não interrompe a tarja no alto da camada."""
    pages = {
        page: [
            _line(page, f"Linha propria {name}", 0.01, 90),
            _line(page, "Tarja da camada", 0.03, 0),
        ]
        for page, name in enumerate(("Alfa", "Beta"))
    }
    assert _marked(pages)[0] == {"Tarja da camada"}


def _statement(page: int, names: Sequence[str]) -> list[Chunk]:
    """Uma folha de demonstrativo: cabeçalho, título, uma linha por nome e o rodapé."""
    return [
        _line(page, "TRIBUNAL DE JUSTICA", 0.02, 0),
        _line(page, "Demonstrativo do calculo", 0.1, 0),
        *(_line(page, f"Credor {name}", 0.3 + 0.05 * i, 0) for i, name in enumerate(names)),
        _line(page, f"Pagina {page + 1}", 0.95, 0),
    ]


def _marked(pages: Mapping[int, Sequence[Chunk]]) -> dict[int, set[str]]:
    return {p: {c.text for c in cs if c.furniture} for p, cs in mark_furniture(pages).items()}


_MARGIN = BBox(x0=0.96, y0=0.1, x1=0.98, y1=0.9)
_FIRST, _SECOND = ("Alfa", "Beta", "Gama"), ("Delta", "Epsilon", "Zeta")


def test_a_page_repeated_in_the_file_keeps_its_body():
    """A página e a cópia não provam o elemento fixo uma da outra, nem com a margem diferente."""
    signers = ("Alfa", "Beta", "Gama", "Delta")
    pages = {
        p: [
            *_statement(p, (_FIRST, _SECOND)[p % 2]),
            Chunk.make(make_page(p), _MARGIN, "ocr", f"Assinado por {signers[p]}"),
        ]
        for p in range(4)
    }
    for page, marked in _marked(pages).items():
        assert marked == {"TRIBUNAL DE JUSTICA", "Demonstrativo do calculo", f"Pagina {page + 1}"}


def test_pages_that_are_all_copies_of_each_other_keep_their_furniture():
    """Sem página diferente, a cópia não se reconhece: a peça só de anexos fica com a folha."""
    pages = {
        p: [_line(p, "TRIBUNAL DE JUSTICA", 0.02, 0), _line(p, f"fls. {p + 10}", 0.95, 0)]
        for p in range(3)
    }
    assert _marked(pages) == {p: {"TRIBUNAL DE JUSTICA", f"fls. {p + 10}"} for p in range(3)}


def test_pages_with_only_the_margin_strip_still_mark_it():
    """Duas páginas sem linha horizontal com letra não são cópia uma da outra."""
    pages = {p: [Chunk.make(make_page(p), _MARGIN, "ocr", "Assinado por Alfa")] for p in range(2)}
    assert _marked(pages) == {0: {"Assinado por Alfa"}, 1: {"Assinado por Alfa"}}


def test_a_blank_page_keeps_its_furniture():
    """A folha só com cabeçalho e rodapé está contida nas outras, e continua marcada."""
    pages = {0: _statement(0, _FIRST), 1: _statement(1, ()), 2: _statement(2, _SECOND)}
    assert _marked(pages)[1] == {"TRIBUNAL DE JUSTICA", "Demonstrativo do calculo", "Pagina 2"}


# ── A leitura cara passa pelas mesmas verificações ───────────────────────────


def _strong_outcome(cheap_text: str, strong_text: str, policy, scanned_doc):
    cheap = _Says("cheap", {0: cheap_text})
    strong = _Says("strong", {0: strong_text})
    return process(scanned_doc, cheap=[cheap], strong=strong, policy=policy, pages={0})


def test_a_costly_line_that_loses_a_valid_value_is_refused_and_the_cheap_line_stays(scanned_doc):
    """Consertou o valor que falhou, mas perdeu o CPF que conferia: não entra."""
    result = _strong_outcome(
        "CPF 529.982.247-25 e valor R$ 1,170,00", "valor R$ 1.170,00", "evidence", scanned_doc
    )
    assert [c.source for c in result.chunks] == ["cheap"]
    assert result.spent.lines_strong_rejected == 1
    assert any("perdeu CPF" in s for s in result.decisions[0].steps)


def test_a_refused_costly_line_with_another_amount_is_a_doubt_beside_the_cheap_line(scanned_doc):
    """Dois valores bem escritos e diferentes: fica a barata, e a cara fica ao lado como dúvida."""
    from docaudit import Document
    from docaudit.policies import AllStrong

    class ReadThenStrong(AllStrong):
        needs_reads = True

    result = _strong_outcome(
        "Valor da causa R$ 1.284,56", "Valor da causa R$ 1.234,56", ReadThenStrong(), scanned_doc
    )
    assert [c.source for c in result.chunks] == ["cheap"]
    (other,) = result.others
    assert (other.reading.source, other.same, other.replaced) == ("strong", False, False)
    assert (other.check, other.value) == ("valor em reais", "1.284,56")
    with Document(scanned_doc) as session:
        (doubt,) = session.doubts(result)
    assert (doubt.chunk.id, doubt.check, doubt.value) == (
        result.chunks[0].id,
        "valor em reais",
        "1.284,56",
    )


def test_a_refused_costly_line_with_another_valid_id_names_the_field_and_the_printed_value(
    scanned_doc,
):
    """A dúvida traz o nome do campo e o valor como a linha barata o imprime."""
    from docaudit.policies import CPF, AllStrong, FailsCheck

    class ReadThenStrong(AllStrong):
        needs_reads = True
        checks = (FailsCheck(CPF),)

    result = _strong_outcome(
        "CPF 529.982.247-25", "CPF 111.444.777-35", ReadThenStrong(), scanned_doc
    )
    assert [c.source for c in result.chunks] == ["cheap"]
    (other,) = result.others
    assert (other.check, other.value) == ("CPF", "529.982.247-25")


def test_a_refused_costly_line_beside_a_failing_line_is_listed_once(scanned_doc):
    """Na linha que falha, a dúvida já existe: a linha cara fica ao lado uma vez, sem `check`."""
    result = _strong_outcome(
        "CPF 529.982.247-26 valor R$ 1.284,56",
        "CPF 529.982.247-25 valor R$ 1.234,56",
        "evidence",
        scanned_doc,
    )
    assert [c.source for c in result.chunks] == ["cheap"]
    (other,) = result.others
    assert (other.reading.source, other.check, other.value) == ("strong", None, None)


def test_a_costly_line_that_reads_the_decimal_comma_as_a_point_is_refused(scanned_doc):
    """Na tabela, o R$ fica na linha de cima: o valor sem símbolo também conta."""
    result = _strong_outcome(
        "CPF 529.982.247-26 15.062,39", "CPF 529.982.247-25 15.062.39", "evidence", scanned_doc
    )
    assert [c.source for c in result.chunks] == ["cheap"]
    assert any("vírgula decimal" in s for s in result.decisions[0].steps)


def test_the_same_invalid_value_in_the_costly_read_does_not_prove_a_printed_error(scanned_doc):
    """O leitor caro não é declarado de outra família: o padrão é o mesmo PP-OCR."""
    result = _strong_outcome("CPF 529.982.247-26", "CPF 529.982.247-26", "evidence", scanned_doc)
    assert [c.source for c in result.chunks] == ["cheap"]
    assert any("leu o mesmo valor inválido" in s for s in result.decisions[0].steps)
    assert not any("erro do documento" in s for s in result.decisions[0].steps)
    [cpf] = result.entities
    assert cpf.state is EntityState.FAILED
    assert cpf.printed is None


def test_a_valid_value_in_place_from_the_costly_read_replaces_the_cheap_line(scanned_doc):
    result = _strong_outcome("CPF 529.982.247-26", "CPF 529.982.247-25", "evidence", scanned_doc)
    assert [c.source for c in result.chunks] == ["strong"]
    assert result.spent.lines_strong_rejected == 0
    [replaced] = result.others
    assert replaced.replaced
    assert not replaced.same
    assert replaced.line == result.chunks[0].id
    assert (replaced.reading.source, replaced.reading.text) == ("cheap", "CPF 529.982.247-26")


def test_a_costly_line_with_the_same_text_leaves_no_replaced_reading(scanned_doc):
    """A linha relida com o mesmo texto não vai para `others`."""
    result = _strong_outcome("texto limpo", "texto limpo", "all_strong", scanned_doc)
    assert [c.source for c in result.chunks] == ["strong"]
    assert result.others == ()


def test_a_costly_read_with_the_comma_and_the_same_digits_repairs_a_bare_amount(scanned_doc):
    """Sem `R$` na linha, a vírgula no lugar do ponto, com os mesmos dígitos, explica a falha."""
    result = _strong_outcome("15.062.39", "15.062,39", "evidence", scanned_doc)
    assert [c.source for c in result.chunks] == ["strong"]
    assert result.spent.lines_strong_rejected == 0


def test_a_renamed_amount_check_keeps_the_bare_amount_rule(scanned_doc):
    """A cópia de `AMOUNT_BRL` com outro nome conserta o valor sem `R$` como o original."""
    import dataclasses

    from docaudit.policies import AMOUNT_BRL, EvidenceRouter, FailsCheck

    valor = dataclasses.replace(AMOUNT_BRL, name="valor")
    policy = EvidenceRouter([FailsCheck(valor)])
    result = _strong_outcome("15.062.39", "15.062,39", policy, scanned_doc)
    assert [c.source for c in result.chunks] == ["strong"]
    assert result.spent.lines_strong_rejected == 0


def test_without_an_amount_check_a_bare_amount_refuses_nothing(scanned_doc):
    """Sem verificação de valor em reais pedida, o número com vírgula não segura a linha barata."""
    from docaudit.policies import AllStrong

    class ReadThenStrong(AllStrong):
        needs_reads = True

    cheap = _Says("cheap", {0: "Valor da causa R$ 1.284,56"})
    strong = _Says("strong", {0: "Valor da causa R$ 1.234,56"})
    result = process(
        scanned_doc, cheap=[cheap], strong=strong, policy=ReadThenStrong(), entities=[CPF]
    )
    assert [c.source for c in result.chunks] == ["strong"]
    assert result.spent.lines_strong_rejected == 0


def test_a_costly_read_with_other_digits_does_not_repair_a_bare_amount(scanned_doc):
    result = _strong_outcome("15.062.39", "15.062,89", "evidence", scanned_doc)
    assert [c.source for c in result.chunks] == ["cheap"]
    assert any("não explicou" in s for s in result.decisions[0].steps)


def test_a_costly_read_that_explains_nothing_is_refused(scanned_doc):
    result = _strong_outcome("CPF 529.982.247-26", "texto sem o valor", "evidence", scanned_doc)
    assert [c.source for c in result.chunks] == ["cheap"]
    assert any("não explicou" in s for s in result.decisions[0].steps)


class _OverLayer:
    """Leitor de pixels que devolve as linhas da camada oculta no lugar delas, trocando textos."""

    external = False
    output_version = "v1"
    name = "pixels"

    def __init__(self, swaps: dict[str, str]):
        self.swaps = swaps

    def read(self, view):
        view.image()
        return [
            Chunk.make(view.page, line.bbox, self.name, self.swaps.get(line.text) or line.text)
            for line in view.text_lines()
        ]


def test_the_hidden_layer_reading_another_amount_is_a_doubt_and_the_reading_stays():
    """O valor em reais não tem dígito: a camada oculta que lê outro número aponta a linha."""
    from docaudit import Document

    doc = make_scanned_pdf(["Total R$ 1.234,56", "Saldo R$ 10,00", "Processo encerrado"])
    reader = _OverLayer({"Total R$ 1.234,56": "Total R$ 1.284,56"})
    with Document(doc, cheap=[reader]) as session:
        result = session.read(policy="all_cheap")
        assert [c.text for c in result.chunks] == [
            "Total R$ 1.284,56",
            "Saldo R$ 10,00",
            "Processo encerrado",
        ], "a leitura não muda"
        (other,) = result.others
        assert (other.reading.text, other.same) == ("Total R$ 1.234,56", False)
        (doubt,) = session.doubts(result)
        assert (doubt.check, doubt.value, doubt.chunk.text) == (
            "valor em reais",
            "1.284,56",
            "Total R$ 1.284,56",
        )
    trusted = process(doc, cheap=["text_layer", reader], trust_layer="always")
    assert trusted.others == (), "com a camada como leitura, não há outra família"
    unchecked = process(doc, cheap=[reader], policy="all_cheap", entities=[CPF])
    assert unchecked.others == (), "sem verificação de valor em reais, não há o que comparar"


def test_a_confirmed_id_only_the_hidden_layer_read_takes_the_place_of_the_pixel_line():
    """O id que confere na camada e que os pixels leram errado troca a linha dos pixels."""
    cpf, cnj = "CPF 529.982.247-25", "Processo 9001087-60.2022.8.26.0390"
    doc = make_scanned_pdf([cpf, cnj, "Total R$ 1.234,56"])
    reader = _OverLayer({cpf: "CPF 529.982.247-2S", "Total R$ 1.234,56": "Total ilegivel"})
    result = process(doc, policy="all_cheap", cheap=[reader])
    assert [(c.text, c.source) for c in result.chunks] == [
        (cpf, "text_layer"),
        (cnj, "pixels"),
        ("Total ilegivel", "pixels"),
    ], "no lugar da linha errada, uma vez; o valor sem dígito fica com os pixels"
    assert [c.reading_order for c in result.chunks] == [0, 1, 2]
    (swap,) = [o for o in result.others if o.replaced]
    assert (swap.line, swap.reading.text) == (result.chunks[0].id, "CPF 529.982.247-2S")
    confirmed = {e.kind for e in result.entities if e.state.value == "confirmed"}
    assert {"CPF", "CNJ"} <= confirmed
    assert any("no lugar de 1 linha" in s for s in result.decisions[0].steps)
    trusted = process(doc, policy="all_cheap", cheap=["text_layer", reader], trust_layer="always")
    assert not any(o.replaced for o in trusted.others), "a camada já é a leitura"


def test_a_layer_value_without_proof_does_not_take_the_place_of_the_pixel_line():
    """O CNPJ com letra e a data com dia da semana conferem sem prova: a linha dos pixels fica."""
    cnpj, date = "CNPJ 18.S36.1S0/0001-58", "segunda-feira, 17/03/2025"
    doc = make_scanned_pdf([cnpj, date])
    reader = _OverLayer({cnpj: "CNPJ 18.236.120/0001-58", date: "segunda-feira, 10/03/2025"})
    result = process(doc, policy="all_cheap", cheap=[reader])
    assert [(c.text, c.source) for c in result.chunks] == [
        ("CNPJ 18.236.120/0001-58", "pixels"),
        ("segunda-feira, 10/03/2025", "pixels"),
    ]


def test_a_short_layer_line_inside_a_wide_pixel_line_does_not_erase_it():
    """A folha da camada dentro do cabeçalho lido pelos pixels entra ao lado, e o cabeçalho fica."""
    (page,) = load_pages(make_scanned_pdf(["x"]))
    header = Chunk.make(
        page, BBox(x0=0.05, y0=0.02, x1=0.95, y1=0.05), "pixels", "PODER JUDICIARIO fls. 103"
    )
    fls = Chunk.make(page, BBox(x0=0.45, y0=0.02, x1=0.55, y1=0.05), "text_layer", "fls. 103")
    out, others = _in_place_of_pixels(page, [header], [fls], [])
    assert [c.text for c in out] == ["fls. 103", "PODER JUDICIARIO fls. 103"]
    assert others == []
    narrow = header.model_copy(update={"bbox": BBox(x0=0.46, y0=0.02, x1=0.54, y1=0.05)})
    out, others = _in_place_of_pixels(page, [narrow], [fls], [])
    assert [c.text for c in out] == ["fls. 103"], "a linha dos pixels que a da camada cobre sai"
    assert [o.reading.text for o in others] == ["PODER JUDICIARIO fls. 103"]


def test_layer_lines_with_no_pixel_line_under_them_keep_their_own_order():
    """As colunas da tarja na vertical, sem leitura dos pixels, entram na ordem em que casaram."""
    (page,) = load_pages(make_scanned_pdf(["x"]))
    body = Chunk.make(page, BBox(x0=0.1, y0=0.5, x1=0.8, y1=0.52), "pixels", "corpo")
    first = Chunk.make(page, BBox(x0=0.95, y0=0.1, x1=0.97, y1=0.9), "text_layer", "um")
    second = Chunk.make(page, BBox(x0=0.97, y0=0.1, x1=0.99, y1=0.9), "text_layer", "dois")
    out, _ = _in_place_of_pixels(page, [body], [second, first], [])
    assert [c.text for c in out] == ["dois", "um", "corpo"]
    assert [c.reading_order for c in out] == [0, 1, 2]


def test_spans_say_where_each_value_is_in_its_lines_only_when_asked():
    """Com `spans`, o valor sai com começo e fim no texto das linhas dele, também quando quebra."""
    doc = make_pdf(_stamped("Requerente CPF 529.982.247-25 e valor R$", "4.000,00 a receber"))
    plain = process(doc, policy="all_cheap", cheap=["text_layer"])
    assert all(e.span is None for e in plain.entities), "desligado por omissão"
    result = process(doc, policy="all_cheap", cheap=["text_layer"], spans=True)
    lines = {c.id: c.text for c in result.chunks}
    assert result.run is not None
    assert result.run.spans
    for entity in result.entities:
        assert entity.span is not None
        start, end = entity.span
        text = "\n".join(lines[i] for i in entity.chunk_ids)
        assert " ".join(text[start:end].split()) == entity.value
    amount = next(e for e in result.entities if e.kind == "valor em reais")
    assert len(amount.chunk_ids) == 2, "o valor que quebra entre linhas"


def test_the_stamp_drawn_in_sight_over_a_scan_is_read_from_the_layer():
    """A camada da digitalização não é a leitura, mas a tarja e a folha à vista por cima dela
    são texto exato: entram no lugar do que os pixels leram ali, como texto composto."""
    strip = _strip(_OWN, "AbCd1234")
    body = [f"Processo {_OWN}", "segunda linha", "terceira linha", "quarta linha", "quinta linha"]
    doc = make_scanned_pdf(body, stamped=(*strip, "fls. 12"))
    reader = _OverLayer({strip[0]: "Este documento e copla do orlginal", strip[1]: "Para confenr"})
    result = process(doc, policy="all_cheap", cheap=[reader], stamps=_ESAJ)
    page = result.pages[0]
    assert page.substrate.value == "searchable_scan"
    assert page.stamp is not None
    assert page.stamp.code == "AbCd1234"
    layer = [c for c in result.chunks if c.source == "text_layer"]
    assert [c.text for c in layer] == [*strip, "fls. 12"], "o corpo segue dos pixels"
    assert all(c.inked and page.composes(c) for c in layer)
    pixels = [c for c in result.chunks if c.source == "pixels"]
    assert pixels[0].text == body[0]
    assert not any(c.inked is not None or page.composes(c) for c in pixels)
    sources = {c.id: c.source for c in result.chunks}
    own = {sources[e.chunk_ids[0]]: e for e in result.entities if e.value == _OWN}
    assert set(own) == {"text_layer", "pixels"}
    assert "composed_text" in [v.kind for v in result.evidence(own["text_layer"])]
    assert "composed_text" not in [v.kind for v in result.evidence(own["pixels"])]
    folha = next(e for e in result.entities if e.kind == "folha")
    assert "composed_text" in [v.kind for v in result.evidence(folha)]


def test_under_always_only_the_inked_lines_of_a_scan_are_composed_text():
    """Lida como está, a camada oculta é de um motor, a tarja que ela traz inclusive: foi lida
    dos pixels de uma cópia. A linha desenhada à vista por cima da imagem é composta."""
    strip = _strip(_OWN, "AbCd1234")
    body = ["corpo da peticao", "segunda linha", "terceira linha", "quarta linha", *strip]
    doc = make_scanned_pdf(body, stamped=["RECEBIDO EM 12/03/2024"])
    result = process(
        doc, policy="all_cheap", cheap=["text_layer"], trust_layer="always", stamps=_ESAJ
    )
    page = result.pages[0]
    assert page.substrate.value == "searchable_scan"
    assert page.stamp is not None
    lines = {c.text: c for c in result.chunks}
    assert not any(page.composes(lines[t]) for t in body)
    assert lines[strip[0]].inked is False
    overlay = lines["RECEBIDO EM 12/03/2024"]
    assert overlay.inked
    assert page.composes(overlay)


class _SidewaysOCR(FakeOCR):
    """Uma leitura barata de página de lado, com um CPF inválido entre as linhas."""

    name = "ocr"

    def __init__(self, turn: Literal[90, 180, 270]):
        super().__init__()
        self.turn: Literal[90, 180, 270] = turn

    def read(self, view):
        self.calls += 1
        view.image()
        return [
            Chunk.make(
                view.page,
                _read_box(y0, self.turn),
                self.name,
                text,
                reading_order=i,
                turn=self.turn,
            )
            for i, (text, y0) in enumerate((("CPF 529.982.247-27", 0.2), ("Valor R$ 10,00", 0.4)))
        ]


@pytest.mark.parametrize("turn", [90, 270])
@pytest.mark.parametrize("reread", ["region", "page"])
def test_a_page_read_sideways_is_reread_upright_and_the_line_keeps_the_turn(reread, turn, tmp_path):
    """O leitor caro vê o que a barata viu em pé, e a caixa da linha volta ao sistema da imagem."""
    doc = make_scanned_pdf(pixels=(600, 800))
    vlm = _RecordingVLM(text="CPF 529.982.247-25 Valor R$ 10,00")
    cache = ModelCallCache(tmp_path / "c.sqlite")
    kwargs = {"policy": "evidence", "cheap": [_SidewaysOCR(turn)], "strong": vlm, "cache": cache}
    result = process(doc, reread=reread, **kwargs)

    assert vlm.calls == 1
    dimensions = vlm.views[0].page.dimensions
    assert dimensions.width_px > dimensions.height_px, "o recorte e a página chegam em pé"
    strong = next(c for c in result.chunks if c.source == vlm.name)
    assert strong.turn == turn
    if reread == "region":
        expected = _read_box(0.2, turn)
        assert strong.bbox.x1 - strong.bbox.x0 < strong.bbox.y1 - strong.bbox.y0
        assert strong.bbox.intersection(expected) == pytest.approx(expected.area, rel=0.1)
        assert strong.reading_order is None
    else:
        assert strong.reading_order == 0, "a página inteira tem a ordem do leitor"

    again = process(doc, reread=reread, **kwargs)
    assert vlm.calls == 1, "a releitura em pé vem do cache"
    assert [c.id for c in again.chunks] == [c.id for c in result.chunks]
    cache.close()


@pytest.mark.parametrize("reread", ["region", "page"])
def test_a_page_read_upside_down_is_reread_upright_and_the_line_keeps_the_turn(reread):
    """A meia-volta não deita a página: o leitor caro a vê com as mesmas medidas, girada."""
    doc = make_scanned_pdf(pixels=(600, 800))
    vlm = _RecordingVLM(text="CPF 529.982.247-25 Valor R$ 10,00")
    result = process(doc, reread=reread, policy="evidence", cheap=[_SidewaysOCR(180)], strong=vlm)

    assert vlm.calls == 1
    assert vlm.views[0].turn == 180
    dimensions = vlm.views[0].page.dimensions
    strong = next(c for c in result.chunks if c.source == vlm.name)
    assert strong.turn == 180
    if reread == "page":
        assert dimensions.width_px < dimensions.height_px, "a folha continua em pé"
    else:
        assert dimensions.width_px > dimensions.height_px, "o recorte da linha continua deitado"
        expected = _read_box(0.2, 180)
        assert strong.bbox.intersection(expected) == pytest.approx(expected.area, rel=0.1)


@pytest.mark.parametrize("turn", [90, 180, 270])
@pytest.mark.parametrize("reread", ["region", "page"])
def test_a_stored_reading_serves_a_turned_page_as_the_reader_did(reread, turn):
    """As linhas do leitor caro, guardadas e servidas por `StoredRead`, voltam iguais à página."""
    doc = make_scanned_pdf(pixels=(600, 800))
    vlm = FakeVLM(text="CPF 529.982.247-25 Valor R$ 10,00")
    direct = process(doc, reread=reread, policy="evidence", cheap=[_SidewaysOCR(turn)], strong=vlm)
    kept = [c for c in direct.chunks if c.source == vlm.name]
    stored = StoredRead(vlm.name, "1", lambda page: kept if page.index == 0 else None)
    served = process(
        doc, reread=reread, policy="evidence", cheap=[_SidewaysOCR(turn)], strong=stored
    )
    again = [c for c in served.chunks if c.source == vlm.name]

    assert kept
    assert vlm.calls == 1, "a leitura guardada não chama o leitor"
    assert again == kept, "o mesmo id, a mesma caixa, o mesmo giro"


def test_a_stored_reading_first_in_the_cascade_leaves_the_unstored_page_to_the_next_reader():
    """Sem linhas guardadas para a página, o leitor seguinte da cascata barata a lê."""
    ocr = FakeOCR()
    stored = StoredRead("guardado", "1", lambda page: None)
    result = process(make_scanned_pdf(pixels=(600, 800)), policy="all_cheap", cheap=[stored, ocr])

    assert ocr.calls == 1
    assert {c.source for c in result.chunks} == {ocr.name}


def test_the_time_cap_leaves_the_pages_it_reaches_with_the_cheap_read(scanned_doc):
    """Cinco páginas escaladas, um teto já vencido: nenhuma vai ao leitor caro, e a decisão fica."""
    vlm = FakeVLM()
    result = process(
        scanned_doc,
        policy="evidence",
        budget=Budget(max_seconds=1e-9),
        cheap=[FakeOCR()],
        strong=vlm,
    )
    assert vlm.calls == 0
    assert result.spent.pages_strong == 0
    assert sum(d.tier is Tier.STRONG for d in result.decisions) == 5, "o veredito da política fica"
    assert all("teto de tempo" in d.steps[-1] for d in result.decisions if d.tier is Tier.STRONG)
    assert result.run is not None
    assert result.run.budget.max_seconds == 1e-9


def test_a_page_the_time_cap_deferred_still_gets_its_cheap_read(scanned_doc):
    """`all_strong` dispensa a leitura barata; com o teto vencido, a página ainda vai ao barato."""
    vlm = FakeVLM()
    result = process(
        scanned_doc,
        policy="all_strong",
        budget=Budget(max_seconds=1e-9),
        cheap=[FakeOCR()],
        strong=vlm,
    )
    assert vlm.calls == 0
    assert result.spent.pages_strong == 0
    assert result.spent.pages_cheap == 5
    assert {c.source for c in result.chunks} == {FakeOCR.name}
    assert not any(d.incomplete for d in result.decisions)


def test_a_raster_floor_outside_the_unit_interval_is_refused(scanned_doc):
    with pytest.raises(ValueError, match="min_raster_fraction"):
        process(scanned_doc, min_raster_fraction=1.5)


def test_without_a_time_cap_every_escalated_page_is_read(scanned_doc):
    vlm = FakeVLM()
    process(
        scanned_doc,
        policy="evidence",
        budget=Budget(max_seconds=3600),
        cheap=[FakeOCR()],
        strong=vlm,
    )
    assert vlm.calls == 5


def test_a_raster_below_the_floor_is_not_sent_to_the_pixel_reader():
    """O logotipo fica em `Page.unread`, sem linha; a página fica com a camada numa leitura só."""
    reader = _SeesTheCrop()
    doc = make_scanned_pdf(["acima"], render_mode=0, raster_box=(0.1, 0.4, 0.3, 0.5), text_y=780)

    result = process(
        doc, policy="all_cheap", cheap=["text_layer", reader], min_raster_fraction=0.05
    )

    assert reader.seen == [], "o recorte abaixo do piso não é lido"
    assert [c.source for c in result.chunks] == ["text_layer"]
    assert len(result.pages[0].unread) == 1, "o raster continua declarado"
    assert result.run is not None
    assert result.run.min_raster_fraction == 0.05


def test_the_default_floor_reads_every_raster():
    reader = _SeesTheCrop()
    doc = make_scanned_pdf(["acima"], render_mode=0, raster_box=(0.1, 0.4, 0.3, 0.5), text_y=780)
    process(doc, policy="all_cheap", cheap=["text_layer", reader])
    assert len(reader.seen) == 1


def test_a_stamp_format_with_a_timezone_gives_an_aware_time():
    from dataclasses import replace
    from zoneinfo import ZoneInfo

    with_tz = replace(ESAJ_STAMP, tz="America/Sao_Paulo")
    doc = make_pdf(_stamped("Peticao inicial", *_strip(_OWN, "AbCd1234")))

    naive = (
        process(doc, policy="all_cheap", cheap=["text_layer"], stamps=[ESAJ_STAMP]).pages[0].stamp
    )
    aware = process(doc, policy="all_cheap", cheap=["text_layer"], stamps=[with_tz]).pages[0].stamp

    assert naive is not None
    assert aware is not None
    assert naive.at is not None
    assert aware.at is not None
    assert naive.at.tzinfo is None
    assert aware.at.tzinfo == ZoneInfo("America/Sao_Paulo")
    assert aware.at.replace(tzinfo=None) == naive.at, "a hora impressa é a mesma; só o fuso entra"


def test_an_unknown_timezone_is_refused_when_the_format_is_built():
    from dataclasses import replace

    with pytest.raises(ValueError, match="fuso"):
        replace(ESAJ_STAMP, tz="Brasil/Capital")


def test_pieces_group_consecutive_pages_by_stamp_code():
    doc = make_pdf(
        _stamped("Peticao inicial", *_strip(_OWN, "AbCd1234")),
        _stamped("Pagina dois da peticao", *_strip(_OWN, "AbCd1234")),
        _stamped("Documento", *_strip(_OWN, "EfGh5678")),
        _stamped("Folha sem tarja"),
        _stamped("Outra folha sem tarja"),
        _stamped("Decisao", *_strip(_OWN, "AbCd1234")),
    )
    result = process(doc, policy="all_cheap", cheap=["text_layer"], stamps=_ESAJ)
    pieces = result.pieces()

    assert [(p.code, p.pages) for p in pieces] == [
        ("AbCd1234", (0, 1)),
        ("EfGh5678", (2,)),
        (None, (3, 4)),
        ("AbCd1234", (5,)),
    ]
    assert [p.index for p in pieces] == [0, 1, 2, 3]
    assert pieces[0].stamp is not None
    assert pieces[0].stamp.code == "AbCd1234"
    assert pieces[2].stamp is None


class _Boxes:
    """Um leitor que devolve linhas com as caixas dadas, como um OCR as detecta."""

    name = "boxes"
    external = False
    output_version = "1"

    def __init__(
        self,
        lines: list[tuple[str, tuple[float, float, float, float]]],
        upside_down: frozenset[str] = frozenset(),
    ) -> None:
        self.lines = lines
        self.upside_down = upside_down

    def read(self, view):
        return [
            Chunk.make(
                view.page,
                BBox(x0=x0, y0=y0, x1=x1, y1=y1),
                self.name,
                text,
                reading_order=n,
                turn=180 if text in self.upside_down else 0,
            )
            for n, (text, (x0, y0, x1, y1)) in enumerate(self.lines)
        ]


def test_records_group_lines_into_rows_and_blocks_by_geometry():
    """Duas células na mesma altura são uma fileira; um vão maior que a entrelinha separa blocos."""
    reader = _Boxes(
        [
            ("Nome", (0.10, 0.100, 0.30, 0.115)),
            ("Valor", (0.50, 0.101, 0.70, 0.116)),
            ("ALFA LTDA", (0.10, 0.120, 0.30, 0.135)),
            ("R$ 10,00", (0.50, 0.120, 0.70, 0.135)),
            ("Paragrafo isolado, uma linha so.", (0.10, 0.300, 0.80, 0.315)),
            ("Segunda linha do paragrafo.", (0.10, 0.320, 0.60, 0.335)),
        ]
    )
    result = process(make_scanned_pdf(), policy="all_cheap", cheap=[reader])
    records = result.records()

    assert [r.rows for r in records] == [
        (("Nome", "Valor"), ("ALFA LTDA", "R$ 10,00")),
        (("Paragrafo isolado, uma linha so.",), ("Segunda linha do paragrafo.",)),
    ]
    assert [r.ref for r in records] == ["p0:b0", "p0:b1"]
    assert [r.tabular for r in records] == [True, False]
    assert records[0].text == "Nome | Valor\nALFA LTDA | R$ 10,00"
    assert len(records[0].chunk_ids) == 4
    assert records[0].bbox.y1 <= records[1].bbox.y0, "os blocos saem de cima para baixo"
    assert len(result.records(gap=100.0)) == 1, "um vão folgado junta a página num bloco"


def test_records_of_a_page_read_upside_down_follow_the_reading_and_keep_upright_lines_apart():
    """O corpo de cabeça para baixo sai em fileiras na ordem em que é lido; o rodapé em pé, à parte.

    Na imagem, a primeira fileira lida é a de baixo, e a célula da esquerda é a da direita.
    """
    reader = _Boxes(
        [
            ("Carimbo em pe", (0.30, 0.790, 0.70, 0.805)),
            ("R$ 10,00", (0.30, 0.780, 0.50, 0.795)),
            ("ALFA LTDA", (0.70, 0.780, 0.90, 0.795)),
            ("Valor", (0.30, 0.800, 0.50, 0.815)),
            ("Nome", (0.70, 0.800, 0.90, 0.815)),
        ],
        upside_down=frozenset({"R$ 10,00", "ALFA LTDA", "Valor", "Nome"}),
    )
    result = process(make_scanned_pdf(), policy="all_cheap", cheap=[reader])
    records = result.records()

    assert [r.rows for r in records] == [
        (("Nome", "Valor"), ("ALFA LTDA", "R$ 10,00")),
        (("Carimbo em pe",),),
    ]


def test_each_decision_carries_the_seconds_of_the_stages_that_touched_its_page(scanned_doc):
    vlm = FakeVLM()
    result = process(scanned_doc, policy="evidence", cheap=[FakeOCR()], strong=vlm)
    for decision in result.decisions:
        assert decision.seconds["cheap"] >= 0.0
        assert ("strong" in decision.seconds) == (decision.tier is Tier.STRONG)
    assert "confirm" not in result.decisions[0].seconds, "sem confirm= nem camada, a etapa não toca"


def _merged_cell_table(cell: bool):
    """Seis credores com valor, cada um numa fileira; com `cell`, uma categoria mesclada ao lado."""
    lines = [("MATERIA PRIMA", (0.01, 0.30, 0.04, 0.38))] if cell else []
    for i in range(6):
        y = 0.30 + i * 0.0125
        lines += [
            (f"CREDOR {i}", (0.05, y, 0.30, y + 0.012)),
            (f"{i}.000,00", (0.80, y, 0.95, y + 0.012)),
        ]
    return process(make_scanned_pdf(), policy="all_cheap", cheap=[_Boxes(lines)])


def test_a_merged_cell_does_not_chain_the_rows_it_spans():
    rows = [row for record in _merged_cell_table(cell=True).records() for row in record.rows]
    for i in range(6):
        assert (f"CREDOR {i}", f"{i}.000,00") in rows, f"o credor {i} numa fileira dele"
    assert ("MATERIA PRIMA",) in rows, "a célula mesclada fica numa fileira sozinha"


def test_a_table_without_a_merged_cell_keeps_its_rows():
    rows = [row for record in _merged_cell_table(cell=False).records() for row in record.rows]
    assert rows == [(f"CREDOR {i}", f"{i}.000,00") for i in range(6)]


def test_a_tall_vertical_line_in_the_margin_does_not_join_the_text_rows():
    """A tarja vertical cobre a página inteira; as linhas do texto continuam uma por fileira."""
    lines = [("Documento assinado digitalmente", (0.95, 0.10, 0.96, 0.90))]
    lines += [
        (f"linha {i} do texto", (0.10, 0.12 + i * 0.03, 0.80, 0.135 + i * 0.03)) for i in range(5)
    ]
    result = process(make_scanned_pdf(), policy="all_cheap", cheap=[_Boxes(lines)])
    rows = [row for record in result.records() for row in record.rows]
    assert [r for r in rows if r[0].startswith("linha")] == [
        (f"linha {i} do texto",) for i in range(5)
    ]


class _LeavesUnread:
    """Um leitor de pixels que lê `read` linhas e detecta outras `unread` sem conseguir lê-las."""

    name = "leaves-unread"
    external = False
    output_version = "1"

    def __init__(self, read: int, unread: int) -> None:
        self.read_lines, self.unread_lines, self.calls = read, unread, 0

    def read(self, view):
        self.calls += 1
        view.image()
        return Read(
            (
                Chunk.make(
                    view.page,
                    BBox(x0=0.1, y0=0.1 + 0.05 * i, x1=0.9, y1=0.12 + 0.05 * i),
                    self.name,
                    f"linha {i} lida",
                    reading_order=i,
                )
                for i in range(self.read_lines)
            ),
            unread=[
                BBox(x0=0.1, y0=0.5 + 0.05 * i, x1=0.9, y1=0.52 + 0.05 * i)
                for i in range(self.unread_lines)
            ],
        )


def test_a_page_with_more_lines_detected_than_read_is_listed_for_review_and_says_where():
    """Um carimbo lido e o corpo sem leitura: a página não some, sai marcada e com as caixas.

    Nenhum leitor falhou: `incomplete` segue falso, e o motivo é outro.
    """
    result = process(make_scanned_pdf(), policy="all_cheap", cheap=[_LeavesUnread(1, 3)])

    assert [c.text for c in result.chunks] == ["linha 0 lida"]
    assert len(result.pages[0].unread_lines) == 3
    assert result.pages[0].unread_lines[0] == BBox(x0=0.1, y0=0.5, x1=0.9, y1=0.52)
    assert not result.decisions[0].incomplete
    assert not result.decisions[0].failures
    assert result.review() == {0: ("unread_lines",)}
    assert any("sem leitura" in step for step in result.decisions[0].steps)
    assert result.decisions[0].tier is Tier.CHEAP, "sem sinal na política, nada escala"


def test_a_few_unread_lines_on_a_page_that_was_read_do_not_mark_it():
    """A assinatura sem leitura numa página lida é minoria: as caixas ficam, a marca não."""
    result = process(make_scanned_pdf(), policy="all_cheap", cheap=[_LeavesUnread(3, 1)])

    assert len(result.pages[0].unread_lines) == 1
    assert result.review() == {}


def test_a_page_where_nothing_was_read_keeps_the_boxes_of_what_was_detected():
    result = process(make_scanned_pdf(), policy="all_cheap", cheap=[_LeavesUnread(0, 2)])

    assert not result.chunks
    assert len(result.pages[0].unread_lines) == 2
    assert result.review() == {0: ("unread_lines",)}


def test_the_unread_lines_are_served_from_the_cache_as_they_were_read(tmp_path):
    reader = _LeavesUnread(1, 3)
    cache = ModelCallCache(tmp_path / "c.sqlite")
    first = process(make_scanned_pdf(), policy="all_cheap", cheap=[reader], cache=cache)
    again = process(make_scanned_pdf(), policy="all_cheap", cheap=[reader], cache=cache)

    assert reader.calls == 1
    assert again.pages[0].unread_lines == first.pages[0].unread_lines
    assert again.review() == first.review() == {0: ("unread_lines",)}
    cache.close()


def test_evidence_sends_the_page_with_most_lines_unread_to_the_strong_reader():
    """O leitor caro lê a folha inteira, e a marca e as caixas da leitura barata saem."""
    vlm = FakeVLM()
    result = process(make_scanned_pdf(), policy="evidence", cheap=[_LeavesUnread(1, 3)], strong=vlm)

    decision = result.decisions[0]
    assert decision.tier is Tier.STRONG
    assert decision.signals == {"linhas sem leitura": 3}
    assert vlm.name in result.read_by()[0]
    assert result.pages[0].unread_lines == ()
    assert "unread_lines" not in result.review().get(0, ())


def test_without_a_strong_reader_the_page_with_most_lines_unread_stays_marked():
    result = process(make_scanned_pdf(), policy="evidence", cheap=[_LeavesUnread(1, 3)])

    assert result.decisions[0].signals == {"linhas sem leitura": 3}
    assert result.review() == {0: ("unread_lines",)}
    assert len(result.pages[0].unread_lines) == 3


def test_the_unread_lines_of_a_raster_come_back_on_the_page_and_not_over_what_was_read():
    """O leitor do raster deixa duas caixas sem ler: fica a que cai no raster e em nada já lido."""

    class _InTheRaster:
        name = "in-the-raster"
        external = False
        output_version = "1"

        def read(self, view):
            view.image()
            # No recorte: uma caixa no meio do raster, e outra fora dele, na folga.
            return Read(
                unread=[
                    BBox(x0=0.3, y0=0.4, x1=0.7, y1=0.6),
                    BBox(x0=0.0, y0=0.0, x1=0.02, y1=0.01),
                ]
            )

    doc = make_scanned_pdf(["acima"], render_mode=0, raster_box=(0.3, 0.3, 0.7, 0.5), text_y=780)
    result = process(doc, policy="all_cheap", cheap=["text_layer", _InTheRaster()])
    page = result.pages[0]
    (raster,) = page.unread

    assert [c.text for c in result.chunks] == ["acima"]
    (box,) = page.unread_lines
    assert raster.x0 < (box.x0 + box.x1) / 2 < raster.x1
    assert raster.y0 < (box.y0 + box.y1) / 2 < raster.y1
    assert result.review() == {}, "uma caixa sem leitura contra uma linha lida"


def test_a_line_the_strong_reader_turns_inside_a_turned_page_adds_its_turn_to_the_page():
    """A folha chega girada ao leitor caro; a linha que ele ainda gira 180 está em pé na imagem."""

    class _TurnsOneBack(_RecordingVLM):
        def read(self, view):
            self.views.append(view)
            view.image()
            body = BBox(x0=0.1, y0=0.2, x1=0.9, y1=0.22)
            footer = BBox(x0=0.1, y0=0.05, x1=0.9, y1=0.07)
            return [
                Chunk.make(view.page, body, self.name, "CPF 529.982.247-25", reading_order=0),
                Chunk.make(view.page, footer, self.name, "rodape em pe", reading_order=1, turn=180),
            ]

    vlm = _TurnsOneBack()
    result = process(
        make_scanned_pdf(pixels=(600, 800)),
        policy="evidence",
        cheap=[_SidewaysOCR(180)],
        strong=vlm,
    )
    turns = {c.text: c.turn for c in result.chunks if c.source == vlm.name}

    assert vlm.views[0].turn == 180
    assert turns == {"CPF 529.982.247-25": 180, "rodape em pe": 0}


def test_a_strong_reader_that_reads_only_part_of_the_page_leaves_the_rest_unread():
    """O leitor caro leu um bloco no alto: as caixas sem leitura do meio da folha ficam."""
    vlm = FakeVLM(box=BBox(x0=0.0, y0=0.0, x1=1.0, y1=0.3))
    result = process(make_scanned_pdf(), policy="evidence", cheap=[_LeavesUnread(1, 3)], strong=vlm)

    assert vlm.name in result.read_by()[0]
    assert len(result.pages[0].unread_lines) == 3
    assert "unread_lines" in result.review()[0]


def test_a_strong_read_that_is_refused_leaves_the_unread_lines_on_the_page():
    """A linha cara que perde um valor válido da barata é recusada, e não cobre caixa nenhuma."""

    class _WithAValue(_LeavesUnread):
        def read(self, view):
            read = super().read(view)
            line = Chunk.make(
                view.page, BBox(x0=0.1, y0=0.1, x1=0.9, y1=0.12), self.name, "CPF 529.982.247-25"
            )
            return Read([line], unread=read.unread)

    vlm = FakeVLM()
    result = process(make_scanned_pdf(), policy="evidence", cheap=[_WithAValue(1, 3)], strong=vlm)

    assert vlm.calls == 1
    assert vlm.name not in result.read_by()[0], "a leitura sem o CPF foi recusada"
    assert len(result.pages[0].unread_lines) == 3
    assert result.review()[0] == ("unread_lines", "two_readings")


def test_a_region_reread_drops_the_slivers_of_the_neighbouring_lines():
    """O recorte de uma linha leva a borda da vizinha, e o leitor a devolve como linha dele.

    Fica o que cruza a altura do meio da linha pedida: a linha relida, e os
    dois pedaços dela quando o leitor a parte. O pedaço baixo, colado à borda
    de baixo do recorte, é da linha de baixo.
    """

    class _WithSlivers(FakeVLM):
        def read(self, view):
            self.calls += 1
            view.image()
            page = view.page
            return [
                Chunk.make(page, BBox(x0=0.0, y0=0.05, x1=0.45, y1=0.9), self.name, "CPF"),
                Chunk.make(
                    page, BBox(x0=0.5, y0=0.05, x1=1.0, y1=0.9), self.name, "529.982.247-25"
                ),
                Chunk.make(page, BBox(x0=0.0, y0=0.8, x1=0.6, y1=1.0), self.name, "vaior RS io"),
                Chunk.make(page, BBox(x0=0.7, y0=0.93, x1=0.9, y1=1.0), self.name, "--"),
            ]

    doc = make_scanned_pdf(["PODER JUDICIARIO", "CPF 529.982.247-27", "Valor R$ 10,00"])
    result = process(
        doc,
        reread="region",
        policy="evidence",
        cheap=["text_layer"],
        strong=_WithSlivers(),
        trust_layer="always",
    )

    assert sorted(c.text for c in result.chunks if c.source == "fake-vlm") == [
        "529.982.247-25",
        "CPF",
    ]
    assert "Valor R$ 10,00" in {c.text for c in result.chunks}, "a linha de baixo segue a barata"


@pytest.mark.parametrize("turn", [90, 180, 270])
def test_the_other_family_rereads_upright_the_page_the_cheap_read_turned(turn):
    """O leitor de `confirm=` não gira a página sozinho: recebe a folha como a barata a leu."""
    confirm = _RecordingVLM(text="CPF 529.982.247-25")
    confirm.name = "outra-familia"
    process(
        make_scanned_pdf(pixels=(600, 800)),
        policy="evidence",
        cheap=[_SidewaysOCR(turn)],
        confirm=confirm,
    )

    assert [view.turn for view in confirm.views] == [turn]


def test_a_region_reread_of_a_value_broken_over_two_lines_keeps_both_lines():
    """O recorte cobre as duas linhas do valor, e o meio dele cai no vão entre elas.

    Cada linha relida cruza o meio de uma das linhas pedidas, e fica.
    """
    from docaudit.process import _Asked, _on_a_line

    first = BBox(x0=0.1, y0=0.30, x1=0.9, y1=0.32)
    second = BBox(x0=0.1, y0=0.36, x1=0.5, y1=0.38)
    asked = _Asked(0, (first, second))
    page = make_page(0)

    def reread(box: BBox) -> Chunk:
        return Chunk.make(page, box, "strong", "linha relida")

    assert _on_a_line(reread(BBox(x0=0.1, y0=0.298, x1=0.9, y1=0.322)), asked)
    assert _on_a_line(reread(BBox(x0=0.1, y0=0.358, x1=0.5, y1=0.381)), asked)
    assert not _on_a_line(reread(BBox(x0=0.1, y0=0.33, x1=0.9, y1=0.35)), asked), "o vão"
    assert not _on_a_line(reread(BBox(x0=0.1, y0=0.385, x1=0.9, y1=0.40)), asked), "a vizinha"
    sideways = _Asked(90, (first.unturned(90),))
    assert _on_a_line(reread(BBox(x0=0.1, y0=0.298, x1=0.9, y1=0.322).unturned(90)), sideways)


def test_a_cheap_line_spanning_two_strong_lines_gives_way_to_them():
    """O leitor caro devolve linhas, e não blocos: a linha barata que atravessa duas colunas sai.

    O centro dela cai no vão entre as colunas, fora das duas linhas caras, mas
    ela cobre o centro das duas. A linha barata da margem, que ninguém releu, fica.
    """

    class _TwoColumns(FakeVLM):
        def read(self, view):
            self.calls += 1
            view.image()
            page = view.page
            left = BBox(x0=0.05, y0=0.30, x1=0.45, y1=0.32)
            right = BBox(x0=0.55, y0=0.30, x1=0.95, y1=0.32)
            return [
                Chunk.make(page, left, self.name, "coluna da esquerda", reading_order=0),
                Chunk.make(page, right, self.name, "coluna da direita", reading_order=1),
            ]

    class _MostlyUnread(_Boxes):
        """A leitura barata com mais linhas detectadas do que lidas: a página escala inteira."""

        def read(self, view):
            unread = [BBox(x0=0.1, y0=0.6 + 0.03 * i, x1=0.9, y1=0.62 + 0.03 * i) for i in range(3)]
            return Read(super().read(view), unread=unread)

    cheap = _MostlyUnread(
        [
            ("lixo que atravessa as duas colunas", (0.05, 0.298, 0.95, 0.322)),
            ("tarja da margem", (0.97, 0.10, 0.99, 0.90)),
        ]
    )
    result = process(make_scanned_pdf(), policy="evidence", cheap=[cheap], strong=_TwoColumns())

    assert sorted(c.text for c in result.chunks) == [
        "coluna da direita",
        "coluna da esquerda",
        "tarja da margem",
    ]


def _costly(cheap_text: str, strong_text: str, scanned_doc):
    """A página em que um CPF que falha na leitura barata a leva ao leitor caro, que o conserta."""
    return _strong_outcome(
        f"CPF 529.982.247-26 {cheap_text}".strip(),
        f"CPF 529.982.247-25 {strong_text}".strip(),
        "evidence",
        scanned_doc,
    )


def test_a_value_the_cheap_line_also_read_names_the_cheap_reader(scanned_doc):
    """A linha barata saiu, mas trazia o mesmo valor: são duas leituras do valor."""
    result = _costly("total R$ 1.234,56", "total: R$ 1.234,56", scanned_doc)

    amount = next(e for e in result.entities if e.kind == "valor em reais")
    assert [c.source for c in result.chunks] == ["strong"]
    assert amount.also_read_by == ("cheap",)
    assert "one_reading" not in result.review().get(0, ())
    agreeing = [f.source for f in result.evidence(amount) if f.kind == "other_reading" and f.agrees]
    assert agreeing == ["cheap"], "o fato aparece uma vez só"


def test_the_currency_sign_read_as_letters_does_not_hide_the_other_reading(scanned_doc):
    """O `R$` que um leitor lê `RS` não é o valor: os dígitos são os mesmos.

    A linha cara é recusada por não trazer o valor como a barata o escreveu, e
    fica ao lado dela. O valor da linha barata tem as duas leituras.
    """
    result = _costly("total R$ 1.234,56", "total RS 1.234,56", scanned_doc)

    amount = next(e for e in result.entities if e.kind == "valor em reais")
    assert (amount.value, amount.also_read_by) == ("R$ 1.234,56", ("strong",))


def test_a_value_only_the_costly_reader_brought_is_a_reason_to_look(scanned_doc):
    """Onde a barata não leu o valor, só o leitor caro o sustenta."""
    result = _costly("", "total R$ 1.234,56", scanned_doc)

    amount = next(e for e in result.entities if e.kind == "valor em reais")
    assert amount.also_read_by == ()
    assert result.review()[0] == ("one_reading",)


def test_a_confirmed_value_only_the_costly_reader_brought_is_not_a_reason(scanned_doc):
    """O dígito verificador prova o valor sem outra leitura."""
    result = _costly("", "", scanned_doc)

    assert [(e.kind, e.state, e.also_read_by) for e in result.entities] == [
        ("CPF", EntityState.CONFIRMED, ())
    ]
    assert result.review() == {}


def test_a_page_block_counts_any_cheap_line_of_the_page_as_the_same_place():
    """O leitor que devolve a página como um bloco tem no lugar dele todas as linhas baratas."""
    cheap = _Boxes(
        [
            ("CPF 529.982.247-26", (0.1, 0.10, 0.9, 0.12)),
            ("Total R$ 1.234,56", (0.1, 0.30, 0.9, 0.32)),
        ]
    )
    strong = FakeVLM(text="CPF 529.982.247-25 Total R$ 1.234,56 e mais R$ 9.999,99")

    result = process(make_scanned_pdf(), policy="evidence", cheap=[cheap], strong=strong)

    assert [(e.value, e.also_read_by) for e in result.entities if e.kind == "valor em reais"] == [
        ("R$ 1.234,56", ("boxes",)),
        ("R$ 9.999,99", ()),
    ]
    assert result.review()[0] == ("one_reading",)


def test_a_costly_line_says_which_of_its_numbers_no_cheap_line_had(scanned_doc):
    """O número que a linha barata também trazia sai confirmado; o outro, com a posição dele."""
    result = _costly("fls. 312", "fls. 312, guia 4455", scanned_doc)

    (line,) = result.chunks
    assert (line.source, line.also_read_by) == ("strong", ("cheap",))
    assert [line.text[a:b] for a, b in line.unconfirmed or ()] == ["529.982.247-25", "4455"]


def test_a_piece_of_a_longer_number_does_not_confirm_a_short_one():
    """No bloco da página inteira, o `50` dentro de um protocolo não confirma o de uma célula."""
    cheap = _Boxes(
        [
            ("CPF 529.982.247-26", (0.1, 0.10, 0.9, 0.12)),
            ("protocolo 2020.0000150", (0.1, 0.30, 0.9, 0.32)),
            ("quantidade 12", (0.1, 0.40, 0.9, 0.42)),
        ]
    )
    strong = FakeVLM(text="CPF 529.982.247-25 quantidade 12 e código 50")

    result = process(make_scanned_pdf(), policy="evidence", cheap=[cheap], strong=strong)

    (block,) = result.chunks
    assert block.also_read_by == ("boxes",)
    assert [block.text[a:b] for a, b in block.unconfirmed or ()] == ["529.982.247-25", "50"]


def test_a_short_amount_inside_a_longer_number_has_one_reading_in_the_entity_and_in_the_line():
    """A ocorrência e a linha dizem o mesmo: o `50` do protocolo não é outra leitura de `R$ 50`.

    Vale também para o valor colado a outro número pela barra: é um número só,
    e não o valor.
    """
    cheap = _Boxes(
        [
            ("CPF 529.982.247-26", (0.1, 0.10, 0.9, 0.12)),
            ("protocolo 2020.0000150,00", (0.1, 0.30, 0.9, 0.32)),
            ("guia 7,00/2020 total R$ 9,00", (0.1, 0.40, 0.9, 0.42)),
        ]
    )
    strong = FakeVLM(text="CPF 529.982.247-25 custas R$ 50,00 taxa R$ 7,00 total R$ 9,00")

    result = process(make_scanned_pdf(), policy="evidence", cheap=[cheap], strong=strong)

    (block,) = result.chunks
    amounts = [e for e in result.entities if e.kind == "valor em reais"]
    assert [(e.value, e.also_read_by) for e in amounts] == [
        ("R$ 50,00", ()),
        ("R$ 7,00", ()),
        ("R$ 9,00", ("boxes",)),
    ]
    assert [block.text[a:b] for a, b in block.unconfirmed or ()] == [
        "529.982.247-25",
        "50,00",
        "7,00",
    ]
    assert result.review()[0] == ("one_reading",)
    for alone in amounts[:2]:
        agreeing = [f for f in result.evidence(alone) if f.kind == "other_reading" and f.agrees]
        assert agreeing == []


def test_a_costly_line_where_no_cheap_line_was_has_every_number_unconfirmed():
    """Sem linha barata no lugar, ninguém mais leu ali, e a linha diz isso."""
    cheap = _Boxes([("CPF 529.982.247-26", (0.1, 0.10, 0.9, 0.12))])
    strong = _Boxes(
        [
            ("CPF 529.982.247-25", (0.1, 0.10, 0.9, 0.12)),
            ("patrimônio 1787888", (0.1, 0.50, 0.9, 0.52)),
        ]
    )
    strong.name = "strong"

    result = process(make_scanned_pdf(), policy="evidence", cheap=[cheap], strong=strong)

    alone = next(c for c in result.chunks if c.text.startswith("patrimônio"))
    assert alone.also_read_by == ()
    assert [alone.text[a:b] for a, b in alone.unconfirmed or ()] == ["1787888"]


def test_a_cheap_line_was_not_compared_with_another_reading(scanned_doc):
    """A linha barata não tem outra leitura com que comparar: `None`, e não vazio."""
    cheap = _Says("cheap", {0: "total R$ 1.234,56"})

    result = process(scanned_doc, cheap=[cheap], policy="all_cheap", pages={0})

    assert [(c.also_read_by, c.unconfirmed) for c in result.chunks] == [((), None)]


def test_a_value_of_a_page_only_the_cheap_reader_read_is_not_a_reason(scanned_doc):
    """Sem leitor caro na página, todo valor tem uma leitura só, e isso não é notícia."""
    cheap = _Says("cheap", {0: "total R$ 1.234,56"})

    result = process(scanned_doc, cheap=[cheap], strong=FakeVLM(), policy="evidence", pages={0})

    assert [c.source for c in result.chunks] == ["cheap"]
    assert result.review() == {}


def test_the_stamp_in_sight_wins_over_any_pixel_read_of_it_not_only_on_a_searchable_scan():
    """Na folha digitalizada com a tarja em texto à vista, sem camada de OCR, o leitor de pixels
    que lê a página inteira lê a tarja também: a da camada é texto exato e entra no lugar."""
    strip = _strip(_OWN, "AbCd1234")
    doc = make_scanned_pdf(stamped=strip)
    reader = _OverLayer(
        {strip[0]: "Este documento e copla do orlginal", strip[1]: "Para confenr 9000705-1O"}
    )
    result = process(doc, policy="all_cheap", cheap=[reader], stamps=_ESAJ)
    page = result.pages[0]
    assert page.substrate.value != "searchable_scan"
    assert page.stamp is not None
    assert page.stamp.code == "AbCd1234"
    assert [c.text for c in result.chunks if c.source == "text_layer"] == list(strip)
    assert not [c for c in result.chunks if c.source == "pixels" and "confenr" in c.text]


def test_the_esaj_stamp_with_the_conference_line_first_is_a_stamp():
    """A tarja do e-SAJ também chega com a conferência antes da assinatura: na própria página,
    e na página relida pelo leitor caro, cuja ordem de leitura põe a segunda coluna antes."""
    sign, conf = _strip(_OWN, "AbCd1234")
    doc = make_pdf(_stamped("Peca", conf, sign))
    (page,) = process(doc, policy="all_cheap", cheap=["text_layer"], stamps=_ESAJ).pages
    assert page.stamp is not None
    assert (page.stamp.code, page.stamp.process, page.stamp.signer) == (
        "AbCd1234",
        _OWN,
        "FULANO DE TAL",
    )
    assert page.stamp.at is not None
    assert page.stamp.at.strftime("%d/%m/%Y %H:%M") == "23/05/2020 15:19"


def test_a_stamp_split_by_other_layer_lines_in_reading_order_matches_in_drawing_order():
    """Na página relida pelo leitor caro, a ordem de leitura pode pôr outras linhas da camada
    entre as duas da tarja; desenhadas, as duas ficam juntas, e a tarja casa nessa ordem."""
    (page,) = load_pages(make_scanned_pdf(["x"]))
    sign, conf = _strip(_OWN, "AbCd1234")
    box = BBox(x0=0.95, y0=0.1, x1=0.97, y1=0.9)
    lines = [
        Chunk.make(page, box, "text_layer", conf, reading_order=0),
        Chunk.make(
            page,
            BBox(x0=0.1, y0=0.1, x1=0.5, y1=0.12),
            "text_layer",
            "Excelentissimo",
            reading_order=1,
        ),
        Chunk.make(page, box, "text_layer", sign, reading_order=2),
    ]
    assert stamps_of({0: lines}, _ESAJ_FORMATS) == {}, (
        "nas duas ordens de leitura a linha do corpo separa a tarja"
    )
    drawn = {
        lines[1].id: 0,
        lines[0].id: 1,
        lines[2].id: 2,
    }  # o tribunal desenha a conferência antes
    (stamp,) = stamps_of({0: lines}, _ESAJ_FORMATS, drawn=lambda _: drawn).values()
    assert (stamp.code, stamp.process) == ("AbCd1234", _OWN)


def _ids(result) -> set[str]:
    return {c.id for c in result.chunks}


def test_the_stamp_is_the_same_under_the_layer_the_cheap_reader_and_the_costly_reader():
    """A tarja é texto do arquivo: sai igual seja quem for que leu o corpo, e as linhas dela
    estão no resultado."""
    strip = _strip(_OWN, "AbCd1234")
    doc = make_scanned_pdf(stamped=strip)
    pixels = _OverLayer({strip[0]: "Este documento e copla", strip[1]: "Para confenr 9000705-1O"})
    by_layer = process(doc, policy="all_cheap", cheap=["text_layer"], stamps=_ESAJ)
    by_cheap = process(doc, policy="all_cheap", cheap=[pixels], stamps=_ESAJ)
    by_strong = process(doc, policy="all_strong", cheap=["text_layer"], strong=pixels, stamps=_ESAJ)
    stamps = [r.pages[0].stamp for r in (by_layer, by_cheap, by_strong)]
    assert stamps[0] is not None
    assert stamps[0] == stamps[1] == stamps[2]
    for result in (by_layer, by_cheap, by_strong):
        assert set(stamps[0].chunk_ids) <= _ids(result)


def test_the_page_with_two_stamps_keeps_the_stamp_of_the_case_under_any_reader():
    """Na página copiada de outro processo, a tarja desenhada por último é a do processo, na
    leitura pela camada e na leitura por pixels."""
    origin = _strip("9166825-29.2024.8.26.0100", "ZzZz9999", signer="BELTRANO")
    own_sign, own_conf = _strip(_OWN, "EfGh5678")
    doc = make_scanned_pdf(stamped=[*origin, own_conf, own_sign])
    for cheap in (["text_layer"], [_OverLayer({})]):
        (page,) = process(doc, policy="all_cheap", cheap=cheap, stamps=_ESAJ).pages
        assert page.stamp is not None
        assert (page.stamp.format, page.stamp.code, page.stamp.process) == (
            "e-saj",
            "EfGh5678",
            _OWN,
        )


def test_a_body_line_drawn_between_the_two_lines_is_not_a_stamp():
    """As partes da tarja são vizinhas no desenho: uma linha do corpo entre elas a desfaz."""
    sign, conf = _strip(_OWN, "AbCd1234")
    doc = make_pdf(_stamped(sign, "Excelentissimo Senhor Doutor Juiz", conf))
    (page,) = process(doc, policy="all_cheap", cheap=["text_layer"], stamps=_ESAJ).pages
    assert page.stamp is None


def test_a_stamp_only_in_the_hidden_layer_of_a_scan_is_not_text_of_the_file():
    """Na digitalização, a tarja que só a camada oculta de OCR traz não é texto do arquivo: ela
    só vale quando quem chama confia na camada inteira."""
    doc = make_scanned_pdf(list(_strip(_OWN, "AbCd1234")))
    (seen,) = process(doc, policy="all_cheap", cheap=[_OverLayer({})], stamps=_ESAJ).pages
    assert seen.substrate.value == "searchable_scan"
    assert seen.stamp is None
    (trusted,) = process(
        doc, policy="all_cheap", cheap=["text_layer"], stamps=_ESAJ, trust_layer="always"
    ).pages
    assert trusted.stamp is not None
    assert trusted.stamp.code == "AbCd1234"


def test_a_page_with_no_layer_has_no_stamp():
    """A página só de imagem não tem camada: a tarja dela está só nos pixels."""
    doc = make_scanned_pdf()
    (page,) = process(doc, policy="all_cheap", cheap=[_OverLayer({})], stamps=_ESAJ).pages
    assert page.substrate.value == "image_only"
    assert page.stamp is None


def test_a_single_pattern_format_still_matches_across_lines():
    """O formato de uma expressão só casa a tarja de mais de uma linha, na ordem do arquivo."""
    mine = StampFormat(
        "meu", re.compile(r"Assinado por (?P<signer>\w+)\s+Documento (?P<code>\d{6})")
    )
    doc = make_pdf(_stamped("Peca", "Assinado por FULANO", "Documento 123456"))
    (page,) = process(doc, policy="all_cheap", cheap=["text_layer"], stamps=[mine]).pages
    assert page.stamp is not None
    assert (page.stamp.code, page.stamp.signer, len(page.stamp.chunk_ids)) == (
        "123456",
        "FULANO",
        2,
    )


def test_a_format_names_the_code_once_and_no_group_in_two_parts():
    with pytest.raises(ValueError, match="code"):
        StampFormat("x", (re.compile(r"A (?P<code>\d+)"), re.compile(r"B (?P<code>\d+)")))
    with pytest.raises(ValueError, match="mais de uma parte"):
        StampFormat(
            "x",
            (re.compile(r"A (?P<code>\d+) (?P<signer>\w+)"), re.compile(r"B (?P<signer>\w+)")),
        )


def test_the_name_of_the_esaj_stamp_in_the_other_order_is_refused():
    """A tarja do e-SAJ tem um formato só, que lê as duas ordens."""
    doc = make_pdf(_stamped("Peca", *_strip(_OWN, "AbCd1234")))
    with pytest.raises(ValueError, match="desconhecido"):
        process(doc, policy="all_cheap", cheap=["text_layer"], stamps=["e-saj-conferencia-antes"])


def test_the_layer_of_a_page_is_read_once(monkeypatch):
    """A camada é lida uma vez por página, para a tarja, a leitura e a releitura pela camada."""
    from docaudit import pdf

    reads: list[int] = []
    original = pdf.drawn_lines_of

    def counted(document, index):
        reads.append(index)
        return original(document, index)

    monkeypatch.setattr(pdf, "drawn_lines_of", counted)
    strip = _strip(_OWN, "AbCd1234")
    scan = make_scanned_pdf(["CPF 111.444.777-35", "Total R$ 1.234,56"], stamped=strip)
    pixels = _OverLayer({"CPF 111.444.777-35": "CPF 111.444.777-85"})
    process(scan, policy="evidence", cheap=[pixels], strong=pixels, stamps=_ESAJ)
    assert reads == [0]
    reads.clear()
    born = make_pdf(_stamped("Peca", *strip), _stamped("Pagina dois", *strip))
    process(born, policy="all_cheap", cheap=["text_layer"], stamps=_ESAJ)
    assert sorted(reads) == [0, 1]


def test_the_gazette_does_not_depend_on_the_reader():
    """O cabeçalho de diário à vista sobre a digitalização sai igual pela camada e pelos pixels."""
    header = (
        "Disponibilizacao: quinta-feira, 17 de agosto de 2017 Diario da Justica Eletronico - "
        "Caderno Editais e Leiloes Sao Paulo, Ano X - Edicao 2412 138"
    )
    doc = make_scanned_pdf(stamped=[header])
    found = [
        process(doc, policy="all_cheap", cheap=cheap, gazettes=["dje-sp"]).pages[0].gazette
        for cheap in (["text_layer"], [_OverLayer({header: "Dispomblizacao 17 de agosto"})])
    ]
    assert found[0] is not None
    assert found[0].edition == "2412"
    assert found[0] == found[1]


def test_a_stamp_whose_two_parts_come_in_one_line_is_a_stamp():
    """A camada pode trazer a tarja inteira numa linha só, e duas tarjas na mesma linha: vale a
    que vem por último no texto."""
    (page,) = load_pages(make_pdf(_stamped("Copia")))
    box = BBox(x0=0.95, y0=0.1, x1=0.99, y1=0.9)
    origin = " ".join(_strip("9166825-29.2024.8.26.0100", "ZzZz9999", signer="BELTRANO"))
    own = " ".join(_strip(_OWN, "EfGh5678"))
    one = [Chunk.make(page, box, "text_layer", own, reading_order=0)]
    (stamp,) = stamps_of({0: one}, _ESAJ_FORMATS).values()
    assert (stamp.code, stamp.signer, stamp.chunk_ids) == (
        "EfGh5678",
        "FULANO DE TAL",
        (one[0].id,),
    )
    both = [Chunk.make(page, box, "text_layer", f"{origin} {own}", reading_order=0)]
    (stamp,) = stamps_of({0: both}, _ESAJ_FORMATS).values()
    assert (stamp.code, stamp.process, stamp.signer) == ("EfGh5678", _OWN, "FULANO DE TAL")


def test_the_stamp_of_a_scan_read_by_its_layer_survives_the_costly_reader():
    """Com `trust_layer="always"`, a digitalização é lida pela camada. O leitor caro que relê a
    página inteira troca as linhas dela, e a tarja da camada fica, com as suas linhas."""
    strip = _strip(_OWN, "AbCd1234")
    doc = make_scanned_pdf(["CPF 111.444.777-85", *strip])
    costly = _OverLayer({strip[0]: "Este documento e copla", strip[1]: "Para confenr 9000705-1O"})
    result = process(
        doc,
        policy="evidence",
        cheap=["text_layer"],
        strong=costly,
        trust_layer="always",
        stamps=_ESAJ,
    )
    (page,) = result.pages
    assert result.decisions[0].tier is Tier.STRONG
    assert page.stamp is not None
    assert (page.stamp.code, page.stamp.process) == ("AbCd1234", _OWN)
    assert set(page.stamp.chunk_ids) <= _ids(result)
    assert not [c for c in result.chunks if "confenr" in c.text]


def test_a_layer_line_with_the_box_of_a_block_does_not_erase_the_rows_under_it():
    """A linha da camada cuja caixa cobre um bloco entra no resultado, e as fileiras lidas
    pelos pixels dentro dela ficam: elas não são pedaços dela."""
    (page,) = load_pages(make_scanned_pdf(["x"]))
    rows = [
        Chunk.make(page, BBox(x0=0.6, y0=y, x1=0.9, y1=y + 0.02), "pixels", f"Parcela {n}")
        for n, y in enumerate((0.2, 0.3, 0.4))
    ]
    block = Chunk.make(page, BBox(x0=0.55, y0=0.15, x1=0.98, y1=0.99), "text_layer", "tarja")
    merged, swapped = _in_place_of_pixels(page, rows, [block], [])
    assert [c.text for c in merged if c.source == "pixels"] == [
        "Parcela 0",
        "Parcela 1",
        "Parcela 2",
    ]
    assert block.id in {c.id for c in merged}
    assert swapped == []


def test_a_layer_line_replaces_the_pieces_of_the_same_row_and_direction():
    """Os pedaços da linha lidos pelos pixels saem para a linha da camada; a linha deitada
    que cruza uma linha em pé não é pedaço dela."""
    (page,) = load_pages(make_scanned_pdf(["x"]))
    strip = Chunk.make(page, BBox(x0=0.95, y0=0.1, x1=0.97, y1=0.9), "text_layer", "tarja")
    pieces = [
        Chunk.make(page, BBox(x0=0.95, y0=0.1, x1=0.97, y1=0.45), "pixels", "tar"),
        Chunk.make(page, BBox(x0=0.95, y0=0.5, x1=0.97, y1=0.9), "pixels", "ja"),
    ]
    merged, swapped = _in_place_of_pixels(page, pieces, [strip], [])
    assert [c.text for c in merged] == ["tarja"]
    assert len(swapped) == 2
    across = Chunk.make(page, BBox(x0=0.9, y0=0.48, x1=0.99, y1=0.5), "pixels", "fls. 12")
    merged, swapped = _in_place_of_pixels(page, [across], [strip], [])
    assert {c.text for c in merged} == {"tarja", "fls. 12"}
    assert swapped == []
    merged, swapped = _in_place_of_pixels(page, [*pieces, across], [strip], [])
    assert {c.text for c in merged} == {"tarja", "fls. 12"}, (
        "a linha que cruza fica, e os pedaços saem"
    )
    assert len(swapped) == 2


class _SplitsLines:
    """Leitor de pixels que devolve cada linha da camada em dois pedaços, trocando textos."""

    external = False
    output_version = "v1"
    name = "pixels"

    def __init__(self, halves: dict[str, tuple[str, str]]):
        self.halves = halves

    def read(self, view):
        view.image()
        out = []
        for line in view.text_lines():
            left, right = self.halves.get(line.text, (line.text, ""))
            box = line.bbox
            gap = (box.x0 + box.x1) / 2
            out.append(
                Chunk.make(view.page, box.model_copy(update={"x1": gap - 0.02}), self.name, left)
            )
            if right:
                piece = box.model_copy(update={"x0": gap + 0.02})
                out.append(Chunk.make(view.page, piece, self.name, right))
        return out


_COMPANY = "Empresa Exemplo Ltda CNPJ 11.222.333/0001-81 R$ 5.OO7,00"


def test_a_checked_value_only_the_replaced_line_had_comes_out_as_an_entity():
    """O leitor caro parte a linha, lê o valor em reais certo e perde um dígito do CNPJ. O texto
    fica o dele, e o CNPJ que o dígito prova sai como entidade, com o leitor da linha que saiu."""
    doc = make_scanned_pdf(["CPF 111.444.777-85", _COMPANY])
    costly = _SplitsLines(
        {_COMPANY: ("Empresa Exemplo Ltda CNPJ", "11.222.333/0001-8 R$ 5.007,00")}
    )
    result = process(
        doc, policy="evidence", cheap=["text_layer"], strong=costly, trust_layer="always"
    )
    assert result.decisions[0].tier is Tier.STRONG
    texts = [c.text for c in result.chunks]
    assert "11.222.333/0001-8 R$ 5.007,00" in texts, "a leitura cara fica, com o valor em reais"
    assert _COMPANY not in texts, "a linha da camada não volta ao texto"
    (cnpj,) = [e for e in result.entities if e.kind == "CNPJ"]
    assert (cnpj.value, cnpj.state, cnpj.from_replaced) == (
        "11.222.333/0001-81",
        EntityState.CONFIRMED,
        "text_layer",
    )
    assert set(cnpj.chunk_ids) <= _ids(result)
    gone = [o.reading for o in result.readings(cnpj) if o.replaced and cnpj.is_in(o.reading.text)]
    assert [(c.text, c.source) for c in gone] == [(_COMPANY, "text_layer")], (
        "a linha que saiu fica ao alcance, com o texto e a caixa"
    )
    assert "two_readings" in result.review()[0]
    assert "lido por text_layer, na linha que saiu" in result.to_markdown(annotated=True)
    facts = [(f.kind, f.agrees, f.source) for f in result.evidence(cnpj)]
    assert ("check", True, "CNPJ") in facts
    assert ("other_reading", True, "text_layer") in facts, "a linha que saiu concorda com o valor"
    assert ("other_reading", False, "text_layer") not in facts


def test_a_checked_value_the_costly_reader_kept_is_not_repeated():
    """Quando a linha cara traz o valor conferido, ele sai uma vez só, do texto dela."""
    doc = make_scanned_pdf(["CPF 111.444.777-85", _COMPANY])
    costly = _SplitsLines(
        {_COMPANY: ("Empresa Exemplo Ltda CNPJ", "11.222.333/0001-81 R$ 5.007,00")}
    )
    result = process(
        doc, policy="evidence", cheap=["text_layer"], strong=costly, trust_layer="always"
    )
    (cnpj,) = [e for e in result.entities if e.kind == "CNPJ"]
    assert cnpj.from_replaced is None
    assert "two_readings" not in result.review().get(0, ())


def test_an_amount_only_the_replaced_line_had_is_not_proven_and_does_not_come_back():
    """O valor em reais não tem dígito verificador: o da linha que saiu não vira entidade."""
    line = "Total R$ 1.234,56"
    doc = make_scanned_pdf(["CPF 111.444.777-85", line])
    costly = _SplitsLines({line: ("Total", "R$ 1.284,56")})
    result = process(
        doc, policy="evidence", cheap=["text_layer"], strong=costly, trust_layer="always"
    )
    assert not [e for e in result.entities if e.from_replaced is not None]
