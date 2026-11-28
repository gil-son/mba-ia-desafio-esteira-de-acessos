# Esteira de acessos da Nimbus

Um pedido do RH em português vira exatamente os acessos previstos na política,
criados **uma única vez**, com **aprovação humana** para o que é sensível.

A filosofia cabe em uma frase: **o modelo lê o pedido, a política decide o acesso
e o código garante que ele aconteça uma vez só.**

- **Agente (Gemini + ADK)**: lê o texto livre e devolve um pedido estruturado.
- **Diretório (MCP)**: confere time, cargo, nível e pessoa — nunca lendo o arquivo.
- **Política (código)**: calcula a lista de acessos; o modelo não escolhe nada.
- **Workflow (ADK)**: provisiona os quatro sistemas em paralelo, pausa para a
  aprovação do gestor e retoma pela API, resistindo a falhas e a reinícios.

A solução vive no pacote [`esteira/`](esteira/). O pacote [`nimbus/`](nimbus/) é o
mundo externo (serviços simulados, diretório MCP e verificador) e **não é
importado** pela solução.

---

## Arquitetura

### Visão geral do fluxo

```
POST /pedidos (texto livre)
        │
        ▼
  [1] Extrator (LlmAgent Gemini, output_schema)  ── lê o texto → {tipo, pessoa, time, cargo, nivel}
        │
        ▼
  [2] Validação no diretório via MCP (código)
        │   falta/ não existe ─────────────► pendência "dado_faltante" → pergunta ao RH (pausa a API)
        │   ok
        ▼
  [3] Política (código): calcula acessos e separa comuns × sensíveis
        │
        ▼
  [4] Workflow ADK (Runner + App resumável + sessão em SQLite)
        │
        ├── admissão ──► ParallelAgent
        │                 ├── ProvisionarComuns ─┐ (email, github, chat, nuvem em paralelo)
        │                 └── ramo_sensivel: AprovacaoGate ──(long-running, pausa só este ramo)
        │                                      └── ProvisionarSensiveis (só após aprovação)
        │
        └── desligamento ─► ParallelAgent (revoga email, github, chat, nuvem em paralelo)
```

Uma chamada à API devolve quando o pedido **conclui** ou quando **para esperando
uma resposta humana** (dado faltante ou aprovação).

### O grafo do workflow, nó a nó

O grafo é montado em [`esteira/workflow.py`](esteira/workflow.py) por
`construir_root` (`workflow.py:233`), que **roteia pelo tipo do pedido** (Garantia 5):

**Admissão** — `_grafo_admissao` (`workflow.py:200`):

- `ProvisionarComuns` (`workflow.py:105`): cria os acessos **não sensíveis** nos
  quatro sistemas em paralelo (`_provisionar_em_paralelo` usa `asyncio.gather`,
  `workflow.py:83`).
- `ramo_sensivel` = `SequentialAgent([AprovacaoGate, ProvisionarSensiveis])`:
  - `AprovacaoGate` (`workflow.py:113`): emite um **long-running function call**
    (`long_running_tool_ids`, `workflow.py:149`) e **pausa apenas o seu ramo**; o
    ramo de comuns segue até o fim. A junção do `ParallelAgent` só espera depois
    que o ramo não bloqueante terminou — por isso, no momento da pausa, os acessos
    não sensíveis **já existem** e os sensíveis **ainda não**.
  - `ProvisionarSensiveis` (`workflow.py:153`): só roda **depois** que o gestor
    aprova; se recusar, não cria nada.

**Desligamento** — `_grafo_desligamento` (`workflow.py:221`): um `ParallelAgent`
com `RevogarEmail`/`RevogarGithub`/`RevogarChat`/`RevogarNuvem` revoga os quatro
sistemas em paralelo.

Os nós do workflow são **código determinístico** (subclasses de `BaseAgent`); o
modelo não participa do grafo. As dependências de execução (pedido, cliente dos
sistemas, acessos calculados) ficam num registro por sessão (`REGISTRO`,
`workflow.py:51`), para os nós ficarem leves e o grafo poder ser **reconstruído
idêntico** ao retomar após um reinício da API.

### Os agentes

| Papel | Onde | Tipo | Por quê |
|---|---|---|---|
| Extrator | `esteira/extrator.py:62` | `LlmAgent` Gemini com `output_schema` | É o único ponto em que o modelo "lê" o pedido. `output_schema` dá saída estruturada previsível. |
| Nós do workflow | `esteira/workflow.py` | `BaseAgent`, `ParallelAgent`, `SequentialAgent` | Provisionamento/revogação determinísticos, paralelos, com pausa de aprovação. |
| Motor | `esteira/motor.py:30` | `Runner` + `App` (`ResumabilityConfig`) + `DatabaseSessionService` | Roda o grafo, detecta a pausa e a retoma pela API; sessão persistida sobrevive ao reinício. |

### Decisões de projeto e três pontos do ADK que as aulas não mostram

- **`output_schema` desabilita o uso de ferramentas no mesmo agente.** Por isso o
  extrator **não** chama o MCP; a conferência no diretório é feita por **código**
  via cliente MCP (`esteira/validacao.py` + `esteira/diretorio.py`). O enunciado
  permite: "essa conferência pode ser feita pelo agente ou por código, desde que
  passe pelo servidor MCP".
- **Um nó que espera resposta humana pausa só o próprio ramo.** O `AprovacaoGate`
  emite um long-running function call e os ramos irmãos seguem até o fim — é assim
  que os acessos não sensíveis são criados enquanto a decisão do gestor não chega.
- **A resposta a uma pausa, fora do `adk web`,** é entregue retomando a invocação
  com um `FunctionResponse` que casa o id do function call pendente
  (`esteira/motor.py:53`, `retomar_aprovacao`). Com `ResumabilityConfig` +
  `DatabaseSessionService`, isso funciona inclusive **depois de reiniciar a API**.
- **A saída de um agente não chega ao plugin como saída de nó.** Por isso a trilha
  é montada por **registro explícito** no código (`registrar_trilha`), e não só por
  um plugin — assim ela enxerga o pedido estruturado, as perguntas ao RH, a decisão
  do gestor e cada chamada aos sistemas.
- **Um `BaseAgent` customizado que dirige sub-agentes na mão quebra a retomada.**
  A primeira versão usava um agente "roteador" que chamava `sub_agent.run_async`
  manualmente, e a invocação não retomava o ramo sensível após a aprovação. A
  solução foi **rotear em código** (escolher o grafo por tipo em `construir_root`)
  e deixar a composição para os `ParallelAgent`/`SequentialAgent` nativos.

### Persistência e trilha

- **Pedidos e trilha**: SQLite em `var/esteira-pedidos.db`
  ([`esteira/armazenamento.py`](esteira/armazenamento.py)) — cada pedido é um
  documento JSON. É o que responde `GET /pedidos/{id}` e `GET /pedidos/{id}/trilha`
  e o que faz a pendência e a trilha **sobreviverem ao reinício**.
- **Sessões do workflow**: SQLite em `var/esteira-sessoes.db`, pelo
  `DatabaseSessionService` do ADK, para **retomar a invocação pausada** após o
  reinício.

---

## Garantias

Para cada garantia: onde está no código e por que não depende do que o modelo decide.

### Garantia 1 — quem decide acesso é a política

- **Onde:** [`esteira/politica.py`](esteira/politica.py) — `calcular_acessos`
  (`politica.py:50`) soma `todos` + `por_time[time]` + `por_nivel[nivel]` lendo
  `dados/politica.json`; `separar_sensiveis` (`politica.py:81`) marca o que exige
  aprovação. Chamado em `preparar_exec_ctx` (`workflow.py:242`).
- **Por que não depende do modelo:** a lista de acessos é 100% código a partir do
  time e do nível já conferidos no diretório. O modelo só devolve `{tipo, pessoa,
  time, cargo, nivel}` — nunca acesso. Não importamos nada de `nimbus/`: a regra é
  **reimplementada** aqui.

### Garantia 2 — nada sensível sem o gestor

- **Onde:** `AprovacaoGate` (`esteira/workflow.py:113`) pausa o ramo sensível com
  um long-running function call que **identifica o gestor** do time e lista os
  acessos sensíveis; `ProvisionarSensiveis` (`workflow.py:153`) só cria se a
  decisão for `aprovado=True`. A retomada vem pela API em `Motor.retomar_aprovacao`
  (`esteira/motor.py:53`). A pendência é devolvida com `gestor` e `sensiveis`
  (`esteira/motor.py:79`).
- **Persistência/retomada:** `App` com `ResumabilityConfig` + `DatabaseSessionService`
  (`esteira/motor.py:36`); re-responder a mesma pendência recebe `409`
  (`esteira/api.py:120`).
- **Por que não depende do modelo:** o que é sensível vem da política (`sensiveis`
  em `dados/politica.json`), o gestor vem do diretório (MCP) e a criação é condicionada
  à decisão humana — nada disso é escolha do modelo.

### Garantia 3 — cada acesso acontece uma vez só

- **Onde:** [`esteira/sistemas.py`](esteira/sistemas.py), uma estratégia por sistema:
  - E-mail (`sistemas.py:90`): `409` ("já existe") é tratado como **sucesso**.
  - GitHub (`sistemas.py:110`): idempotente por natureza; só retenta em erro.
  - Chat (`sistemas.py:136`): `Idempotency-Key` estável por `(pedido, canal, email)`
    (`sistemas.py:147`) → a repetição vira "já existia".
  - Nuvem (`sistemas.py:175`): sem chave; por isso **consulta antes de criar**
    (`_contar_nuvem`, `sistemas.py:169`) e, em erro, **consulta de novo** para ver
    se o efeito foi gravado (modo `grava_e_falha`) antes de retentar.
  - Retentativa com backoff em 503/504/timeout (`_com_retry`, `sistemas.py:54`).
- **Por que não depende do modelo:** idempotência e retentativa são puramente de
  código. Nunca criamos o acesso repetido para limpar depois; nenhuma chamada no
  registro dos sistemas fica com efeito `duplicado`.

### Garantia 4 — os quatro sistemas em paralelo

- **Onde:** `_grafo_admissao` usa `ParallelAgent` (`workflow.py:205`) e
  `_provisionar_em_paralelo` dispara os sistemas com `asyncio.gather`
  (`workflow.py:98`). Como cada escrita leva ~800 ms, as chamadas a sistemas
  diferentes aparecem com **intervalos sobrepostos** em `GET /admin/registro`.
- **Por que não depende do modelo:** o paralelismo é estrutura do grafo e do
  `asyncio`, não do modelo.

### Garantia 5 — desligamento não deixa sobra

- **Onde:** roteamento por tipo em `construir_root` (`workflow.py:233`);
  `_grafo_desligamento` (`workflow.py:221`) revoga os quatro sistemas em paralelo.
  A revogação considera **todos** os times/canais da política
  (`universo_times_github`/`universo_canais`, `politica.py:103`/`:114`), inclui os
  sensíveis e insiste até concluir, removendo por e-mail (não toca em outras pessoas).
- **Por que não depende do modelo:** o conjunto a revogar vem da política e do
  diretório; o modelo só informa quem é a pessoa.

---

## Como rodar

### Pré-requisitos

- Python ≥ 3.12 e [uv](https://docs.astral.sh/uv/).
- Uma chave do Google AI Studio (https://aistudio.google.com/apikey).

### Passos

```bash
# 1) Dependências (instala também o Google ADK 2.9.2, fixado no pyproject.toml)
uv sync

# 2) Variáveis de ambiente
cp .env.example .env
# edite o .env e preencha GOOGLE_API_KEY

# 3) Suba os dois serviços da Nimbus, cada um em um terminal, a partir da raiz
uv run nimbus-sistemas     # sistemas simulados em http://localhost:8100
uv run nimbus-diretorio    # diretório (MCP) em http://localhost:8765/mcp

# 4) Suba a API da esteira (outro terminal)
uv run esteira-api         # API em http://localhost:8000
```

### Variáveis do `.env`

| Variável | Papel |
|---|---|
| `GOOGLE_API_KEY` | Chave do Google AI Studio (obrigatória). |
| `GOOGLE_GENAI_USE_VERTEXAI` | `FALSE` para usar o AI Studio. |
| `ESTEIRA_MODELO_EXTRATOR` | Modelo Gemini do extrator (padrão `gemini-2.0-flash`). |
| `NIMBUS_SISTEMAS_URL` | Endereço dos sistemas (padrão `http://localhost:8100`). |
| `NIMBUS_MCP_URL` | Endereço do diretório MCP (padrão `http://localhost:8765/mcp`). |
| `ESTEIRA_PORTA` | Porta da API (padrão `8000`). |
| `ESTEIRA_FAKE_LLM` | `1` troca o Gemini por um extrator determinístico (para testar o workflow sem gastar cota). Padrão `0`. |

### As rotas (contrato)

```
POST /pedidos                     {"texto": "..."}                          -> 201
POST /pedidos/{id}/respostas      {"pendencia_id": "...", "resposta": {...}} -> 200 | 404 | 409
GET  /pedidos/{id}                                                           -> 200 | 404
GET  /pedidos/{id}/trilha                                                    -> 200 | 404
```

`situacao` ∈ `aguardando_resposta | concluido | falhou`. `pendencia` é `null`
quando nada espera; `tipo` ∈ `dado_faltante | aprovacao` (a de aprovação traz
`gestor` e `sensiveis`). Numa pendência de aprovação, `resposta` é
`{"aprovado": true}` ou `{"aprovado": false}`; numa de dado faltante,
`{"texto": "..."}`.

### Observações

- A versão exata do ADK está fixada em [`pyproject.toml`](pyproject.toml)
  (`google-adk[db]==2.9.2`, série 2 ≥ 2.2.0).
- O diretório é sempre consultado pelo MCP; as consultas ficam em
  `var/diretorio-consultas.log`.
- O estado persistente da esteira fica em `var/` (fora do Git).
