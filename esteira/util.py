"""Utilidades pequenas e puras."""

from __future__ import annotations

import unicodedata

from esteira.config import DOMINIO_EMAIL


def _sem_acento(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def email_de(nome_completo: str) -> str:
    """Regra 3: primeiro nome + último sobrenome, minúsculas, sem acento, ponto.

    Ex.: "Carla Mendes" -> "carla.mendes@nimbus.dev".
    """
    partes = [p for p in _sem_acento(nome_completo).strip().split() if p]
    if not partes:
        raise ValueError("nome vazio")
    primeiro = partes[0]
    ultimo = partes[-1]
    local = f"{primeiro}.{ultimo}".lower()
    return f"{local}@{DOMINIO_EMAIL}"
