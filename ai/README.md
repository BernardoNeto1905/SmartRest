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

### Cenário sintético do Pé na Areia

O cenário `pena_areia_synthetic_v1` cobre 92 dias, de junho a agosto de 2026,
e 23 produtos. Usa as rotinas de verão e as estimativas relatadas pelo utilizador.
As datas dos eventos, o tempo, os volumes exatos e as quotas por bebida são simulados.

| Ficheiro em `data/synthetic/pena_areia/` | Conteúdo |
| --- | --- |
| `services.csv` | Sala ao almoço e ao jantar e areal no início do almoço e à tarde. Inclui abertura, clima, eventos, comensais, mesas e aceitação de água. |
| `sales_by_service.csv` | Vendas por produto e serviço, com unidade de venda. Nas sardinhas distingue doses pedidas, vendidas, reservadas, repetições, ruturas e unidades consumidas. |
| `daily_sales.csv` | Vendas agregadas para a previsão atual, com um registo por dia e produto, incluindo zeros explícitos. |

À segunda o restaurante fecha e ao domingo não há jantar. O areal só tem
bebidas. À chuva normal entram menos comensais e menos mesas aceitam água,
mas vende-se mais café no total para um dia da semana equivalente. A tempestade
simula uma quebra de movimento mais forte. O cenário usa cerca de 40 cafés de
sala por 90 comensais ao almoço em dias de sol, 10 a 15 doses de sardinha
disponíveis ao domingo e 3 a 4 sardinhas por serviço inicial ou repetição.
As repetições consomem stock sem criar outra venda. A água oferecida é contada
por mesa e não entra como venda. Vinho e sangria em `pedido` não pressupõem
uma unidade de volume ou de stock. O cenário usa doses para os pratos principais.
Produtos vendidos ao peso ou pratos para partilhar precisam da sua própria
conversão quando forem usados registos reais.

```powershell
python ai/run.py simulate-beach
python ai/run.py train --dataset-id pena_areia_synthetic_v1
python ai/run.py predict --dataset-id pena_areia_synthetic_v1
```

A geração usa a semente `216`. O treino e a previsão deste cenário escrevem em
`state/pena_areia/`. As referências atuais leem as vendas diárias por produto.
`services.csv` conserva as variáveis de contexto para comparar cenários e para
um modelo futuro que use clima, serviço e eventos. As séries têm identificadores
próprios e servem para avaliação local do cenário.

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
