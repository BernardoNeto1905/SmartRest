# SmartRest-AR — módulo de dados e IA

Este diretório contém contratos, preparação de dados, referências de previsão,
avaliação temporal, cálculo de decisões e um worker para a API. O menu em
`../SmartRestAR-Menu/` não é alterado por este módulo.

## Fontes

- `data/raw/cafe/dirty_cafe_sales.csv`: cópia do ficheiro fornecido pelo utilizador,
  publicado em [Kaggle](https://www.kaggle.com/datasets/ahmedmohamed2003/cafe-sales-dirty-data-for-cleaning-training).
  É um conjunto **sintético**, intencionalmente sujo, para ensaios de limpeza.
- `data/raw/smartrest/*.csv`: cópias dos CSV de demonstração do menu SmartRest.
  Também são dados **sintéticos**.

As duas fontes são unidas **no esquema**, não tratadas como vendas do mesmo
restaurante. `dataset_id` e `series_id` impedem que produtos do café em 2023 sejam
interpretados como pratos SmartRest em 2026. Não se fabricaram vendas ou relações
entre produtos para esta etapa.

## Executar

Requer apenas Python 3.11+ e a biblioteca padrão. A partir da raiz do repositório:

```powershell
python ai/run.py audit --as-of 2026-12-15
python ai/run.py prepare
python ai/run.py train
python ai/run.py predict
python -m unittest discover -s ai/tests -v
```

`audit` escreve `reports/audit.json`. `prepare` escreve:

- `data/processed/cafe_transactions_clean.csv`: transações com produto, data e quantidade válidos;
- `data/processed/cafe_rejected.csv`: IDs e motivos de exclusão;
- `data/processed/cafe_daily.csv`: série diária dos oito produtos do café;
- `data/processed/smartrest_daily.csv`: série diária dos pratos SmartRest;
- `data/processed/sales_daily_combined.csv`: união das séries com proveniência;
- `data/processed/manifest.json`: contagens, pressupostos e hashes das fontes.

`train` divide os 90 dias SmartRest cronologicamente em treino, validação e teste,
compara três referências simples e grava `artifacts/forecast_model.json`.
`predict` grava `data/processed/forecast_next_days.json` para 1, 2 e 3 dias.
Os números são de dados sintéticos e não demonstram precisão em vendas reais.

### Worker da API

O worker lê eventos, verifica o modelo ativo e publica previsões e decisões na
API da branch `api`. Precisa de uma API local ou remota acessível e de uma chave:

```powershell
$env:SMARTREST_API_URL = "http://localhost:8787"
$env:SMARTREST_API_KEY = "<chave local>"
python ai/run.py worker            # uma iteração
python ai/run.py worker --watch --interval 15
```

O cursor fica em `state/worker.json` e só avança depois de uma publicação bem
sucedida. A API tem de estar na mesma data de negócio do último dia da série
preparada. O worker ainda não treina com novos pedidos nem executa os jobs de
simulação. O registo `ai/reports/api_integration_review.md` descreve três
validações em falta na versão atual da API; o worker valida o horizonte, associa
sempre decisões a previsões e não envia IDs de lote em alertas próprios.
As necessidades de compra consideram cada dia previsto e a validade dos lotes;
um lote que expira antes da venda prevista não cobre essa procura.

Os outputs são determinísticos para os mesmos ficheiros de entrada. O período é
preenchido por produto/prato entre a primeira e última data da respetiva fonte.
Um zero sem registo explícito recebe `quality_flag=zero_assumed`; dias afetados por
transações sujas recebem `partial`. Estes valores não são prova de vendas reais.

## O que falta depois desta etapa

Faltam dados observados adequados à avaliação preditiva, comparação com modelos
de árvores e PyTorch, ingestão incremental das vendas da API, jobs de treino e
simulação de políticas de reposição. O ficheiro do café não substitui a
avaliação real, pois também é sintético. Ver `CONTRACTS.md` para os limites da
integração atual.
