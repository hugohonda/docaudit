# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Os leitores que acompanham o pacote, um por extra, e o que eles partilham."""

from __future__ import annotations

import os
import sys
from types import ModuleType
from typing import cast

__all__ = ["disable_engine_telemetry", "process_cpus"]


def disable_engine_telemetry() -> None:
    """Desliga a telemetria do ONNX Runtime e do OpenVINO, que vêm ligadas por padrão.

    Os dois motores enviam eventos de uso para fora da máquina. O ONNX Runtime
    lê `ORT_DISABLE_TELEMETRY` uma vez, quando inicia. O OpenVINO envia um
    evento ao ser importado, pelo pacote `openvino_telemetry`; sem ele, usa um
    substituto que não envia nada. Por isso a chamada vem antes do import de
    qualquer motor.

    Um valor de `ORT_DISABLE_TELEMETRY` já definido fica como está. Um
    `openvino_telemetry` já importado também. Um motor que o programa importou
    antes desta chamada já iniciou com a telemetria ligada.
    """
    os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")
    # None em sys.modules faz o import falhar com ImportError, e o OpenVINO cai no substituto.
    # O tipo de sys.modules não prevê None, que o import aceita.
    modules = cast("dict[str, ModuleType | None]", sys.modules)
    modules.setdefault("openvino_telemetry", None)


def process_cpus() -> int | None:
    """Os núcleos disponíveis ao processo, quando são menos que os da máquina; senão None.

    `os.process_cpu_count` respeita a afinidade do processo, que um contêiner
    com `cpuset` restringe; o motor de inferência conta os núcleos da
    máquina e abriria threads a mais. A cota de CPU de um contêiner sem
    `cpuset` não aparece em lugar nenhum: nesse caso, quem chama passa o
    número em `threads=`. None deixa o padrão do motor.
    """
    available = getattr(os, "process_cpu_count", os.cpu_count)()
    total = os.cpu_count()
    if available is None or total is None or available >= total:
        return None
    return available
