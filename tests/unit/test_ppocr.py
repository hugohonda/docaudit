"""O nome e a versão de saída do PP-OCR com um reconhecedor próprio, sem carregar o motor."""

import platform
import subprocess
import sys

import pytest
from tests.support import make_pdf
from tests.support.fixtures import TEXT_CENTRAL

from docaudit import process
from docaudit.backends.ppocr import (
    PPOCR,
    _Line,
    _require_cuda,
    _shrink_after_each_run,
    _upside_down,
    _without_shape_cache,
)
from docaudit.types import BBox


def _own(folder, weights: bytes, chars: str) -> PPOCR:
    """Um PPOCR sobre um reconhecedor e um dicionário gravados em `folder`."""
    folder.mkdir(exist_ok=True)
    rec, keys = folder / "rec.onnx", folder / "keys.txt"
    rec.write_bytes(weights)
    keys.write_text(chars)
    return PPOCR(rec=rec, keys=keys)


def test_an_own_recognizer_names_its_hash_and_keeps_the_detector(tmp_path):
    own = _own(tmp_path, b"pesos", "a\nb\n")

    assert own.name.startswith("ppocr-v5-latin+")
    assert "PP-OCRv5_mobile_det" in own.output_version
    assert "latin_PP-OCRv5_mobile_rec" not in own.output_version


def test_new_weights_or_a_new_dictionary_change_the_version(tmp_path):
    first = _own(tmp_path / "a", b"pesos", "a\n")
    weights = _own(tmp_path / "b", b"outros", "a\n")
    chars = _own(tmp_path / "c", b"pesos", "b\n")

    assert weights.name != first.name
    assert weights.output_version != first.output_version
    assert chars.name == first.name, "o nome segue os pesos; o dicionário entra na versão"
    assert chars.output_version != first.output_version


def test_the_recognizer_comes_with_its_dictionary(tmp_path):
    with pytest.raises(ValueError, match="juntos"):
        PPOCR(rec=tmp_path / "rec.onnx")


@pytest.mark.parametrize("engine", ["cuda", "openvino"])
def test_another_engine_reads_under_its_own_version(engine):
    default, other = PPOCR(engine="onnxruntime"), PPOCR(engine=engine)
    assert other.output_version == f"{default.output_version}:{engine}"
    assert other.name == default.name, "o leitor é o mesmo; muda o motor que o executa"


def test_auto_takes_openvino_only_when_it_is_installed(monkeypatch):
    monkeypatch.setattr("importlib.util.find_spec", lambda _: None)
    assert PPOCR().engine == "onnxruntime", "sem o extra, o motor de sempre"
    monkeypatch.setattr("importlib.util.find_spec", lambda _: object())
    assert PPOCR().engine == "openvino"
    assert PPOCR().output_version.endswith(":openvino"), "o motor resolvido entra na versão"


def test_an_unknown_engine_is_refused():
    with pytest.raises(ValueError, match="engine"):
        PPOCR(engine="tensorrt")  # pyright: ignore[reportArgumentType] - o valor errado é o teste


def test_a_gpu_session_runs_with_the_arena_shrinking_after_each_run():
    """A sessão chamada sem opções passa a rodar com a devolução da reserva."""
    pytest.importorskip("onnxruntime")
    seen = []

    class Session:
        def run(self, names, feed, run_options=None):
            seen.append(run_options)
            return "ok"

    session = Session()
    _shrink_after_each_run(session)
    assert session.run(["out"], {"x": 1}) == "ok"
    (options,) = seen
    assert options.get_run_config_entry("memory.enable_memory_arena_shrinkage") == "gpu:0"


def test_openvino_sessions_are_built_without_the_shape_cache():
    """A propriedade entra nas que o RapidOCR já repassa, e só enquanto as sessões nascem."""
    device = pytest.importorskip("rapidocr.inference_engine.openvino.device_config")
    config = device.CPUConfig({"inference_num_threads": 1})
    with _without_shape_cache():
        assert config.get_config() == {
            "INFERENCE_NUM_THREADS": "1",
            "CPU_RUNTIME_CACHE_CAPACITY": "0",
        }
    assert "CPU_RUNTIME_CACHE_CAPACITY" not in config.get_config()


def test_openvino_does_not_pin_its_threads_to_the_first_cores(monkeypatch):
    """Vários processos na mesma máquina não disputam os mesmos núcleos."""
    pytest.importorskip("rapidocr")
    pytest.importorskip("openvino")
    device = pytest.importorskip("rapidocr.inference_engine.openvino.device_config")
    seen = []

    class StopAtLoadError(Exception):
        pass

    def capture(engine):
        seen.append(device.CPUConfig(engine.cfg.EngineConfig.openvino).get_config())
        raise StopAtLoadError

    monkeypatch.setattr("rapidocr.main.RapidOCR._load_det_model", capture)
    with pytest.raises(StopAtLoadError):
        PPOCR(engine="openvino", threads=2).prepare()
    (config,) = seen
    assert config["ENABLE_CPU_PINNING"] == "False"
    assert config["INFERENCE_NUM_THREADS"] == "2"


def test_a_missing_weight_stops_at_load_and_not_page_by_page(monkeypatch):
    """A falha de download não é da página: sobe de `prepare`, sem virar `RuntimeError`."""
    pytest.importorskip("rapidocr")

    class MissingWeightError(Exception):
        pass

    def no_weights(_engine):
        raise MissingWeightError

    monkeypatch.setattr("rapidocr.main.RapidOCR._load_det_model", no_weights)
    with pytest.raises(MissingWeightError):
        PPOCR().prepare()


def test_a_session_that_fell_back_to_the_cpu_is_refused():
    _require_cuda(["CUDAExecutionProvider", "CPUExecutionProvider"])
    with pytest.raises(RuntimeError, match="onnxruntime-gpu"):
        _require_cuda(["CPUExecutionProvider"])


class _ResizeImgError(Exception):
    """Como o erro do RapidOCR que embrulha qualquer exceção do `cv2.resize`."""


class _Engine:
    """Um motor cujo pré-processamento falha com `cause` embrulhada, como o RapidOCR faz."""

    def __init__(self, cause: Exception | None) -> None:
        self.cause = cause

    def preprocess_img(self, _pixels):
        if self.cause is None:
            raise _ResizeImgError("resize_w or resize_h is less than or equal to 0")
        raise _ResizeImgError from self.cause


def _stubbed(cause: Exception | None) -> PPOCR:
    pytest.importorskip("rapidocr")
    reader = PPOCR()
    reader._engine = _Engine(cause)
    return reader


def test_a_broken_opencv_stops_the_document_and_names_the_packages():
    """Um `cv2` sem `resize` falharia em toda página: o documento para, em vez de voltar vazio."""
    reader = _stubbed(AttributeError("module 'cv2' has no attribute 'resize'"))
    with pytest.raises(ImportError, match="opencv-python-headless") as info:
        process(make_pdf(TEXT_CENTRAL), policy="all_cheap", cheap=[reader])
    assert "--force-reinstall" in str(info.value)


def test_an_image_that_does_not_resize_fails_only_its_page():
    with pytest.warns(RuntimeWarning, match="resize_w"):
        result = process(make_pdf(TEXT_CENTRAL), policy="all_cheap", cheap=[_stubbed(None)])
    assert result.spent.pages_cheap_failed == 1


@pytest.mark.skipif(
    platform.machine().lower() not in {"arm64", "aarch64"}, reason="o defeito é só de ARM64"
)
def test_the_installed_opencv_resizes_a_color_page_just_below_its_size():
    # Guarda o teto do OpenCV em ARM64, no `pyproject.toml`. A redução de 1826 para 1824 linhas é
    # a que o detector do RapidOCR faz numa página assim. Roda em outro processo porque, com a
    # versão defeituosa, ela cai com sinal 11.
    pytest.importorskip("cv2", reason="precisa do extra `ppocr`")
    code = (
        "import cv2, numpy as np; "
        "out = cv2.resize(np.zeros((1826, 1411, 3), np.uint8), (1408, 1824)); "
        "print(out.shape)"
    )
    run = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)

    assert run.returncode == 0, f"cv2.resize caiu (código {run.returncode}): {run.stderr}"
    assert run.stdout.strip() == "(1824, 1408, 3)"


def test_an_own_detector_names_its_hash_and_leaves_the_recognizer(tmp_path):
    det = tmp_path / "det.onnx"
    det.write_bytes(b"detector")
    own = PPOCR(det=det)

    assert own.name.startswith("ppocr-v5-latin+det=")
    assert "PP-OCRv5_mobile_det" not in own.output_version
    assert "latin_PP-OCRv5_mobile_rec" in own.output_version, "o reconhecedor segue o de models="
    assert own.output_version != PPOCR().output_version


def test_a_missing_detector_fails_at_construction(tmp_path):
    with pytest.raises(FileNotFoundError):
        PPOCR(det=tmp_path / "nao-existe.onnx")


def test_threads_follow_the_cpus_available_to_the_process(monkeypatch):
    """Com menos núcleos disponíveis que os da máquina, o cpuset de um contêiner, eles valem."""
    from docaudit.backends import process_cpus

    monkeypatch.setattr("os.cpu_count", lambda: 16)
    monkeypatch.setattr("os.process_cpu_count", lambda: 2, raising=False)
    assert process_cpus() == 2
    monkeypatch.setattr("os.process_cpu_count", lambda: 16, raising=False)
    assert process_cpus() is None, "sem restrição, fica o padrão do motor"


def _row(y0: float, text: str, score: float, *, sideways: bool = False) -> _Line:
    """Uma linha deitada à altura `y0`, ou a tarja vertical na margem direita com `sideways`."""
    if sideways:
        return _Line(BBox(x0=0.93, y0=0.3, x1=0.95, y1=0.7), text, score, sideways=True)
    return _Line(BBox(x0=0.1, y0=y0, x1=0.9, y1=y0 + 0.02), text, score, sideways=False)


def _turned(line: _Line) -> _Line:
    """A mesma linha como a leitura da imagem em meia-volta a devolve, na caixa dela."""
    return line._replace(box=line.box.unturned(180))


def test_a_sheet_whose_long_lines_read_better_turned_is_upside_down_line_by_line():
    """O corpo vem da leitura girada, com `turn=180`, e o rodapé em pé fica com `0`.

    A tarja é de través na folha: fica a leitura dela como está, com o giro da folha.
    """
    footer = _row(0.90, "Documento assinado digitalmente", 0.99)
    stamp = _row(0.0, "Este documento foi assinado", 0.97, sideways=True)
    as_is = [_row(0.10, " n  n oe n o  n s", 0.55), _row(0.14, "o    r  e n", 0.41), footer, stamp]
    turned = [
        _turned(_row(0.14, "segunda linha do corpo da folha", 0.98)),
        _turned(_row(0.10, "primeira linha do corpo da folha", 0.99)),
        _turned(_row(0.90, "aluawjeubip opeu", 0.30)),
        _turned(_row(0.0, "opeuisse", 0.20, sideways=True)),
    ]

    lines = _upside_down(as_is, turned)

    assert lines is not None
    assert [(line.text, line.turn) for line in lines] == [
        ("segunda linha do corpo da folha", 180),
        ("primeira linha do corpo da folha", 180),
        ("Documento assinado digitalmente", 0),
        ("Este documento foi assinado", 180),
    ]
    back, expected = lines[0].box, as_is[1].box
    assert (back.x0, back.y0, back.x1, back.y1) == pytest.approx(
        (expected.x0, expected.y0, expected.x1, expected.y1)
    ), "a caixa volta ao sistema da imagem"


def test_a_sheet_whose_long_lines_read_better_as_they_are_stays_upright():
    as_is = [
        _row(0.10, "primeira linha do corpo da folha", 0.99),
        _row(0.14, "segunda linha", 0.98),
    ]
    turned = [_turned(_row(0.10, " n  n oe n o  n s", 0.55)), _turned(_row(0.14, "o   r e", 0.41))]

    assert _upside_down(as_is, turned) is None


def test_short_lines_and_digits_do_not_decide_the_turn():
    """`0`, `1`, `6`, `8` e `9` leem nos dois sentidos: o recorte de um valor fica como chegou."""
    as_is = [_row(0.10, "1.689,06", 0.62), _row(0.14, "fls. 16", 0.55)]
    turned = [_turned(_row(0.10, "90,689.1", 0.71)), _turned(_row(0.14, "91 .slj", 0.60))]

    assert _upside_down(as_is, turned) is None


def test_a_short_line_of_an_upside_down_sheet_follows_the_sheet():
    """A linha curta lê quase igual nos dois sentidos: a nota maior como está não a segura."""
    as_is = [_row(0.10, " n  n oe n o  n s", 0.55), _row(0.14, "90,689.1", 0.71)]
    turned = [
        _turned(_row(0.14, "1.689,06", 0.62)),
        _turned(_row(0.10, "primeira linha do corpo da folha", 0.99)),
    ]

    lines = _upside_down(as_is, turned)

    assert lines is not None
    assert [(line.text, line.turn) for line in lines] == [
        ("1.689,06", 180),
        ("primeira linha do corpo da folha", 180),
    ]


def test_a_tie_keeps_the_sheet_upright():
    as_is = [_row(0.10, "uma linha longa do corpo", 0.90), _row(0.14, " n  n oe n o  n s", 0.50)]
    turned = [
        _turned(_row(0.10, " n  n oe n o  n s", 0.50)),
        _turned(_row(0.14, "outra linha longa do corpo", 0.90)),
    ]

    assert _upside_down(as_is, turned) is None
