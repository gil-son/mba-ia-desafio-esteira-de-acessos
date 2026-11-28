"""O grafo do workflow (ADK) — nós de código, ramos paralelos, junção e pausa.

Garantias 4 e 5 (paralelismo e desligamento sem sobra) e o lado de execução das
Garantias 1 e 2 vivem aqui. O modelo não participa deste grafo: todos os nós são
código determinístico.

Estrutura:
- Admissão: `ParallelAgent` com dois ramos —
    (1) `ProvisionarComuns`: cria em paralelo os acessos não sensíveis nos quatro
        sistemas; (2) `Sensiveis` = `SequentialAgent[AprovacaoGate -> ProvisionarSensiveis]`.
    O `AprovacaoGate` emite um long-running function call e pausa SÓ o seu ramo
    (o ramo de comuns segue até o fim); a API retoma com a decisão do gestor.
- Desligamento: `ParallelAgent` que revoga os quatro sistemas em paralelo.
- Um `Roteador` escolhe o sub-grafo conforme o tipo do pedido.

As dependências de execução (pedido, cliente dos sistemas, acessos calculados)
ficam num registro por sessão, para os nós (que são modelos pydantic) ficarem
leves e o grafo poder ser reconstruído igual após um reinício da API.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncGenerator, Optional

from google.adk.agents import BaseAgent, ParallelAgent, SequentialAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events.event import Event
from google.genai import types

from esteira.armazenamento import RepositorioPedidos, registrar_trilha
from esteira.politica import Acessos, calcular_acessos, separar_sensiveis, universo_canais, universo_times_github
from esteira.sistemas import ClienteSistemas

NOME_FC_APROVACAO = "aprovacao_gestor"


@dataclass
class ExecCtx:
    """Tudo que os nós de código precisam para executar um pedido."""

    pedido: dict[str, Any]
    repo: RepositorioPedidos
    cliente: ClienteSistemas
    resolvido: dict[str, Any]
    comuns: Acessos
    sensiveis: Acessos
    decisao_aprovacao: Optional[bool] = None


# Registro por session_id (= pedido_id). Repovoado pela API antes de retomar.
REGISTRO: dict[str, ExecCtx] = {}


def _registrador(exec_ctx: ExecCtx):
    def registrar(etapa: str, detalhe: Any) -> None:
        registrar_trilha(exec_ctx.pedido, etapa, detalhe)
        exec_ctx.repo.salvar(exec_ctx.pedido)

    return registrar


def _adicionar_criados(exec_ctx: ExecCtx, itens: list[dict]) -> None:
    exec_ctx.pedido["acessos"]["criados"].extend(itens)
    exec_ctx.repo.salvar(exec_ctx.pedido)


def _adicionar_revogados(exec_ctx: ExecCtx, itens: list[dict]) -> None:
    exec_ctx.pedido["acessos"]["revogados"].extend(itens)
    exec_ctx.repo.salvar(exec_ctx.pedido)


def _evento_texto(ctx: InvocationContext, autor: str, texto: str) -> Event:
    return Event(
        invocation_id=ctx.invocation_id,
        author=autor,
        content=types.Content(role="model", parts=[types.Part(text=texto)]),
    )


async def _provisionar_em_paralelo(exec_ctx: ExecCtx, acessos: Acessos) -> list[dict]:
    """Atende os quatro sistemas em paralelo para o conjunto de acessos dado."""
    c = exec_ctx.cliente
    email = exec_ctx.resolvido["email"]
    pid = exec_ctx.pedido["pedido_id"]
    reg = _registrador(exec_ctx)
    tarefas = []
    if acessos.email:
        tarefas.append(c.provisionar_email(email, reg))
    if acessos.times_github:
        tarefas.append(c.provisionar_github(email, acessos.times_github, reg))
    if acessos.canais:
        tarefas.append(c.provisionar_chat(email, acessos.canais, pid, reg))
    if acessos.papeis_nuvem:
        tarefas.append(c.provisionar_nuvem(email, acessos.papeis_nuvem, reg))
    resultados = await asyncio.gather(*tarefas)
    return [item for sub in resultados for item in sub]


# ----------------------------- ADMISSÃO -----------------------------


class ProvisionarComuns(BaseAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        exec_ctx = REGISTRO[ctx.session.id]
        criados = await _provisionar_em_paralelo(exec_ctx, exec_ctx.comuns)
        _adicionar_criados(exec_ctx, criados)
        yield _evento_texto(ctx, self.name, f"acessos comuns criados: {len(criados)}")


class AprovacaoGate(BaseAgent):
    """Pausa o ramo sensível até o gestor responder (long-running FC)."""

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        exec_ctx = REGISTRO[ctx.session.id]

        # Já existe resposta do gestor nesta sessão? (retomada / pós-restart)
        for ev in ctx.session.events:
            for fr in ev.get_function_responses():
                if fr.name == NOME_FC_APROVACAO:
                    aprovado = bool((fr.response or {}).get("aprovado"))
                    exec_ctx.decisao_aprovacao = aprovado
                    registrar_trilha(exec_ctx.pedido, "decisao_gestor", {"aprovado": aprovado})
                    exec_ctx.repo.salvar(exec_ctx.pedido)
                    yield _evento_texto(ctx, self.name, f"decisão do gestor: {aprovado}")
                    return

        # Ainda não respondido: emite o function call e pausa este ramo.
        fc_id = f"aprov-{uuid.uuid4().hex[:10]}"
        gestor = exec_ctx.resolvido.get("gestor") or {}
        sensiveis = [{"sistema": s, "recurso": r} for s, r in exec_ctx.sensiveis.itens()]
        registrar_trilha(exec_ctx.pedido, "aprovacao_solicitada", {"gestor": gestor, "sensiveis": sensiveis})
        exec_ctx.repo.salvar(exec_ctx.pedido)
        yield Event(
            invocation_id=ctx.invocation_id,
            author=self.name,
            content=types.Content(role="model", parts=[types.Part(
                function_call=types.FunctionCall(
                    id=fc_id,
                    name=NOME_FC_APROVACAO,
                    args={
                        "mensagem": f"{gestor.get('nome', 'O gestor')} precisa aprovar os acessos sensíveis.",
                        "gestor": gestor,
                        "sensiveis": sensiveis,
                    },
                ))]),
            long_running_tool_ids={fc_id},
        )


class ProvisionarSensiveis(BaseAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        exec_ctx = REGISTRO[ctx.session.id]
        if exec_ctx.decisao_aprovacao:
            criados = await _provisionar_em_paralelo(exec_ctx, exec_ctx.sensiveis)
            _adicionar_criados(exec_ctx, criados)
            yield _evento_texto(ctx, self.name, f"acessos sensíveis criados: {len(criados)}")
        else:
            yield _evento_texto(ctx, self.name, "acessos sensíveis recusados — nada criado")


# --------------------------- DESLIGAMENTO ---------------------------


class RevogarEmail(BaseAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        e = REGISTRO[ctx.session.id]
        _adicionar_revogados(e, await e.cliente.revogar_email(e.resolvido["email"], _registrador(e)))
        yield _evento_texto(ctx, self.name, "e-mail revogado")


class RevogarGithub(BaseAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        e = REGISTRO[ctx.session.id]
        itens = await e.cliente.revogar_github(e.resolvido["email"], universo_times_github(), _registrador(e))
        _adicionar_revogados(e, itens)
        yield _evento_texto(ctx, self.name, "github revogado")


class RevogarChat(BaseAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        e = REGISTRO[ctx.session.id]
        itens = await e.cliente.revogar_chat(e.resolvido["email"], universo_canais(), _registrador(e))
        _adicionar_revogados(e, itens)
        yield _evento_texto(ctx, self.name, "chat revogado")


class RevogarNuvem(BaseAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        e = REGISTRO[ctx.session.id]
        _adicionar_revogados(e, await e.cliente.revogar_nuvem(e.resolvido["email"], _registrador(e)))
        yield _evento_texto(ctx, self.name, "nuvem revogada")


# ----------------------------- ROTEAMENTO -----------------------------


def _grafo_admissao(exec_ctx: ExecCtx) -> BaseAgent:
    if exec_ctx.sensiveis.itens():
        # Dois ramos em paralelo: os comuns são criados enquanto o ramo sensível
        # espera o gestor. A pausa do gate afeta só o próprio ramo (a junção do
        # ParallelAgent só espera depois que o ramo de comuns termina).
        return ParallelAgent(
            name="admissao",
            sub_agents=[
                ProvisionarComuns(name="provisionar_comuns"),
                SequentialAgent(
                    name="ramo_sensivel",
                    sub_agents=[
                        AprovacaoGate(name="aprovacao_gate"),
                        ProvisionarSensiveis(name="provisionar_sensiveis"),
                    ],
                ),
            ],
        )
    return ParallelAgent(name="admissao", sub_agents=[ProvisionarComuns(name="provisionar_comuns")])


def _grafo_desligamento() -> BaseAgent:
    return ParallelAgent(
        name="desligamento",
        sub_agents=[
            RevogarEmail(name="revogar_email"),
            RevogarGithub(name="revogar_github"),
            RevogarChat(name="revogar_chat"),
            RevogarNuvem(name="revogar_nuvem"),
        ],
    )


def construir_root(exec_ctx: ExecCtx) -> BaseAgent:
    """Roteia pelo tipo do pedido e devolve o grafo. A estrutura é determinística
    (tipo + presença de sensíveis), então é reconstruída idêntica ao retomar após
    um reinício da API."""
    if exec_ctx.resolvido["tipo"] == "admissao":
        return _grafo_admissao(exec_ctx)
    return _grafo_desligamento()


def preparar_exec_ctx(
    pedido: dict[str, Any],
    resolvido: dict[str, Any],
    repo: RepositorioPedidos,
    cliente: ClienteSistemas,
) -> ExecCtx:
    """Calcula a política (Garantia 1) e separa comuns/sensíveis para a execução."""
    if resolvido["tipo"] == "admissao":
        acessos = calcular_acessos(resolvido["time"], resolvido["nivel"])
        comuns, sensiveis = separar_sensiveis(acessos)
    else:
        comuns, sensiveis = Acessos(email=False), Acessos(email=False)
    return ExecCtx(
        pedido=pedido, repo=repo, cliente=cliente, resolvido=resolvido,
        comuns=comuns, sensiveis=sensiveis,
    )
