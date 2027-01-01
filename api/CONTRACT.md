# Contrato da API com o Menu e a IA

A API é a fonte oficial de pratos, receitas, stock, lotes e pedidos. A IA calcula previsões e decisões e publica-as aqui. O Menu só mostra o que recebe.

Os campos completos e um cliente para experimentar estão em `/docs`. Datas são `AAAA-MM-DD` e instantes ISO 8601 com fuso. Os nomes seguem o `ai/CONTRACTS.md` da branch `ia`.

## Regras comuns

As listas vêm todas no mesmo formato:

```json
{"restaurant_id": "smartrest", "business_date": "2026-12-02", "version": 7, "updated_at": "…", "items": []}
```

`version` sobe quando esses dados mudam. `business_date` é o dia do restaurante; por omissão é a data do inventário de demonstração.

Os erros têm `error`, `message` e detalhes: 401 sem chave, 404 não existe, 409 conflito com o estado atual, 422 pedido inválido.

## Menu e realidade aumentada

Em `/api`, sem chave. Nunca devolvem custos, lotes nem pontuações.

| Endpoint | Devolve |
|---|---|
| `GET /api/menu` | Todos os pratos, já ordenados |
| `GET /api/dishes/{id}` | Um prato, com alergénios e nutrição de cada ingrediente |
| `GET /api/ingredients` | Ingredientes e nutrição por 100 g |
| `GET /api/inventory` | Stock atual, utilizável, mínimo e objetivo |
| `GET /api/dishes/{id}/alternatives` | Trocas permitidas para cada ingrediente |

Um prato mantém os nomes que o `datasetService.js` já usa (`id`, `name`, `price`, `calories`, `ingredients`, `image`, `model3D`…), sem `estimatedCost`, e acrescenta:

| Campo | Significado |
|---|---|
| `available` | Pode ser pedido agora |
| `available_servings` | Doses que o stock permite |
| `priority` | Posição no menu, a começar em 1 |
| `is_featured` | Aparece nos especiais |
| `recommendation_type` | `special`, `popular`, `normal` ou outro que a IA defina. Tratar um valor desconhecido como `normal` |

A ter em conta:

- Os números vêm como números. O `IngredientBubble.js` faz `.trim()` ao stock, que nos CSV era texto, e isso tem de mudar.
- `model3D` é nulo em `DISH065` a `DISH072`, porque os ficheiros não estão no repositório. `nutrition` é nulo em 6 ingredientes sem referência USDA.
- As trocas começam vazias, porque o dataset não as tem. Preenchem-se com `PUT /api/dishes/{id}/alternatives` (com chave):
  `[{"ingredient_id": "ING092", "alternative_id": "ING001", "quantity": 50}]`

## IA

Em `/api/v1/restaurants/smartrest`, com `Authorization: Bearer <chave>`.

### Ler

| Endpoint | Notas |
|---|---|
| `GET /sales/daily?from=&to=&cursor=` | Repetir com `cursor=next_cursor` até vir nulo. Só pedidos confirmados |
| `GET /dishes` | |
| `GET /recipes` | Todas, ou `?dish_id=DISH001&dish_id=DISH002` |
| `GET /ingredients` | Com custos e limites de stock |
| `GET /inventory/batches` | `version` é a `inventory_version` a indicar na decisão |
| `GET /storage/state` | Inclui `affected_batches` |
| `GET /ai/config` | |
| `GET /events?after=` | O que mudou desde a última leitura |

Nas vendas, o histórico do dataset (`data_origin: synthetic_demo`) e os pedidos feitos na API (`api_orders`) vêm em linhas separadas. O dia corrente da API vem com `quality_flag: partial`. Dias sem vendas não têm linha.

### Publicar

`PUT /ai/forecast-runs/{runId}`

```json
{"model_version": "sma-1", "generated_at": "2026-12-02T20:00:00Z", "data_cutoff": "2026-12-02",
 "forecasts": [{"dish_id": "DISH001", "forecast_for": "2026-12-03", "horizon_days": 1, "predicted_servings": 4.2}]}
```

`PUT /ai/decision-runs/{runId}`

```json
{"inventory_version": 7, "forecast_run_id": "f-2026-12-02", "generated_at": "2026-12-02T20:01:00Z",
 "recommendations": [{"dish_id": "DISH001", "eligible": true, "score": 0.82, "reasons": ["expiring:ING092"],
                      "is_featured": true, "recommendation_type": "special"}],
 "alerts": [{"type": "purchase_needed", "severity": "warning", "ingredient_id": "ING092", "reason": "…"}]}
```

- Responde 201 da primeira vez e 200 se a mesma publicação for repetida. O mesmo `runId` com outro conteúdo dá 409 `run_conflict`.
- Uma decisão sobre stock antigo dá 409 `stale_inventory` com `current_version`: reler os lotes, recalcular e publicar com outro `runId`.
- `is_featured` e `recommendation_type` são opcionais. Se nenhum prato os trouxer, os especiais são os primeiros 6 e os populares os 10 mais vendidos na última semana.
- Os alertas de uma decisão substituem os da anterior. Não é preciso enviar os que o backend já abre: `expired`, `expiring`, `stockout`, `low_stock`, `forecast_shortage`, `excess_stock`, `temperature_*`, `door_open` e `thermal_quarantine`.
- As recomendações ficam na tabela `menu_recommendations`.

`POST /ai/model-versions` regista uma versão com `model_version`, `artifact_uri`, `trained_at`, `data_cutoff` e `metrics` (`mae`, `rmse`, `wape`, obrigatórias). `PUT /ai/model-versions/active` escolhe a que está em uso, com `model_version` e `changed_by`. Enquanto nenhuma estiver ativa, conta a última publicação; depois, só contam as do modelo ativo, por isso voltar atrás repõe as previsões dele.

### Como a ordem do menu é decidida

1. A disponibilidade vem sempre do stock do momento. A IA pode retirar um prato (`eligible: false`), mas não pode pôr disponível um que não tenha stock.
2. A ordem é a da última decisão da IA para o dia corrente. Depois de cada pedido essa decisão continua a valer, marcada com `is_stale` em `/ai/recommendations`, até chegar outra.
3. Sem decisão da IA para o dia, a API ordena pelo índice Si do artigo, com os pesos de `/ai/config`.

### Reagir a mudanças

A API não chama a IA: esta lê `GET /events?after={next_cursor}` de tempos a tempos. Tipos: `order.confirmed`, `order.cancelled`, `batch.received`, `batch.discarded`, `batch.expired`, `storage.alert`, `config.changed`, `model.activated`, `training.requested`, `simulation.requested`. Se vier `truncated: true`, reler o estado todo. Não há `recipe.changed`, porque ainda não existe forma de alterar receitas pela API.

### Consultar e gerir

| Endpoint | Notas |
|---|---|
| `GET /menu` | Igual a `/api/menu`, sem chave |
| `GET /ai/forecasts?date=&horizon=` | Previsões dos próximos dias e `ingredient_needs` |
| `GET /ai/recommendations` | Pontuação e motivos |
| `GET /alerts` | |
| `GET /ai/model-versions` | |
| `PATCH /ai/config` | Só os campos enviados, mais `changed_by`. O histórico está em `GET /ai/audit` |
| `POST` `GET /ai/training-runs`, `GET /ai/training-runs/{runId}` | |
| `POST` `GET /ai/simulations`, `GET /ai/simulations/{runId}` | |

A API não treina nem simula: guarda o pedido em `queued`. O módulo de IA procura-os com `?status=queued` e atualiza-os com `PATCH`, primeiro `{"status": "running"}` e no fim `succeeded` com `result`, ou `failed` com `error`:

```json
{"status": "succeeded", "result": {"mae": 1.2, "rmse": 1.9, "wape": 0.31, "model_version": "lstm-2"}}
{"status": "succeeded", "result": {"fixed_restock": {"stockouts": 9, "expired_mass_g": 5200, "expired_cost_eur": 41},
                                   "assisted": {"stockouts": 4, "expired_mass_g": 1800, "expired_cost_eur": 15}}}
```

### Operações do backend

| Endpoint | Efeito |
|---|---|
| `POST /orders/{orderId}/confirm` | Abate stock por FEFO, sobe a versão do inventário e recalcula alertas. Repetir não volta a abater |
| `POST /inventory/batches` | Regista uma entrega. Com `batch_id`, repetir não duplica |
| `POST /storage/readings` | Três leituras críticas seguidas põem os lotes desse frigorífico em quarentena |

## O que foi acrescentado ao pedido das equipas

`GET /events`, `GET /ai/audit`, `PUT /api/dishes/{id}/alternatives`, e listar e atualizar execuções de treino e simulação. Sem estes, a IA não teria como receber mudanças nem devolver resultados.
