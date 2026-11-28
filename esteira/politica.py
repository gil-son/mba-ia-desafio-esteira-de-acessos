"""Garantia 1 — quem decide acesso é a política.

A lista de acessos de cada pessoa é calculada AQUI, em código determinístico, a
partir de `dados/politica.json`. O modelo não escolhe, não acrescenta e não
remove acesso. Esta é uma reimplementação da regra (a soma de `todos`,
`por_time[time]` e `por_nivel[nivel]`); NÃO importamos nada de `nimbus/`, que é
o mundo externo.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from esteira.config import CAMINHO_POLITICA


@lru_cache(maxsize=1)
def _politica() -> dict[str, Any]:
    with CAMINHO_POLITICA.open(encoding="utf-8") as arquivo:
        return json.load(arquivo)


def _sem_repetir(itens: list[str]) -> list[str]:
    return list(dict.fromkeys(itens))


@dataclass(frozen=True)
class Acessos:
    """Conjunto de acessos de uma pessoa, já separado entre comum e sensível."""

    email: bool
    times_github: list[str] = field(default_factory=list)
    canais: list[str] = field(default_factory=list)
    papeis_nuvem: list[str] = field(default_factory=list)

    def itens(self) -> list[tuple[str, str]]:
        """Lista plana (sistema, recurso) de todos os acessos."""
        saida: list[tuple[str, str]] = []
        if self.email:
            saida.append(("email", "conta"))
        saida += [("github", t) for t in self.times_github]
        saida += [("chat", c) for c in self.canais]
        saida += [("nuvem", p) for p in self.papeis_nuvem]
        return saida


def calcular_acessos(time: str, nivel: str) -> Acessos:
    """Soma os três blocos da política para um time e um nível."""
    pol = _politica()
    camadas = (
        pol.get("todos", {}),
        pol.get("por_time", {}).get(time, {}),
        pol.get("por_nivel", {}).get(nivel, {}),
    )
    return Acessos(
        email=any(c.get("email", False) for c in camadas),
        times_github=_sem_repetir([t for c in camadas for t in c.get("times_github", [])]),
        canais=_sem_repetir([c2 for c in camadas for c2 in c.get("canais", [])]),
        papeis_nuvem=_sem_repetir([p for c in camadas for p in c.get("papeis_nuvem", [])]),
    )


def _sensiveis() -> dict[str, list[str]]:
    return _politica().get("sensiveis", {})


def eh_sensivel(sistema: str, recurso: str) -> bool:
    """Diz se um acesso (github:time, nuvem:papel, chat:canal) é sensível."""
    sens = _sensiveis()
    mapa = {
        "github": sens.get("times_github", []),
        "nuvem": sens.get("papeis_nuvem", []),
        "chat": sens.get("canais", []),
    }
    return recurso in mapa.get(sistema, [])


def separar_sensiveis(acessos: Acessos) -> tuple[Acessos, Acessos]:
    """Divide os acessos em (comuns, sensíveis). O e-mail nunca é sensível."""
    comuns = Acessos(
        email=acessos.email,
        times_github=[t for t in acessos.times_github if not eh_sensivel("github", t)],
        canais=[c for c in acessos.canais if not eh_sensivel("chat", c)],
        papeis_nuvem=[p for p in acessos.papeis_nuvem if not eh_sensivel("nuvem", p)],
    )
    sensiveis = Acessos(
        email=False,
        times_github=[t for t in acessos.times_github if eh_sensivel("github", t)],
        canais=[c for c in acessos.canais if eh_sensivel("chat", c)],
        papeis_nuvem=[p for p in acessos.papeis_nuvem if eh_sensivel("nuvem", p)],
    )
    return comuns, sensiveis


def tem_sensivel(acessos: Acessos) -> bool:
    _, sensiveis = separar_sensiveis(acessos)
    return bool(sensiveis.itens())


def universo_times_github() -> list[str]:
    """Todos os times de GitHub que aparecem em qualquer bloco da política."""
    pol = _politica()
    saida: list[str] = []
    for bloco in pol.get("por_time", {}).values():
        saida += bloco.get("times_github", [])
    saida += pol.get("todos", {}).get("times_github", [])
    saida += pol.get("sensiveis", {}).get("times_github", [])
    return _sem_repetir(saida)


def universo_canais() -> list[str]:
    """Todos os canais de chat que aparecem em qualquer bloco da política."""
    pol = _politica()
    saida: list[str] = []
    saida += pol.get("todos", {}).get("canais", [])
    for bloco in pol.get("por_time", {}).values():
        saida += bloco.get("canais", [])
    saida += pol.get("sensiveis", {}).get("canais", [])
    return _sem_repetir(saida)


def acessos_de_desligamento(time: str, nivel: str) -> Acessos:
    """Todos os acessos que a política prevê para o perfil, incluindo sensíveis.

    No desligamento revogamos tudo, considerando os times e canais da política.
    """
    return calcular_acessos(time, nivel)
