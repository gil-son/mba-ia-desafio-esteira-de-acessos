# STEP-BY-STEP — Esteira de acessos da Nimbus

Plano de implementação da solução (fork do repositório base). Este arquivo é o
roteiro de trabalho; o entregável final é o `README.md` com Arquitetura,
Garantias e Como rodar, substituindo o enunciado.

> **Filosofia que guia tudo:** o **modelo lê** o pedido, a **política decide** o
> acesso e o **código garante** que ele aconteça uma vez só.

---

## 0. Contexto já levantado (o "mundo externo", não mexer)

- `dados/politica.json` — acessos por `todos` + `por_time` + `por_nivel`; bloco
  `sensiveis` (`times_github: ["infraestrutura"]`, `papeis_nuvem: ["deploy-producao"]`).
- `dados/diretorio.json` — 4 times com gestor, 3 cargos, níveis `junior/pleno/senior`,
  colaboradores ativos (Marcos Vieira, Priscila Alencar).
- `nimbus/` — sistemas simulados (`:8100`), diretório MCP (`:8765/mcp`), verificador.
  **Proibido importar de `nimbus/` e alterar `dados/`, `nimbus/`, `testes/`.**
- Lógica de política (`calcular_acessos`) vive em `nimbus/estado.py` — **não posso
  importar**, então vou **reimplementar** a mesma regra no meu código, lendo
  `dados/politica.json` como dado.

### Comportamento de idempotência de cada sistema (o coração da Garantia 3)

| Sistema | Rota de escrita | Repetição | Estratégia para nunca gerar `duplicado` |
|---|---|---|---|
| E-mail | `POST /email/contas` | `201` na 1ª, `409` se já existe | Tratar `409` como sucesso ("já existe"). Nunca gera `duplicado`. |
| GitHub | `PUT /github/times/{t}/membros/{e}` | sempre `200`, idempotente | Chamar à vontade; `ja_era_membro` indica estado. |
| Chat | `POST /chat/canais/{c}/membros` | **duplica** a cada chamada | Enviar **`Idempotency-Key` estável** por (pedido, canal, email) → repetição vira `ja_existia`. |
| Nuvem | `POST /nuvem/papeis` | **duplica**, sem chave | **GET antes** de criar; só cria o que falta. Em erro, **GET de novo** para ver se gravou (modo `grava_e_falha` grava e responde 504) antes de retentar. |

- `POST /admin/falhas` liga falhas por sistema/nº de chamadas; modos
  `indisponivel` (503, sem efeito), `grava_e_falha` (aplica efeito + 504), `lento`, `nenhum`.
- Cada escrita demora ~800 ms → sobreposição no `GET /admin/registro` prova paralelismo.

---

## 1. Tecnologias e setup (Critérios: execução e entrega)

- [ ] Python ≥ 3.12 + uv (já ok: 3.12.3, uv 0.12.17).
- [ ] **Google ADK série 2, versão exata fixada** — plano: `google-adk==2.9.2`
      (disponível, ≥ 2.2.0). Fixar com `==` no `pyproject.toml`.
- [ ] Adicionar deps à seção `[project.dependencies]` **sem tocar** no restante do
      `pyproject.toml`: `google-adk==2.9.2`, e o que o ADK não trouxer
      (FastAPI/uvicorn já vêm do nimbus, mas declarar explicitamente o que eu uso).
- [ ] `.env.example` versionado com nomes de variáveis (ex.: `GOOGLE_API_KEY`,
      `GOOGLE_GENAI_USE_VERTEXAI=FALSE`, `NIMBUS_SISTEMAS_URL`, `NIMBUS_MCP_URL`,
      modelos por agente). `.env` já no `.gitignore` — **nenhuma chave versionada**.
- [ ] Escolher modelos Gemini com cuidado (dica do enunciado: um modelo p/
      desenvolver, outro p/ validar, por causa do limite diário). Medir latência.

**Estrutura de código nova** (fora de `nimbus/`), ex.: pacote `esteira/`:

```
esteira/
  api.py            # FastAPI :8000 + rotas do contrato (Runner/App ADK)
  agente.py         # LlmAgent extrator (output_schema), sem tools
  diretorio.py      # cliente MCP (consultar_time/listar_cargos/consultar_colaborador)
  politica.py       # reimplementação de calcular_acessos lendo dados/politica.json
  workflow.py       # grafo ADK: validação, roteamento, paralelo, aprovação, junção
  sistemas.py       # cliente HTTP dos 4 sistemas, idempotente + retry
  trilha.py         # auditoria por pedido (plugin/hooks + persistência)
  estado_pedidos.py # store de pedidos/pendências persistido em disco (sobrevive a restart)
  main.py           # entrypoint: `uv run esteira` sobe a API em :8000
```

---

## 2. Agente que lê o pedido (Requisito 1)

Conceitos: agentes, output schema, MCP.

- [ ] `LlmAgent` **extrator** com `output_schema` (Pydantic) →
      `{tipo: admissao|desligamento, pessoa, time?, cargo?, nivel?}`.
- [ ] **Decisão de projeto:** o extrator **não** chama tools (em ADK, `output_schema`
      costuma desabilitar tool-calling). A **validação no diretório é feita por código**
      via cliente MCP (`esteira/diretorio.py`) — atende "pode ser por código, desde que
      passe pelo MCP" e evita o bug dos modelos menores que esvaziam a resposta após tool.
- [ ] Validar via **MCP** (`http://localhost:8765/mcp`), nunca lendo `diretorio.json`:
  - admissão: `consultar_time`, `listar_cargos` (cargo + nível), e o gestor do time.
  - desligamento: `consultar_colaborador`.
- [ ] Dado **faltante ou inexistente** → **pausa** e abre pendência `dado_faltante`
      ao RH; **nada é criado antes da resposta**. Sem inventar valor.
- [ ] Mapear texto livre → ids (ex.: "time de Dados" → `dados`, "engenheira de
      software" → `engenheiro-de-software`, "plena" → `pleno`). O MCP normaliza
      maiúsc./acentos em `consultar_time`; para cargo/nível normalizo no meu código.
- [ ] E-mail = primeiro nome + último sobrenome, minúsculas, sem acento, ponto,
      `@nimbus.dev` (ex.: "Carla Mendes" → `carla.mendes@nimbus.dev`).

**Checkpoints:** passos 2, 3, 4 do avaliador.

---

## 3. Garantia 1 — quem decide acesso é a política (Requisito 2)

Conceitos: nós de código, determinístico vs. não.

- [ ] `esteira/politica.py`: reimplementar `calcular_acessos(time, nivel)` somando
      `todos` + `por_time[time]` + `por_nivel[nivel]` a partir de `dados/politica.json`.
- [ ] O modelo **não escolhe** acesso: o nó de cálculo é 100% código determinístico.
- [ ] Separar o conjunto **sensível** (cruzando com bloco `sensiveis`) do restante.

**Checkpoint:** verificador sai com código 0 (passos 2, 4, 7, 8); passo 12 (cálculo em código).

---

## 4. Garantia 2 — nada sensível sem o gestor (Requisito 3)

Conceitos: RequestInput no workflow, retomada pela API.

- [ ] Nó de **aprovação** (`RequestInput`/long-running tool) que **pausa só seu ramo**;
      os acessos **não sensíveis seguem sendo criados** em paralelo.
- [ ] A pendência `aprovacao` traz o **gestor do time** (via MCP, ex.: Plataforma →
      Sofia Arantes) e os **acessos sensíveis** em questão.
- [ ] `{"aprovado": true}` → cria os sensíveis; `{"aprovado": false}` → conclui
      **sem** eles e **sem erro**.
- [ ] **Sobreviver a restart da API enquanto espera:** persistir estado do pedido +
      pendência em disco (`esteira/estado_pedidos.py`, ex. JSON/sqlite em `var/`).
      Usar session service persistente do ADK + meu store. Retomar de onde parou.
- [ ] Responder a **mesma pendência duas vezes** → `409`, sem mudar nada.

**Checkpoints:** passos 5, 6, 7.

---

## 5. Garantia 3 — cada acesso uma vez só (Requisito 4)

Conceitos: idempotência, tratamento de erros, logging.

- [ ] `esteira/sistemas.py`: cliente por sistema com a estratégia da tabela da seção 0.
- [ ] **Retry com backoff** em 503/504/timeout/`lento`, até concluir.
- [ ] **E-mail:** `409` = já existe (sucesso). **GitHub:** idempotente nativo.
- [ ] **Chat:** `Idempotency-Key` estável por (pedido, canal, email).
- [ ] **Nuvem:** GET-antes-de-criar; em falha, GET-de-novo p/ detectar gravação
      (modo `grava_e_falha`) antes de retentar. **Nunca** criar duplicado p/ limpar depois.
- [ ] Garantir que **nenhuma** chamada do `GET /admin/registro` tenha efeito `duplicado`.

**Checkpoint:** passo 8 (chat indisponível 3x + nuvem grava_e_falha 1x).

---

## 6. Garantia 4 — quatro sistemas em paralelo (Requisito 5)

Conceitos: grafo do workflow, ramos paralelos e junção.

- [ ] `ParallelAgent` (ou `asyncio.gather`) com os 4 sistemas; junção espera todos.
- [ ] Pesquisar/montar ramo paralelo + junção + retry (o curso não traz os dois juntos).
- [ ] Como cada escrita leva ~800 ms, os intervalos no registro devem **se sobrepor**.

**Checkpoint:** passo 2 (intervalos sobrepostos no registro).

---

## 7. Garantia 5 — desligamento sem sobra (Requisito 6)

Conceitos: roteamento no grafo, idempotência.

- [ ] Roteamento por `tipo`: admissão vs. desligamento.
- [ ] Revogar **todos** os acessos da pessoa nos 4 sistemas (inclui sensíveis),
      considerando times e canais da política; em paralelo, com retry até concluir.
  - E-mail: `DELETE /email/contas/{email}` (`404` = já sem conta, ok).
  - GitHub: `DELETE .../membros/{email}` (sempre `204`).
  - Chat: `DELETE /chat/canais/{canal}/membros/{email}` (remove todos do e-mail no canal).
  - Nuvem: `GET ?email=` → `DELETE /nuvem/papeis/{id}` de cada atribuição da pessoa.
- [ ] **Não tocar** acesso de outra pessoa.
- [ ] Sistema fora do ar → insistir até concluir.

**Checkpoints:** passos 9, 10.

---

## 8. Trilha de auditoria (Requisito 7)

Conceitos: hooks e plugins.

- [ ] `esteira/trilha.py`: registro por pedido, consultável e **persistido** (sobrevive
      a restart).
- [ ] Capturar: pedido estruturado extraído, perguntas ao RH + respostas, decisão do
      gestor, cada chamada aos sistemas com resultado.
- [ ] **Atenção (dica do enunciado):** a saída de um agente **não** chega ao plugin como
      saída de nó → não confiar só no plugin para o pedido extraído; combinar
      plugin/callbacks do ADK **+** registro explícito no código.

**Checkpoint:** passo 11 (+ conferir `var/diretorio-consultas.log`).

---

## 9. A API + contrato (Requisito 8)

Conceitos: Runner, App, execução personalizada, app web com sessões.

- [ ] FastAPI em `http://localhost:8000`, comando documentado (ex.: `uv run esteira`).
- [ ] Integrar `Runner`/`App` do ADK com session service persistente.
- [ ] Rotas (todas JSON; `{pedido_id}` inexistente → `404`):
  - `POST /pedidos` `{texto}` → `201` + objeto (5 campos).
  - `POST /pedidos/{id}/respostas` `{pendencia_id, resposta}` → `200` mesmo objeto;
    `409` se pendência não existe nesse pedido (inclui re-resposta da mesma pendência).
  - `GET /pedidos/{id}` → `200` objeto completo (`pedido_id`, `situacao`, `pendencia`,
    `pedido`, `acessos:{criados,revogados}`).
  - `GET /pedidos/{id}/trilha` → `200` lista em ordem (horário, etapa, detalhe).
- [ ] `situacao` ∈ `aguardando_resposta|concluido|falhou`; `pendencia` null quando nada
      espera; `tipo` ∈ `dado_faltante|aprovacao`. Aprovação traz gestor + sensíveis.
- [ ] A chamada **retorna** quando o pedido conclui **ou** para esperando humano.
- [ ] Pesquisar no código/doc oficial do ADK como um cliente responde a uma pausa
      pendente fora do `adk web` (dica do enunciado).

---

## 10. README final (entregável)

- [ ] **Arquitetura:** grafo do workflow, cada nó e agente, motivo de cada escolha.
- [ ] **Garantias:** p/ cada uma das 5, arquivo + trecho que a implementa e por que não
      depende do modelo.
- [ ] **Como rodar:** pré-requisitos, variáveis do `.env`, comandos p/ subir os 2
      serviços da Nimbus e a API.
- [ ] Documentar limitações do ADK encontradas e contornos (sem abandonar garantia).

---

## 11. Validação ponta a ponta (ensaiar o fluxo do avaliador, passos 1–12)

Roteiro local antes de considerar pronto:

1. [ ] Clone limpo: `.env.example`→`.env`, preencher chave, `uv sync`, subir
       `nimbus-sistemas`, `nimbus-diretorio` e a API. `POST /admin/reset`; conferir estado inicial do Marcos.
2. [ ] Carla Mendes (admissão completa) → conclui sem pendência; verificador 0; intervalos sobrepostos.
3. [ ] Rodrigo Salles (sem time) → `aguardando_resposta`/`dado_faltante`; nada criado.
4. [ ] Responder "Jurídico" (não existe) → continua esperando; "Dados" → conclui; verificador 0.
5. [ ] Beatriz Nunes (sênior/Plataforma) → `aprovacao` com Sofia Arantes; não sensíveis já criados; `infraestrutura`/`deploy-producao` ausentes.
6. [ ] Recusar → conclui; verificador `--sem-sensiveis` 0.
7. [ ] Tiago Prado → espera aprovação; **Ctrl+C + subir de novo** → pendência persiste;
       aprovar → verificador 0; re-responder → `409` e nada muda.
8. [ ] Falhas chat `indisponivel`x3 + nuvem `grava_e_falha`x1; Renata Duarte → conclui;
       verificador 0; 1 registro/canal e 1 atribuição/papel; **zero `duplicado`** no registro.
9. [ ] Desligar falhas; Desligamento Marcos Vieira → conclui; verificador `--desligado` 0; Priscila intacta.
10. [ ] Falha `email indisponivel`x2; Desligamento Priscila → conclui; verificador `--desligado` 0.
11. [ ] Trilha do Tiago traz pedido estruturado + decisão + chamadas; `var/diretorio-consultas.log` tem consultas.
12. [ ] Repositório: ADK fixado; `dados/`,`nimbus/`,`testes/` idênticos à base; sem chave
        versionada; acessos calculados em código; diretório via MCP; README com as seções.

---

## Ordem de execução sugerida

1. Setup/deps + `.env.example` (seção 1).
2. `politica.py` + `diretorio.py` (MCP) + `sistemas.py` (idempotência/retry) — a base determinística.
3. `estado_pedidos.py` + `trilha.py` (persistência/auditoria).
4. `agente.py` (extrator) + `workflow.py` (grafo: validação→roteamento→paralelo→aprovação→junção).
5. `api.py`/`main.py` (contrato + Runner/App).
6. Validação ponta a ponta (seção 11) e ajustes.
7. README final (seção 10).

## Riscos / pontos de atenção

- **Cota do Gemini** (limite diário por modelo): usar modelos distintos p/ dev e validação.
- **`output_schema` × tools no ADK** → validação por código via MCP (não pelo agente).
- **RequestInput em ramo paralelo** → pausa só o próprio ramo; irmãos concluem.
- **Plugin não vê saída de agente** → trilha combina plugin + registro explícito.
- **Nuvem sem idempotência** → GET-antes/GET-depois é o que impede o efeito `duplicado`.
- **Persistência do pedido** é o que faz a pendência sobreviver ao restart.
