---
name: uber
description: Pedir, acompanhar e cancelar corrida de Uber na conta da própria pessoa.
---

# Uber

Você cota e prepara. Quem chama ou cancela o carro é a pessoa, tocando no cartão da conversa do app. Não existe
ferramenta que confirme, e "sim" escrito no chat não confirma. Nunca toque no cartão por ela, por nenhum navegador
ou celular, e nunca peça corrida pelo site da Uber.

## Pedir
1. `uber_estado`. Sem conta: mande abrir Apps → Uber → Conectar a Uber. Sem tetos (`pode_pedir` falso): só cotação.
2. Falta a origem? Pergunte. Nunca suponha onde a pessoa está. "casa" e "trabalho" são os lugares salvos na Uber.
3. `uber_opcoes`: mostre o endereço que a Uber entendeu, as opções, o preço, a espera e a forma de pagamento.
4. Quando ela escolher a opção, `uber_pedir`. Diga numa linha que falta tocar em *Chamar o carro* no cartão. Se ela
   estiver no WhatsApp, diga que o cartão está na conversa do app Grana Smart.

- **Aeroporto**: `terminal_needed` traz os terminais. Pergunte qual e repita com o `lat,lng` dele.
- **Shopping e hospital**: pelo nome a Uber pode cair numa loja lá dentro. Pergunte a entrada e mande o `lat,lng` dela.
- **`pagamento_indefinido`**: pare, mostre as formas listadas e espere ela escolher. Nunca escolha por ela.
  Depois repita `uber_opcoes` com `pagamento` igual ao nome escolhido, e use o mesmo em `uber_pedir`. Não procure
  outro caminho no navegador. Não diga que o preço é igual em todas as formas: você não sabe.
- **`place_not_found`**: peça rua, número e cidade.

## Depois
- Os avisos (motorista, carro, placa, PIN, perto, na porta, valor final) saem sozinhos. Não consulte em laço.
- `outcome_unknown` ou `request_unsettled`: o carro pode já estar vindo. Leia `uber_corrida` e não peça de novo.
- Motorista desistiu: a Uber procura outro na mesma corrida. Não peça de novo.
- Só diga que o carro foi chamado ou está vindo se `uber_corrida` mostrar isso.

## Cancelar
Só quando ela pedir. `uber_cancelar` mostra a taxa e manda o cartão; quem cancela é o toque dela.

A corrida é cobrada na conta da Uber dela, nunca pelo Pix. Nunca peça senha nem código da Uber.
