# De onde veio este código

Cópia de <https://github.com/benjamin-di/uber-mcp-server> (MIT, aviso em `LICENSE`), presa no commit
`7e1c8d20ea5e23eb1fdc6b7d7a20180e1072ebf2` (versão 0.13.2). Não atualizar sem ler o diff: o código fala com o
site de passageiro da Uber usando a sessão de uma pessoa.

O que **não** veio: `server.py` (FastMCP), `cli.py`, `login/*`, `auth.py`, `accounts.py`, `web_identity.py`,
`connect*.py`, `identity.py`, `logs.py` e os testes. O servidor MCP e o login do projeto não são usados: o Grana Bot
chama a biblioteca direto e faz o login pelo navegador da pessoa (`uber_login.mjs`).

Quem usa aqui é `uber_app.py`. O que mudou em relação ao original:

`account.py` ganhou o gancho `unlisted` (forma de pagamento selecionada que a Uber não lista, ex.: NuPay).

`booking.py`, cancelamento da corrida: compara a taxa aprovada, não o texto do aviso, que muda quando o motorista aparece.

`booking.py`, pedido: `price_slack` aceita uma alta pequena do preço fixo depois do toque (0 na biblioteca; o app usa R$ 1). Os tetos valem sobre o preço novo.
