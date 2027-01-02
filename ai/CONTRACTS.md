# Contratos de dados do módulo de IA — versão inicial

Os contratos abaixo definem o vocabulário de integração. `DailySale`, previsões
locais e decisões calculadas a partir de um instantâneo já são produzidos em
`ai/`. O backend da branch `api` publica o contrato HTTP real descrito no seu
`api/CONTRACT.md`.

## Identidade e proveniência

Uma fonte deve conservar `dataset_id`, `source_file`, `data_origin` e versão/hash.
Os identificadores do café e do SmartRest ocupam espaços diferentes. Não há
equivalência automática entre `Coffee` e `DISH070`, por exemplo.

## DailySale — `sales_daily_combined.csv`

| Campo | Tipo | Significado |
| --- | --- | --- |
| `dataset_id` | texto | `cafe_dirty_synthetic` ou `smartrest_synthetic_demo` |
| `source_file` | texto | CSV de origem da série |
| `source_entity_id` | texto | Nome original do produto ou `dish_id` |
| `series_id` | texto | Chave global, prefixada com `CAFE:` ou `SMARTREST:` |
| `entity_name` | texto | Nome visível do produto/prato |
| `entity_type` | texto | `cafe_item` ou `smartrest_dish` |
| `sales_date` | ISO 8601 | Dia civil da venda; fuso do negócio ainda por definir |
| `quantity_sold` | inteiro >= 0 | Soma das unidades observadas e válidas |
| `transaction_count` | inteiro >= 0 | Linhas válidas usadas nessa soma |
| `quality_flag` | enum | `complete`, `partial` ou `zero_assumed` |
| `data_origin` | texto | `synthetic_kaggle_cleaning` ou `synthetic_demo` |

`partial` significa que existiram registos do dia cuja quantidade ou produto não
permite contabilizar todas as unidades. Registos sem data válida não podem ser
atribuídos a nenhum dia e são contabilizados no relatório de auditoria. Para treino
futuro, estes sinais devem ser filtrados ou analisados por sensibilidade.

O cenário local em `data/synthetic/pena_areia/daily_sales.csv` usa as mesmas
colunas, com `dataset_id=pena_areia_synthetic_v1`, prefixo `PENA_AREIA:`, tipos
`simulated_dish` e `simulated_drink` e origem `synthetic_restaurant_simulation`.
Aqui, `transaction_count` conta as linhas com vendas em `sales_by_service.csv`
usadas no agregado diário. `complete` indica cobertura gerada para todos os
produtos e datas, com zeros explícitos. Estes IDs pertencem ao catálogo da
simulação e não são IDs de pratos da API.

## Contratos operacionais propostos

- `SaleEvent`: `order_id`, `restaurant_id`, `dish_id`, `confirmed_at`,
  `quantity`, `status`. Só pedidos confirmados entram na procura.
- `RecipeLine`: `dish_id`, `ingredient_id`, `quantity_per_serving`, `unit`,
  `recipe_version`.
- `IngredientBatch`: `batch_id`, `ingredient_id`, `quantity_remaining`, `unit`,
  `expiry_date`, `storage_id`, `thermal_status`, `updated_at`.
- `Forecast`: `restaurant_id`, `dish_id`, `forecast_for`, `horizon_days`,
  `predicted_servings`, `model_version`, `generated_at`, `data_cutoff`.
- `Recommendation`: `dish_id`, `eligible`, `score`, `reasons`,
  `inventory_version`, `forecast_version`, `generated_at`.
- `Alert`: `alert_id`, `type`, `ingredient_id`, `batch_id` opcional,
  `severity`, `observed_at`, `reason`.

O backend será a fonte oficial dos pedidos, receitas, lotes e stock. O módulo de IA
consumirá um instantâneo datado e devolverá previsões e recomendações. O abate
FEFO após um pedido é uma transação do backend, não uma previsão.

## Integração HTTP implementada nesta etapa

O worker de `ai/` lê `GET /events`, `/dishes`, `/recipes`, `/ingredients`,
`/inventory/batches`, `/storage/state`, `/ai/config` e `/ai/model-versions`.
Regista e ativa a versão selecionada, publica `PUT /ai/forecast-runs/{runId}` e
`PUT /ai/decision-runs/{runId}`. A decisão inclui sempre `forecast_run_id` e só
referencia `ingredient_id` válido nos alertas que gera. Valida localmente que
`forecast_for = data_cutoff + horizon_days` e repete a leitura do stock após
`409 stale_inventory`.

Por agora o worker usa a série SmartRest sintética até à data da fotografia da
API. Recusa publicar quando a data de negócio já avançou além do último dia
preparado. Pedidos de treino e simulação ainda não são executados pelo worker.

## Regras de integridade antes do treino e da integração

1. Identificadores de pratos e ingredientes devem existir nos respetivos catálogos.
2. Unidades de receitas, ingredientes e lotes devem ser compatíveis.
3. Datas e versões de inventário devem acompanhar cada decisão; não usar uma
   fotografia antiga como disponibilidade presente.
4. Nunca juntar linhas de café e SmartRest como uma única série temporal.
5. Não usar os dados sintéticos do café como prova de precisão em vendas reais.
