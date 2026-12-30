# Uber, app do Grana Bot

Pede corrida pela conversa: mostra o preço num cartão, chama o carro só com o toque da pessoa e acompanha até o fim.
O caminho não é oficial da Uber: pode parar de funcionar, e a Uber pode restringir a conta.

## Pastas
- `app.json`: o que o app é, o que acessa e as perguntas da instalação.
- `icone.svg`: ícone do menu e do catálogo.
- `plugin/`: plugin do Hermes (`plugin.yaml`, `register(ctx)`, skills e código). Roda na máquina do usuário.
- `paginas/`: páginas que aparecem no menu.
- `testes/`: não vão para a máquina.

## Publicar uma versão
1. Mude `versao` no `app.json` e `version` no `plugin/plugin.yaml` (as duas iguais).
2. Testes verdes e commit na `main`.
3. No `grana-bot`, troque o `commit` deste app em `catalogo.json`. É esse commit fixo que chega ao usuário.

Quem pode ver o app também se define lá, em `so_para`. Nada de segredo nem de dado de pessoa neste repositório.

## Testes
    python3 testes/test_uber.py                                  # sem rede, com uma Uber falsa
    GRANA_BOT=<pasta do grana-bot> python3 testes/test_rotas.py    # de ponta a ponta com o roteador; roda na VM

Nenhum teste chama carro de verdade.
