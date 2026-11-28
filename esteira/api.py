"""Requisito 8 — a API da esteira (contrato do enunciado).

Rotas:
- POST /pedidos                      abre um pedido em texto livre
- POST /pedidos/{id}/respostas       responde uma pendência (dado faltante ou aprovação)
- GET  /pedidos/{id}                 consulta o pedido
- GET  /pedidos/{id}/trilha          consulta a trilha de auditoria

A API orquestra (execução personalizada): roda o extrator (agente Gemini),
confere no diretório via MCP, e, quando o pedido está completo, dispara o
workflow no motor do ADK. A pendência de `dado_faltante` é resolvida aqui, no
laço de extração; a de `aprovacao` é uma pausa do workflow, retomada pelo motor.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from esteira.armazenamento import (
    RepositorioPedidos,
    novo_pedido,
    registrar_trilha,
    visao_publica,
)
from esteira.diretorio import Diretorio
from esteira.extrator import criar_extrator
from esteira.motor import Motor
from esteira.sistemas import ClienteSistemas
from esteira.validacao import FaltaDado, Resolvido, validar


class CorpoPedido(BaseModel):
    texto: str


class CorpoResposta(BaseModel):
    pendencia_id: str
    resposta: dict[str, Any]


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.repo = RepositorioPedidos()
    app.state.cliente = ClienteSistemas()
    app.state.diretorio = Diretorio()
    app.state.extrator = criar_extrator(app.state.diretorio)
    app.state.motor = Motor(app.state.repo, app.state.cliente)
    try:
        yield
    finally:
        await app.state.cliente.aclose()


app = FastAPI(title="Esteira de acessos da Nimbus", lifespan=lifespan)


# --------------------------- fluxo de extração ---------------------------


async def _avancar_extracao(pedido: dict[str, Any]) -> None:
    """Extrai, confere no diretório e, se completo, dispara o workflow."""
    extraido = await app.state.extrator.extrair(pedido["_texto"])
    registrar_trilha(pedido, "pedido_extraido", extraido.model_dump())
    pedido["pedido"] = {
        "tipo": extraido.tipo, "pessoa": extraido.pessoa,
        "time": extraido.time, "cargo": extraido.cargo, "nivel": extraido.nivel,
    }
    resultado = await validar(extraido, app.state.diretorio)
    app.state.repo.salvar(pedido)

    if isinstance(resultado, FaltaDado):
        pend_id = uuid.uuid4().hex
        pedido["pendencia"] = {"id": pend_id, "tipo": "dado_faltante", "mensagem": resultado.mensagem}
        pedido["situacao"] = "aguardando_resposta"
        pedido["_fase"] = "aguardando_dado"
        registrar_trilha(pedido, "pergunta_rh", {"campo": resultado.campo, "mensagem": resultado.mensagem})
        app.state.repo.salvar(pedido)
        return

    # Pedido completo e conferido: congela o pedido estruturado canônico.
    resolvido: Resolvido = resultado
    pedido["_resolvido"] = asdict(resolvido)
    pedido["pedido"] = {
        "tipo": resolvido.tipo, "pessoa": resolvido.pessoa,
        "time": resolvido.time, "cargo": resolvido.cargo, "nivel": resolvido.nivel,
    }
    pedido["pendencia"] = None
    registrar_trilha(pedido, "pedido_validado", pedido["_resolvido"])
    app.state.repo.salvar(pedido)
    await app.state.motor.iniciar(pedido, pedido["_resolvido"])


# ------------------------------- rotas -------------------------------


@app.post("/pedidos", status_code=201)
async def abrir_pedido(corpo: CorpoPedido) -> JSONResponse:
    pedido = novo_pedido(uuid.uuid4().hex, corpo.texto)
    pedido["_texto"] = corpo.texto
    registrar_trilha(pedido, "pedido_aberto", {"texto": corpo.texto})
    app.state.repo.salvar(pedido)
    await _avancar_extracao(pedido)
    return JSONResponse(status_code=201, content=visao_publica(pedido))


@app.post("/pedidos/{pedido_id}/respostas")
async def responder(pedido_id: str, corpo: CorpoResposta) -> JSONResponse:
    pedido = app.state.repo.obter(pedido_id)
    if pedido is None:
        return JSONResponse(status_code=404, content={"erro": "pedido não encontrado"})

    pendencia = pedido.get("pendencia")
    if pendencia is None or corpo.pendencia_id != pendencia["id"]:
        return JSONResponse(status_code=409, content={"erro": "não há pendência com esse id nesse pedido"})

    if pendencia["tipo"] == "dado_faltante":
        texto_resp = str(corpo.resposta.get("texto", "")).strip()
        registrar_trilha(pedido, "resposta_rh", {"resposta": corpo.resposta})
        pedido["_texto"] = f"{pedido['_texto']} {texto_resp}".strip()
        pedido["pendencia"] = None
        app.state.repo.salvar(pedido)
        await _avancar_extracao(pedido)
        return JSONResponse(status_code=200, content=visao_publica(pedido))

    # Aprovação do gestor.
    aprovado = bool(corpo.resposta.get("aprovado"))
    registrar_trilha(pedido, "resposta_rh", {"resposta": corpo.resposta})
    pedido["pendencia"] = None
    app.state.repo.salvar(pedido)
    await app.state.motor.retomar_aprovacao(pedido, pedido["_resolvido"], aprovado)
    return JSONResponse(status_code=200, content=visao_publica(pedido))


@app.get("/pedidos/{pedido_id}")
async def consultar(pedido_id: str) -> JSONResponse:
    pedido = app.state.repo.obter(pedido_id)
    if pedido is None:
        return JSONResponse(status_code=404, content={"erro": "pedido não encontrado"})
    return JSONResponse(status_code=200, content=visao_publica(pedido))


@app.get("/pedidos/{pedido_id}/trilha")
async def trilha(pedido_id: str) -> JSONResponse:
    pedido = app.state.repo.obter(pedido_id)
    if pedido is None:
        return JSONResponse(status_code=404, content={"erro": "pedido não encontrado"})
    return JSONResponse(status_code=200, content=pedido["trilha"])
