"""Motor de execução — Runner/App do ADK com sessões persistentes e retomada.

Roda o grafo do workflow de um pedido, detecta a pausa de aprovação (long-running
function call) e a retoma pela API com a decisão do gestor. As sessões ficam num
`DatabaseSessionService` (SQLite), com `ResumabilityConfig`, para a pendência de
aprovação sobreviver a um reinício da API (Garantia 2).
"""

from __future__ import annotations

import warnings
from typing import Any, Optional

from google.adk.apps.app import App, ResumabilityConfig
from google.adk.runners import Runner
from google.adk.sessions import DatabaseSessionService
from google.genai import types

from esteira.armazenamento import RepositorioPedidos, registrar_trilha
from esteira.config import db_url_sessoes
from esteira.sistemas import ClienteSistemas
from esteira.workflow import REGISTRO, ExecCtx, construir_root, preparar_exec_ctx

warnings.filterwarnings("ignore")  # silencia avisos [EXPERIMENTAL]/deprecation do ADK

APP_NAME = "esteira"
USER = "rh"


class Motor:
    def __init__(self, repo: RepositorioPedidos, cliente: ClienteSistemas) -> None:
        self._repo = repo
        self._cliente = cliente
        self._sessions = DatabaseSessionService(db_url=db_url_sessoes())

    def _runner(self, exec_ctx: ExecCtx) -> Runner:
        root = construir_root(exec_ctx)
        app = App(name=APP_NAME, root_agent=root, resumability_config=ResumabilityConfig(is_resumable=True))
        return Runner(app=app, session_service=self._sessions)

    async def iniciar(self, pedido: dict[str, Any], resolvido: dict[str, Any]) -> None:
        """Começa o provisionamento. Conclui o pedido ou o deixa aguardando aprovação."""
        pid = pedido["pedido_id"]
        exec_ctx = preparar_exec_ctx(pedido, resolvido, self._repo, self._cliente)
        REGISTRO[pid] = exec_ctx
        pedido["_sessao_id"] = pid
        self._repo.salvar(pedido)
        await self._sessions.create_session(app_name=APP_NAME, user_id=USER, session_id=pid)
        runner = self._runner(exec_ctx)
        gatilho = types.Content(role="user", parts=[types.Part(text="iniciar")])
        await self._consumir(runner, pedido, gatilho)

    async def retomar_aprovacao(self, pedido: dict[str, Any], resolvido: dict[str, Any], aprovado: bool) -> None:
        """Retoma a invocação pausada com a decisão do gestor (inclui pós-restart)."""
        pid = pedido["pedido_id"]
        exec_ctx = preparar_exec_ctx(pedido, resolvido, self._repo, self._cliente)
        REGISTRO[pid] = exec_ctx
        runner = self._runner(exec_ctx)
        fc = pedido["_fc_pendente"]
        resposta = types.Content(role="user", parts=[types.Part(
            function_response=types.FunctionResponse(
                id=fc["id"], name=fc["name"], response={"aprovado": aprovado}))])
        pedido["_fc_pendente"] = None
        self._repo.salvar(pedido)
        await self._consumir(runner, pedido, resposta)

    async def _consumir(self, runner: Runner, pedido: dict[str, Any], mensagem: types.Content) -> None:
        pid = pedido["pedido_id"]
        pausa: Optional[tuple[str, str, dict]] = None
        try:
            async for ev in runner.run_async(user_id=USER, session_id=pid, new_message=mensagem):
                for fc in ev.get_function_calls():
                    if ev.long_running_tool_ids and fc.id in ev.long_running_tool_ids:
                        pausa = (fc.id, fc.name, dict(fc.args or {}))
        except Exception as erro:  # provisionamento esgotou as tentativas, por exemplo
            pedido["situacao"] = "falhou"
            pedido["pendencia"] = None
            pedido["_fase"] = "falhou"
            registrar_trilha(pedido, "falhou", {"erro": str(erro)})
            self._repo.salvar(pedido)
            return
        if pausa:
            self._marcar_aprovacao_pendente(pedido, *pausa)
        else:
            self._concluir(pedido)

    def _marcar_aprovacao_pendente(self, pedido: dict, fc_id: str, fc_name: str, args: dict) -> None:
        pedido["_fc_pendente"] = {"id": fc_id, "name": fc_name}
        pedido["situacao"] = "aguardando_resposta"
        pedido["pendencia"] = {
            "id": fc_id,
            "tipo": "aprovacao",
            "mensagem": args.get("mensagem", "Aprovação do gestor necessária."),
            "gestor": args.get("gestor"),
            "sensiveis": args.get("sensiveis", []),
        }
        pedido["_fase"] = "aguardando_aprovacao"
        self._repo.salvar(pedido)

    def _concluir(self, pedido: dict) -> None:
        pedido["situacao"] = "concluido"
        pedido["pendencia"] = None
        pedido["_fc_pendente"] = None
        pedido["_fase"] = "concluido"
        registrar_trilha(pedido, "concluido", {"acessos": pedido["acessos"]})
        self._repo.salvar(pedido)
