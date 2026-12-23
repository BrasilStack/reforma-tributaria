"""JSON com números decimais exatos, sem passar por ``float``."""

from __future__ import annotations

from typing import Any

import simplejson


def ler(texto: str | bytes) -> Any:
    return simplejson.loads(texto, use_decimal=True)


def escrever(valor: Any) -> str:
    return simplejson.dumps(valor, use_decimal=True, ensure_ascii=False, allow_nan=False)
