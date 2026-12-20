# Logs da bancada de 14/11/2026

Logs do Tera Term da regressão do firmware revisado em 08/11/2026, sem horário nas linhas (a opção Timestamp não estava marcada). Os horários estão no banco do gateway, `gateway/quedas.db`.

| Arquivo | Itens do roteiro | Nome original |
|---|---|---|
| `inicio.log` | Boot e conexão, com resets manuais | `logsfdsfds` |
| `teste1.log` | 1 e 2: queda com imobilidade e cancelamento no botão | `teste1` |
| `teste3.log` | 3 e 4: gateway fechado e placa desligada | `teste3` |
| `teste5.log` | 5: placa desligada com alerta aberto | `teste5` |
| `teste6.log` | Caso do adaptador removido, 6 (internet fora) e 7 (queda com movimento e queda livre sem impacto) | `teste6` |
| `teste8.log` | 8: "Estou ciente" e LED8 | `teste8` |

O item 9, o watchdog, não ficou em log: o Tera Term parou de gravar quando a placa foi regravada. O resultado foi anotado à parte: o boot seguinte à gravação saiu sem a linha do watchdog, e os 10 boots seguintes, com ela.
