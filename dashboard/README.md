# Dashboard e digital twin do SmartRest-AR

Aplicação web para o gestor do restaurante, em React com Vite. Mostra vendas, mesas e pedidos, stock e validades, previsões e alertas, e um digital twin em 3D dos dois frigoríficos. Tudo vem da [API](../api/README.md) e atualiza-se em tempo real.

## Correr no computador

Precisas de Node.js 22 ou mais recente e da API a correr em `http://localhost:8787`.

```bash
cd dashboard
npm install
npm run dev        # http://localhost:5174
npm test
```

Só entram contas com o papel `manager`. Para criar uma na API local:

```bash
curl -X POST http://localhost:8787/api/v1/restaurants/smartrest/employees \
  -H "Authorization: Bearer dev-key" -H "Content-Type: application/json" \
  -d '{"name": "Ana", "email": "ana@exemplo.pt", "password": "<pelo menos 8 caracteres>", "role": "manager"}'
```

Para usar a API publicada, cria o ficheiro `.env.local` com `VITE_API_URL=https://smartrest-api.smartrest.workers.dev`.

## Páginas

| Endereço | O que tem |
|---|---|
| `/` | Resumo do dia |
| `/vendas` | Vendas por dia, pratos mais vendidos e funcionários |
| `/sala` | Mesas e pedidos |
| `/stock` | Lotes por validade, níveis por ingrediente e movimentos. Permite registar desperdício |
| `/previsoes` | Procura prevista, compras necessárias e ordem do menu |
| `/alertas` | Alertas ativos e resolvidos. Permite confirmá-los |
| `/frigorificos` | Digital twin |

## Digital twin

A cor da luz segue a temperatura: azul no valor alvo, amarelo no limite de aviso e vermelho no crítico. Cada bloco é um lote, com os que expiram primeiro em cima, e a altura compara o que resta com o stock objetivo do ingrediente.

**Abrir a porta** dura 30 minutos simulados e **Avariar o compressor** 120. Com os valores de origem da API, cada minuto simulado são 3 segundos. Com a porta aberta, a câmara de frescos passa o limite crítico em menos de meio minuto. À terceira leitura crítica seguida os lotes ficam em quarentena e os pratos que dependem deles saem do menu, também para os clientes. Voltam quando a temperatura baixar e o gestor carregar em **Libertar**.

O simulador só trabalha com alguém ligado e gasta o limite diário do plano grátis da Cloudflare. Por isso a dashboard desliga-se ao fim de um minuto com o separador escondido e volta a ligar quando o abres.

## Publicar na Cloudflare

```bash
npm run deploy
```

O endereço publicado tem de estar em `ALLOWED_ORIGINS`, no `api/wrangler.jsonc`, e a API tem de ser publicada outra vez quando ele mudar. O endereço da API está em `.env.production`.

## Segurança

A chave da API nunca é usada aqui. O login devolve tokens, guardados no browser e renovados sozinhos; **Sair** termina a sessão na API. O limite aos gestores é desta aplicação: a API deixa os empregados ler os mesmos dados, porque a app Android precisa de parte deles.
