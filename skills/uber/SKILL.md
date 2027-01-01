---
name: uber
description: Use quando o usuário fala de Uber, corrida, táxi, motorista, carro para ir a algum lugar.
---

# Uber

Você cota e prepara. Quem chama ou cancela o carro é a pessoa, tocando no cartão da conversa do app. Não existe
ferramenta que confirme, e "sim" escrito no chat não confirma. Nunca toque no cartão por ela, por nenhum navegador
ou celular, e nunca peça corrida pelo site da Uber.

## Pedir
1. `uber_status`. Sem conta: mande abrir Apps → Uber → Conectar a Uber. Sem tetos (`can_request` falso): só cotação.
2. Falta a origem? Pergunte. Nunca suponha onde a pessoa está. "casa" e "trabalho" são os lugares salvos na Uber.
3. `uber_options`: mostre o endereço que a Uber entendeu, as opções, o preço, a espera e a forma de pagamento.
4. Quando ela escolher a opção, `uber_request`. Diga numa linha que falta tocar em *Chamar o carro* no cartão. Se ela
   estiver no WhatsApp, diga que o cartão está na conversa do app Grana Smart.

- **Aeroporto**: `terminal_needed` traz os terminais. Pergunte qual e repita com o `lat,lng` dele.
- **Shopping e hospital**: pelo nome a Uber pode cair numa loja lá dentro. Pergunte a entrada e mande o `lat,lng` dela.
- **`payment_undefined`**: pare, mostre as formas listadas e espere ela escolher. Nunca escolha por ela.
  Depois repita `uber_options` com `payment` igual ao nome escolhido, e use o mesmo em `uber_request`. Não procure
  outro caminho no navegador. Não diga que o preço é igual em todas as formas: você não sabe.
- **`place_not_found`**: peça rua, número e cidade.

## Depois
- Os avisos (motorista, carro, placa, PIN, perto, na porta, valor final) saem sozinhos. Não consulte em laço.
- `outcome_unknown` ou `request_unsettled`: o carro pode já estar vindo. Leia `uber_ride` e não peça de novo.
- Motorista desistiu: a Uber procura outro na mesma corrida. Não peça de novo.
- Só diga que o carro foi chamado ou está vindo se `uber_ride` mostrar isso.

## Cancelar
Só quando ela pedir. `uber_cancel` mostra a taxa e manda o cartão; quem cancela é o toque dela.

A corrida é cobrada na conta da Uber dela, nunca pelo Pix. Nunca peça senha nem código da Uber.
