"""Garantia 3 — cada acesso acontece uma vez só.

Cliente dos quatro sistemas simulados da Nimbus. Cada operação de escrita é
idempotente e resistente a falhas (503/504/lento), respeitando o jeito de cada
sistema lidar com a chamada repetida:

- E-mail: 409 ("já existe") é sucesso; retenta em erro.
- GitHub: idempotente por natureza; retenta em erro.
- Chat: usa `Idempotency-Key` estável por (pedido, canal, e-mail), então a
  repetição vira "já existia" em vez de duplicar.
- Nuvem: não tem chave; por isso CONSULTAMOS antes de criar e, em caso de erro,
  consultamos de novo para ver se o efeito foi gravado (modo `grava_e_falha`)
  antes de retentar. Assim nenhuma chamada no registro tem efeito `duplicado`.

Nunca criamos o acesso repetido para limpar depois.
"""

from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

import httpx

from esteira.config import BACKOFF_INICIAL_S, MAX_TENTATIVAS, URL_SISTEMAS

# Assinatura do registrador da trilha: (etapa, detalhe) -> None.
Registrar = Callable[[str, dict], None]

# Status que indicam falha transitória e pedem retentativa.
_TRANSITORIOS = {503, 504}


def _nulo(etapa: str, detalhe: dict) -> None:  # pragma: no cover - padrão
    return None


class ClienteSistemas:
    def __init__(self, url: str = URL_SISTEMAS, timeout: float = 30.0) -> None:
        self._url = url
        self._cliente = httpx.AsyncClient(base_url=url, timeout=timeout)

    async def aclose(self) -> None:
        await self._cliente.aclose()

    async def __aenter__(self) -> "ClienteSistemas":
        return self

    async def __aexit__(self, *_exc) -> None:
        await self.aclose()

    # --- Núcleo de retentativa ---

    async def _com_retry(
        self,
        descricao: str,
        chamada: Callable[[], Awaitable[httpx.Response]],
        sucesso: Callable[[httpx.Response], bool],
        registrar: Registrar,
    ) -> httpx.Response:
        """Repete `chamada` até ser sucesso, com backoff. `sucesso` decide o fim."""
        atraso = BACKOFF_INICIAL_S
        ultima: httpx.Response | None = None
        for tentativa in range(1, MAX_TENTATIVAS + 1):
            try:
                resp = await chamada()
            except httpx.HTTPError as erro:
                registrar("chamada_sistema", {"operacao": descricao, "tentativa": tentativa, "erro": str(erro)})
                await asyncio.sleep(atraso)
                atraso *= 2
                continue
            ultima = resp
            if sucesso(resp):
                registrar("chamada_sistema", {
                    "operacao": descricao, "tentativa": tentativa, "status": resp.status_code,
                })
                return resp
            registrar("chamada_sistema", {
                "operacao": descricao, "tentativa": tentativa, "status": resp.status_code,
                "retentar": resp.status_code in _TRANSITORIOS,
            })
            if resp.status_code not in _TRANSITORIOS:
                return resp  # erro não transitório: devolve para o chamador tratar
            await asyncio.sleep(atraso)
            atraso *= 2
        raise RuntimeError(f"{descricao}: esgotou as tentativas (última resposta: {ultima})")

    # ---------------- E-MAIL ----------------

    async def provisionar_email(self, email: str, registrar: Registrar = _nulo) -> list[dict]:
        resp = await self._com_retry(
            f"email POST contas {email}",
            lambda: self._cliente.post("/email/contas", json={"email": email}),
            lambda r: r.status_code in (201, 409),  # 409 = já existe (sucesso idempotente)
            registrar,
        )
        return [{"sistema": "email", "recurso": "conta", "efeito": "criado" if resp.status_code == 201 else "ja_existia"}]

    async def revogar_email(self, email: str, registrar: Registrar = _nulo) -> list[dict]:
        await self._com_retry(
            f"email DELETE conta {email}",
            lambda: self._cliente.delete(f"/email/contas/{email}"),
            lambda r: r.status_code in (204, 404),  # 404 = já não existe (sucesso)
            registrar,
        )
        return [{"sistema": "email", "recurso": "conta"}]

    # ---------------- GITHUB ----------------

    async def provisionar_github(self, email: str, times: list[str], registrar: Registrar = _nulo) -> list[dict]:
        criados = []
        for time in times:
            await self._com_retry(
                f"github PUT {time}:{email}",
                lambda time=time: self._cliente.put(f"/github/times/{time}/membros/{email}"),
                lambda r: r.status_code == 200,  # idempotente por natureza
                registrar,
            )
            criados.append({"sistema": "github", "recurso": time})
        return criados

    async def revogar_github(self, email: str, times: list[str], registrar: Registrar = _nulo) -> list[dict]:
        revogados = []
        for time in times:
            await self._com_retry(
                f"github DELETE {time}:{email}",
                lambda time=time: self._cliente.delete(f"/github/times/{time}/membros/{email}"),
                lambda r: r.status_code == 204,
                registrar,
            )
            revogados.append({"sistema": "github", "recurso": time})
        return revogados

    # ---------------- CHAT ----------------

    async def provisionar_chat(
        self, email: str, canais: list[str], pedido_id: str, registrar: Registrar = _nulo
    ) -> list[dict]:
        criados = []
        for canal in canais:
            chave = f"{pedido_id}:{canal}:{email}"
            await self._com_retry(
                f"chat POST {canal}:{email}",
                lambda canal=canal, chave=chave: self._cliente.post(
                    f"/chat/canais/{canal}/membros",
                    json={"email": email},
                    headers={"Idempotency-Key": chave},
                ),
                lambda r: r.status_code in (200, 201),  # chave estável => 200 na repetição
                registrar,
            )
            criados.append({"sistema": "chat", "recurso": canal})
        return criados

    async def revogar_chat(self, email: str, canais: list[str], registrar: Registrar = _nulo) -> list[dict]:
        revogados = []
        for canal in canais:
            await self._com_retry(
                f"chat DELETE {canal}:{email}",
                lambda canal=canal: self._cliente.delete(f"/chat/canais/{canal}/membros/{email}"),
                lambda r: r.status_code in (204, 404),
                registrar,
            )
            revogados.append({"sistema": "chat", "recurso": canal})
        return revogados

    # ---------------- NUVEM ----------------

    async def _contar_nuvem(self, email: str, papel: str) -> int:
        """Quantas atribuições (email, papel) existem agora. GET não sofre falha."""
        resp = await self._cliente.get("/nuvem/papeis", params={"email": email})
        resp.raise_for_status()
        return sum(1 for a in resp.json().get("atribuicoes", []) if a["papel"] == papel)

    async def provisionar_nuvem(self, email: str, papeis: list[str], registrar: Registrar = _nulo) -> list[dict]:
        criados = []
        for papel in papeis:
            atraso = BACKOFF_INICIAL_S
            for tentativa in range(1, MAX_TENTATIVAS + 1):
                # CONSULTA antes de criar: se já existe, não cria de novo (evita duplicado).
                if await self._contar_nuvem(email, papel) >= 1:
                    registrar("chamada_sistema", {"operacao": f"nuvem ja_atribuido {papel}", "tentativa": tentativa})
                    break
                try:
                    resp = await self._cliente.post("/nuvem/papeis", json={"email": email, "papel": papel})
                except httpx.HTTPError as erro:
                    registrar("chamada_sistema", {"operacao": f"nuvem POST {papel}", "tentativa": tentativa, "erro": str(erro)})
                    await asyncio.sleep(atraso)
                    atraso *= 2
                    continue
                registrar("chamada_sistema", {"operacao": f"nuvem POST {papel}", "tentativa": tentativa, "status": resp.status_code})
                if resp.status_code == 201:
                    break
                # 503 (não gravou) ou 504 (gravou e falhou): o topo do laço reconsulta
                # e decide se precisa (ou não) retentar — por isso nunca duplicamos.
                await asyncio.sleep(atraso)
                atraso *= 2
            else:
                raise RuntimeError(f"nuvem: esgotou as tentativas para o papel {papel}")
            criados.append({"sistema": "nuvem", "recurso": papel})
        return criados

    async def revogar_nuvem(self, email: str, registrar: Registrar = _nulo) -> list[dict]:
        """Remove TODAS as atribuições da pessoa na nuvem, insistindo até zerar."""
        atraso = BACKOFF_INICIAL_S
        revogados: list[dict] = []
        for tentativa in range(1, MAX_TENTATIVAS + 1):
            resp = await self._cliente.get("/nuvem/papeis", params={"email": email})
            resp.raise_for_status()
            atribuicoes = resp.json().get("atribuicoes", [])
            if not atribuicoes:
                break
            houve_erro = False
            for atr in atribuicoes:
                try:
                    r = await self._cliente.delete(f"/nuvem/papeis/{atr['id']}")
                except httpx.HTTPError as erro:
                    registrar("chamada_sistema", {"operacao": f"nuvem DELETE {atr['id']}", "tentativa": tentativa, "erro": str(erro)})
                    houve_erro = True
                    continue
                registrar("chamada_sistema", {"operacao": f"nuvem DELETE {atr['id']}", "tentativa": tentativa, "status": r.status_code})
                if r.status_code not in (204, 404):
                    houve_erro = True
                else:
                    revogados.append({"sistema": "nuvem", "recurso": atr["papel"]})
            if not houve_erro:
                # Reconsulta no topo garante que não sobrou nada mesmo com grava_e_falha.
                continue
            await asyncio.sleep(atraso)
            atraso *= 2
        else:
            raise RuntimeError("nuvem: esgotou as tentativas ao revogar")
        return revogados
