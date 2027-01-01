# Verificação da API para a branch `ia`

Verificado em 2026-12-31 com `ia` em `fec77ea` e `api` em `0435062`.
Os testes usaram uma cópia local da branch `api`, sem publicar alterações no GitHub.

## Resultado

- Suite da API com Python 3.12 e dependências do `uv.lock`: **32 passaram**.
- Suite autónoma da branch `ia`: **2 passaram**.
- Testes novos de integração: **3 passaram e 3 falharam**. Os três que falham
  são regressões concretas para os problemas abaixo.
- Worker local (`pywrangler dev`): `GET /api/health`, `/api/menu`,
  `/sales/daily`, `/inventory/batches`, publicação de previsão e decisão e
  consulta de recomendações responderam corretamente por HTTP. O menu devolveu
  80 pratos e os lotes, 226 linhas. A previsão de 4,2 doses foi lida de volta;
  a recomendação indicou `source: ai`.
- Os **7 200** registos diários SmartRest da preparação da IA coincidiram com
  `/sales/daily` em data, prato, quantidade, contagem, proveniência e qualidade.
  Os 80 pratos, 113 ingredientes e 342 linhas de receita também coincidiram
  com os dados brutos da branch `ia`. O CSV de vendas das duas branches tem o
  mesmo SHA-256.

## Problemas reproduzidos

1. **Horizonte de previsão incoerente é aceite.** Um `PUT /ai/forecast-runs/{runId}`
   com `data_cutoff: 2026-12-02`, `forecast_for: 2026-12-10` e
   `horizon_days: 1` responde **201**. A data prevista e o horizonte deixam de
   representar a mesma previsão. A API deve validar essa relação antes de
   guardar o run. Ver `test_forecast_horizon_matches_target_date`.
2. **Alerta da IA para lote inexistente é aceite.** Uma decisão com alerta que
   contém `batch_id: NOT-A-BATCH` responde **201**. O contrato de integridade da
   IA exige que identificadores referidos existam. A API valida o
   `ingredient_id`, mas não o `batch_id` nem o `storage_id` do alerta.
   Ver `test_ai_alert_cannot_reference_unknown_batch`.
3. **Decisão sem vínculo ao modelo continua ativa após trocar de modelo.**
   Registaram-se os modelos `a` e `b`, ativou-se `a`, publicou-se uma decisão
   sem `forecast_run_id` e ativou-se `b`. `GET /ai/recommendations` continuou
   com `source: ai`; o contrato da API diz que, depois de ativar um modelo,
   só contam as previsões e decisões desse modelo. É preciso associar a
   decisão ao modelo ou definir como a ativação trata decisões sem vínculo.
   Ver `test_activation_hides_decisions_without_active_model`.

Os três problemas foram repetidos com o ambiente Python 3.12 criado pelo
`uv run --locked`; não dependem da versão global de Python.

## Como repetir

Numa cópia que contenha os diretórios `ai/` da branch `ia` e `api/` da branch
`api`, instalar as dependências de desenvolvimento da API e definir
`SMARTREST_API_DIR` para o caminho absoluto de `api/`. Na raiz do projeto:

```powershell
$env:SMARTREST_API_DIR = (Resolve-Path api).Path
& 'api/.venv/Scripts/python.exe' -m unittest discover -s ai/tests -v
```

Sem `SMARTREST_API_DIR`, os testes de integração são ignorados e os testes da
preparação de dados continuam a correr isoladamente.

## Limite da conclusão

A branch `ia` contém auditoria, preparação de dados e contratos. Ainda não
contém treino, inferência, recomendação, simulação nem o processo que lê eventos
e publica resultados na API. O teste de publicação usou uma média de sete dias
calculada dos dados preparados, só para verificar o contrato HTTP. A precisão
de um modelo e o funcionamento contínuo da IA não podem ser certificados nesta
etapa. O Worker foi testado localmente; o deploy remoto não foi testado.
