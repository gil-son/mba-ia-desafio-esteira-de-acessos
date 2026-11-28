"""Conferência do pedido no diretório — sempre via MCP.

Pega o pedido que o modelo extraiu e confere time, cargo e nível (na admissão)
ou a pessoa (no desligamento) contra o diretório, pelo servidor MCP. Quando
falta um dado, ou ele não existe no diretório, devolve uma pendência para
perguntar ao RH, sem inventar valor.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from esteira.diretorio import Diretorio
from esteira.extrator import PedidoExtraido
from esteira.util import email_de


@dataclass
class FaltaDado:
    campo: str
    mensagem: str


@dataclass
class Resolvido:
    tipo: str
    pessoa: str
    email: str
    time: str
    cargo: str
    nivel: str
    gestor: Optional[dict] = None  # {id, nome, email} — gestor do time


ResultadoValidacao = FaltaDado | Resolvido


async def validar(extraido: PedidoExtraido, diretorio: Diretorio) -> ResultadoValidacao:
    if extraido.tipo not in ("admissao", "desligamento"):
        return FaltaDado("tipo", "Este pedido é uma admissão ou um desligamento?")
    if not extraido.pessoa:
        return FaltaDado("pessoa", "Qual é o nome completo da pessoa?")

    if extraido.tipo == "desligamento":
        return await _validar_desligamento(extraido, diretorio)
    return await _validar_admissao(extraido, diretorio)


async def _validar_admissao(extraido: PedidoExtraido, diretorio: Diretorio) -> ResultadoValidacao:
    pessoa = extraido.pessoa

    # Time: conferido pela ferramenta do MCP (que normaliza caixa e acentos).
    if not extraido.time:
        return FaltaDado("time", f"Qual é o time de {pessoa}?")
    info_time = await diretorio.consultar_time(extraido.time)
    if not info_time.get("encontrado"):
        return FaltaDado(
            "time",
            f"O time '{extraido.time}' não existe no diretório. Qual é o time de {pessoa}?",
        )
    time_id = info_time["id"]
    gestor = info_time.get("gestor")

    # Cargo e nível: resolvidos no nosso código a partir da lista do MCP.
    cargo = await diretorio.resolver_cargo(extraido.cargo or "")
    if not cargo:
        return FaltaDado("cargo", f"Qual é o cargo de {pessoa}?")
    nivel = await diretorio.resolver_nivel(extraido.nivel or "")
    if not nivel:
        return FaltaDado("nivel", f"Qual é o nível de {pessoa} (júnior, pleno ou sênior)?")

    return Resolvido(
        tipo="admissao",
        pessoa=pessoa,
        email=email_de(pessoa),
        time=time_id,
        cargo=cargo,
        nivel=nivel,
        gestor=gestor,
    )


async def _validar_desligamento(extraido: PedidoExtraido, diretorio: Diretorio) -> ResultadoValidacao:
    pessoa = extraido.pessoa
    info = await diretorio.consultar_colaborador(pessoa)
    if not info.get("encontrado"):
        return FaltaDado("pessoa", f"Não encontrei '{pessoa}' no diretório. Qual é o nome ou e-mail da pessoa?")
    return Resolvido(
        tipo="desligamento",
        pessoa=info.get("nome", pessoa),
        email=info["email"],
        time=info["time"],
        cargo=info.get("cargo", ""),
        nivel=info["nivel"],
        gestor=None,
    )
