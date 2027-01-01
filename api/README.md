# API do SmartRest-AR

Liga o menu, a app dos funcionários, a dashboard e o gémeo digital dos frigoríficos. É feita em Python com FastAPI e corre nos Cloudflare Workers.

```
menu / app / dashboard / digital twin
        │ HTTP e WebSocket
        ▼
Worker (src/entry.py) ──► Durable Object "Restaurant"
                            ├─ FastAPI (rotas)
                            ├─ SQLite (stock, pedidos, mesas, alertas, telemetria)
                            ├─ WebSockets (/ws)
                            └─ simulador dos frigoríficos
                                   │ traces (opcional)
                                   ▼
                                Jaeger
```

Um **Worker** é código que a Cloudflare corre nos servidores dela quando chega um pedido. Não tem disco nem memória garantida entre pedidos, por isso os dados vivem num **Durable Object**: um objeto único, com a sua própria base de dados SQLite, que trata um pedido de cada vez. É isso que impede dois pedidos simultâneos de abaterem o mesmo stock.

## Correr no computador

Precisas de [uv](https://docs.astral.sh/uv/getting-started/installation/) e [Node.js](https://nodejs.org) 22 ou mais recente.

```bash
cd api
cp .dev.vars.example .dev.vars      # chave local: dev-key
docker compose up -d                # opcional: Jaeger
uv run pywrangler dev
```

- API: http://localhost:8787
- Documentação interativa: http://localhost:8787/docs (botão *Authorize*, chave `dev-key`)
- Jaeger: http://localhost:16686, serviço `smartrest-api`

Na primeira execução a base de dados é criada com os dados de `SmartRestAR-Menu/public/data`. Para voltar ao início, para a API e apaga `.wrangler/state`.

Testes: `uv run pytest`

## Publicar na Cloudflare

```bash
uv run pywrangler login                     # abre o browser
uv run pywrangler deploy
uv run pywrangler secret put API_KEY        # cola uma chave longa e aleatória
```

Para gerar uma chave: `openssl rand -hex 32`. O deploy mostra o endereço, do género `https://smartrest-api.<conta>.workers.dev`.

Enquanto `API_KEY` não existir, a API só responde às rotas públicas. Para o menu ou a dashboard publicados poderem chamar a API a partir do browser, põe os endereços deles em `ALLOWED_ORIGINS` no `wrangler.jsonc` e volta a fazer deploy.

### Criar a primeira conta

```bash
curl -X POST https://<endereço>/api/v1/restaurants/smartrest/employees \
  -H "Authorization: Bearer <chave>" -H "Content-Type: application/json" \
  -d '{"name": "Ana", "email": "ana@exemplo.pt", "password": "<pelo menos 8 caracteres>", "role": "manager"}'
```

### Fotografias

Estão em `public/images/dishes`, com os nomes `dish001.jpg` a `dish080.jpg`, e vão com o deploy. As atuais são **provisórias**: 56 são imagens dos modelos 3D e 24 só têm o nome do prato. Para pôr uma fotografia, substitui o ficheiro pelo mesmo nome e volta a fazer deploy.

### QR Codes

`GET /tables/{id}/qr.svg` dá a imagem para imprimir. Os códigos são criados com a base de dados: se ela for apagada, é preciso voltar a imprimir.

### Atualizar uma versão já publicada

Basta voltar a fazer `uv run pywrangler deploy`. A base de dados é atualizada ao arrancar, sem perder pedidos.

## Rotas

O contrato com as equipas do Menu, da IA e da app Android está em [CONTRACT.md](CONTRACT.md), e todos os campos em `/docs`.

- **Menu**, em `/api`, sem chave: `menu`, `dishes/{id}`, `dishes/{id}/alternatives`, `ingredients` e `inventory`. Nunca devolvem custos nem lotes, porque são lidas no browser dos clientes.
- **Todo o resto**, em `/api/v1/restaurants/smartrest`, com o cabeçalho `Authorization: Bearer <chave ou token>`.
- **`/ws`**, com `?key=<chave ou token>`, porque o browser não deixa pôr cabeçalhos num WebSocket.

A **chave** (`API_KEY`) dá acesso a tudo: é para a IA e para criar a primeira conta. A app usa o **token** que recebe no login do funcionário. Nenhum dos dois pode ir no código do menu nem dentro da app.

Rotas usadas pela dashboard, pelo gémeo digital e pela app, em `/api/v1/restaurants/smartrest`:

| Rota | Para quê |
|---|---|
| `GET /dashboard/summary`, `/sales`, `/top-dishes`, `/stock-moves` | Dashboard |
| `GET /twin/fridges`, `/{id}`, `/{id}/telemetry` | Estado, conteúdo e histórico dos frigoríficos |
| `POST` `DELETE /twin/fridges/{id}/anomaly` | Simular porta aberta ou avaria |
| `POST /twin/fridges/{id}/release` | Libertar lotes em quarentena |
| `GET /alerts`, `POST /alerts/{id}/ack` | Alertas |
| `POST /inventory/batches/{id}/discard` | Registar desperdício |
| `GET /dashboard/employees` | Pedidos, vendas e pagamentos por funcionário |
| `/auth`, `/employees`, `/tables`, `/sessions`, `/orders` | App dos funcionários, ver o contrato |

Estados de um pedido: `pending`, `confirmed`, `preparing`, `ready`, `delivered`, `paid`. Só se cancela em `pending` ou `confirmed`. Confirmar abate o stock dos lotes que expiram primeiro (FEFO); se faltar algum ingrediente responde 409 e não muda nada.

### Tempo real

```js
const ws = new WebSocket("wss://<endereço>/ws?key=<chave>&topics=fridge,alert");
ws.onmessage = (m) => { const { type, data } = JSON.parse(m.data); };
```

Tópicos: `fridge`, `alert`, `order`, `table`, `inventory`, `menu`. Sem `topics` recebes todos. Se a ligação cair, volta a ligar e lê o estado atual por HTTP, porque os eventos perdidos não são repetidos.

## Configuração

Em `wrangler.jsonc` (variáveis) ou com `pywrangler secret put` (segredos):

| Nome | Omissão | |
|---|---|---|
| `RESTAURANT_ID` | `smartrest` | Identificador nos endereços `/api/v1/restaurants/{r}` |
| `API_KEY` | | **Segredo.** Chave de acesso |
| `ALLOWED_ORIGINS` | vazio | Endereços que podem chamar a API pelo browser. `localhost` e a rede local são sempre aceites |
| `IMAGE_BASE_URL` | vazio | Onde estão as fotografias, se não forem as da pasta `public` |
| `TODAY` | vazio | Data de negócio. Vazio usa a data do inventário (2026-12-02), `real` usa hoje |
| `SIMULATOR` | `true` | Simulador dos frigoríficos |
| `TICK_SECONDS`, `MINUTES_PER_TICK` | `3`, `1` | Intervalo entre leituras e minutos simulados em cada uma |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | vazio | Endereço do Jaeger, sem `/v1/traces`. Vazio desliga o tracing |
| `OTEL_EXPORTER_OTLP_HEADERS` | vazio | **Segredo.** Cabeçalhos para o Jaeger, `Nome=valor` |

Se `TODAY` for `real`, os lotes do dataset que já expiraram deixam de contar e muitos pratos ficam indisponíveis.

## Jaeger

O Jaeger não corre nos Workers. Em desenvolvimento usa-se o do `compose.yaml`. Para receber os traces da API publicada, o Jaeger tem de estar num servidor com HTTPS acessível pela Internet e protegido, por exemplo com um Cloudflare Tunnel e o Access; os cabeçalhos do Access vão em `OTEL_EXPORTER_OTLP_HEADERS`.

Cada pedido HTTP gera um trace com as consultas SQL e os passos `stock.abate_fefo`, `previsao.ingredientes`, `menu.ordenar`, `alertas.avaliar` e `eventos.publicar`. As leituras do simulador não geram traces. O relógio dos Workers só dá milissegundos e, na Cloudflare, fica parado enquanto o código corre, por isso lá as durações dos passos internos podem aparecer a zero.

## Limites

- No plano grátis há limites diários de pedidos e de linhas lidas e escritas na base de dados. Ver os [limites](https://developers.cloudflare.com/durable-objects/platform/pricing/). Se forem ultrapassados, a API falha até à meia-noite UTC.
- Para poupar esses limites, o simulador só corre enquanto houver alguém ligado a `/ws` ou uma anomalia ativa. Fecha a dashboard quando não a estiveres a usar.
- Depois de alterar os CSV do menu corre `uv run python tools/build_seed.py`. Só tem efeito numa base de dados nova.
- Previsão: enquanto o módulo de IA não publicar previsões, usa-se a média dos últimos 7 dias; enquanto não publicar decisões, a ordem do menu vem do índice Si calculado na API.
- Os pratos `DISH065` a `DISH072` vêm com `model3D: null`, porque os ficheiros `.glb` não estão no repositório.
