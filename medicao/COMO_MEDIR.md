# Roteiro de bancada

Comandos rodados na raiz do repositório. O terminal serial da placa aparece no próprio gateway, que grava um `gateway\logs\placa_<data>.log` por sessão, com horário em cada linha. Feche o Tera Term antes, porque só um programa abre a porta. Para medir sem gateway, use `python gateway\gateway.py --so-serial`: ele lê a placa sem conectar por BLE. Se a porta cair, como ao regravar a placa, o gateway tenta reabri-la sozinho a cada 3 s (ainda não conferido na placa). Se preferir o Tera Term (115200), rode o gateway com `--sem-serial` e salve o log em File > Log, com a opção Timestamp marcada e um log novo a cada teste. O `analisar_log.py` aceita os dois formatos.

## 1. Regressão do firmware final

`.\firmware.ps1 program`, depois `python gateway\gateway.py` e o painel em http://127.0.0.1:5000

| Teste | Resultado esperado |
|---|---|
| Ligar a placa | Branco e depois pisca verde a cada 2 s quando conectar. Sem gateway, pisca amarelo |
| Queda seguida de imobilidade | Vermelho fixo e "possível queda" no impacto; "queda confirmada" cerca de 2 s depois. No Tera Term, uma linha `[diag]` só, sem uma segunda "impacto=NAO" logo depois |
| Queda seguida de movimento | Fica só em "possível queda" |
| Largar em algo macio, sem impacto | Volta a piscar depois de até 4 s, sem nenhum aviso |
| Repetir o anterior com alerta pendente | Continua vermelho |
| Apertar o botão com alerta | Volta a piscar e o Telegram avisa o cancelamento. Depois de "queda confirmada", a resposta é imediata; durante uma análise, espera ela acabar. O gateway registra `FallStatus = 0 (ultimo alerta cancelado no botao)` |
| Tocar em "Estou ciente" no Telegram | Avisa que o cuidador está ciente, os lembretes param e o painel registra. Na placa, o LED8 acende em cerca de 1 s ("ajuda a caminho"), o vermelho continua e o alerta segue aberto. Ao apertar o botão, os dois apagam |
| Tocar em "Estou ciente", fechar o gateway (Ctrl+C) e abrir de novo | O gateway mostra "A queda N estava aberta quando o gateway fechou" e, ao conectar, "A placa confirmou a queda N". O LED8 continua aceso, não chegam lembretes e não aparece queda nova no painel |
| Com um alerta aberto, fechar o gateway, apertar o botão e abrir o gateway | Ao conectar, o Telegram avisa o cancelamento, e o painel fecha a mesma queda, sem deixar nenhuma aberta |
| Não responder a um alerta | Lembrete a cada 2 min, no máximo 3 |
| Fechar o gateway por 3 min e abrir de novo | A placa continua anunciando e reconecta; um alerta pendente chega logo após conectar |
| Desligar a placa | Aviso de sem sinal em até cerca de 155 s; ao religar, aviso de que voltou |
| Desligar e religar a placa com alerta pendente | Ao reconectar, o Telegram avisa que o detector reiniciou e que a pessoa **não** cancelou o alerta. O painel mostra "Não: o detector reiniciou" na coluna do botão, e nada diz "Alerta cancelado" |
| Tirar a internet do notebook (desconectar da rede Wi-Fi, sem modo avião nem tirar o adaptador, que também faz o Bluetooth), provocar uma queda e devolver a internet 2 min depois | Enquanto estiver sem internet, o painel mostra "O último envio ao Telegram falhou" e o gateway repete as tentativas. Quando a internet volta, o alerta chega, seguido dos lembretes acumulados, na ordem |
| Chacoalhar a placa e soltar na mão | Pode dar "possível queda", mas não "queda confirmada" se houver movimento |

### 1a. O que entrou em 15/11/2026

Botão de socorro, falha do sensor, prova de vida da tarefa de queda e heartbeat de 5 s com alerta. Refaça também as linhas da tabela acima que usam o botão: agora o cancelamento sai ao **soltar** o botão, cerca de 30 ms depois, e não mais ao apertar.

| Teste | Resultado esperado |
|---|---|
| Ligar a placa | No terminal, uma linha só para o sensor: `Sensor pronto: queda livre e impacto armados (INT1)`. Nenhuma linha `[sensor]` |
| Deixar 5 min em repouso, conectada | Nenhuma linha `[sensor]` no terminal. Se aparecer `[sensor] BMI160 fora da configuracao (id=.. pmu=.. int=..)`, anote os três valores: é a conferência do sensor, a cada 60 s, estranhando algo |
| Toque rápido no botão, sem alerta | Nada acontece |
| Segurar o botão por 3 s, sem alerta | Aos 3 s, ainda com o dedo no botão: LED vermelho piscando rápido, `>>> PEDIDO DE SOCORRO` no terminal, Telegram "SOCORRO: ... pediu ajuda no botão do detector", com o botão "Estou ciente", e o painel em "SOCORRO". Soltar o botão não cancela |
| Toque rápido depois do socorro | Cancela: LED volta a piscar verde, Telegram "Tudo bem", painel fecha o alerta |
| Queda confirmada e, depois, segurar 3 s | O vermelho fixo passa a piscar; Telegram "SOCORRO: ... depois da queda"; no painel, a mesma linha do histórico vira "Pedido de socorro" |
| "Estou ciente" e, depois, segurar 3 s | O LED8 continua aceso depois do socorro: a confirmação do cuidador não se perde |
| Segurar o botão durante uma análise (logo depois de um impacto) | O socorro sai quando a análise acaba, se o botão ficou 3 s apertado |
| Com um alerta aberto, olhar o log do gateway por 2 min | Nenhum aviso repetido no Telegram. Na tela do gateway, `Estado: queda` aparece uma vez só; no `gateway/logs/gateway.log`, uma vez por minuto, embora a placa o repita a cada 5 s |
| Desligar a placa, tirar o shield e religar | LED magenta fixo; terminal `[sensor] *** O SENSOR NÃO RESPONDE`; Telegram "o sensor de movimento não responde. Quedas NÃO estão sendo detectadas"; painel "Sensor do detector com defeito". Segurar o botão 3 s ainda pede socorro |
| Desligar, recolocar o shield e religar | Tudo normal, e o Telegram avisa que o sensor voltou a funcionar |

Não tire nem ponha o shield com a placa ligada. Para ver a falha e a volta do sensor com a placa em funcionamento, use o build de teste abaixo.

**Teste da falha do sensor**, uma vez: `.\firmware.ps1 program -TesteSensor`, com o gateway aberto. O build finge que o sensor sumiu entre 30 s e 90 s depois do boot. Cerca de 60 s depois de ligar: LED magenta, `[sensor] *** O SENSOR NÃO RESPONDE` e o aviso no Telegram. Cerca de 120 s depois de ligar: `[sensor] O sensor voltou a responder`, LED verde e o aviso de volta. Uma queda depois disso ainda é detectada.

**Teste da prova de vida**, uma vez: `.\firmware.ps1 program -TesteTravaQueda`. Esse build bloqueia a tarefa de queda 30 s depois do boot, e o resto continua rodando (o LED segue piscando). O terminal mostra `[teste] tarefa de queda bloqueada de proposito`; cerca de 10 s depois, `*** A tarefa de queda nao responde ha 10 s ***`; e, de 4 a 6 s depois disso, a placa reinicia e mostra `*** Reinicio pelo watchdog ***`. O ciclo se repete a cada 45 a 50 s. Com o firmware de antes, essa placa ficaria "viva" para sempre, sem detectar nada. Depois, grave o firmware normal de novo.

**Nome Bluetooth.** O gateway aceita "Detector de Quedas" e "Find Me Target" (`gateway/settings.py`), então a troca pode ser feita quando você quiser, e o `baseline.hex` da linha A continua sendo achado. Para trocar: no Eclipse, Quick Panel > Bluetooth Configurator; em GAP Settings > General, mude o Device Name para `Detector de Quedas`; confira no pacote de anúncio (Advertisement Packet) se o nome completo ainda cabe, salve e recompile. O `GeneratedSource/` é regerado pela ferramenta. Depois, confira se o gateway conecta e mostra o nome novo no log.

Se o LED ficar com a cor errada ou não acender, anote: ele deixou de usar PWM.

Durante toda a bancada, o Tera Term **nunca** deve mostrar `*** Reinicio pelo watchdog ***` com o firmware normal. Se mostrar, o firmware travou em algum ponto: anote o que estava sendo feito.

**Teste do watchdog**, uma vez: `.\firmware.ps1 program -TesteWatchdog`. Esse build para de alimentar o watchdog 30 s depois do boot. Entre cerca de 34 e 38 s depois de ligar, a placa reinicia sozinha, e o Tera Term mostra a linha acima no boot seguinte. O ciclo se repete. Depois, grave o firmware normal de novo. Pelo Eclipse, isso exige acrescentar `TESTE_WATCHDOG` nos defines, então o `firmware.ps1` é mais simples aqui. Para depurar com breakpoints, use `-SemWatchdog`, senão a placa reinicia na pausa.

### 1c. O que entrou em 21/11/2026

Postura na alta confiança, aviso de detector parado, entrega confirmada pelo Bluetooth e registro de eventos sem conexão.

**Ordem de publicação.** O servidor da VPS precisa ser atualizado **antes** de gravar este firmware: um gateway antigo descarta o byte de estado inteiro quando vê o bit novo (detector parado), e com ele um pedido de socorro feito nessa hora.

**Bluetooth Configurator**, uma vez, antes de gravar (no Eclipse, Quick Panel > Bluetooth Configurator; em GATT Settings, no serviço FallService):

1. Característica **FallStatus**: em Properties, desmarque **Notify** e marque **Indicate**. Mantenha Read.
2. Característica **Vitals**: renomeie **a característica** para **Eventos**, clicando no item Vitals da árvore (o campo de dentro dela pode ter qualquer nome; é do nome da característica que sai o `HDLC_FALLSERVICE_EVENTOS_VALUE` que o código espera); em Properties, desmarque Notify e marque **Indicate** (mantenha Read); mude o tamanho (Length) para **8** bytes. **Não mude o UUID**: o gateway procura a característica por ele.
3. Salve. O `GeneratedSource/` é regerado pela ferramenta. Recompile: se o tamanho de Eventos ficar menor que 8, o build para com a mensagem "a caracteristica Eventos precisa de 8 bytes".

Sem esses passos, o firmware compila e funciona como antes, com notificação sem confirmação e sem enviar os eventos (eles ficam guardados na placa).

| Teste | Resultado esperado |
|---|---|
| Ligar a placa com o gateway aberto | No log da placa, `Estado 0 recebido pelo gateway (N ms)`, com N de algumas dezenas de ms. No log do gateway, `Evento N da placa: o detector foi ligado ou reiniciado` |
| Queda seguida de imobilidade, deitando a placa (girar 90° em relação a como estava antes) | Como antes: "possível queda" e, cerca de 2 s depois, "queda confirmada". A linha `[diag]` mostra `postura=N graus`, com N perto de 90. Na placa, `Estado 1 recebido pelo gateway` e depois `Estado 2 recebido pelo gateway` |
| Impacto e imobilidade **sem** girar a placa (bater a placa na mesa e deixá-la na mesma posição) | Fica só em "possível queda". A linha `[diag]` diz `parado sem mudar de postura -> POSSIVEL`, com `postura=` perto de 0 |
| Impacto, deitar a placa e continuar mexendo nela por 4 s | "queda confirmada" ao fim da janela: `[diag] ... deitado no fim -> ALTA` |
| `.\firmware.ps1 program -TesteSemMovimento` e deixar a placa parada na mesa | Cerca de 2 min depois: `*** Detector parado há 2 min` na placa, Telegram "ATENÇÃO: o detector está parado há mais de 1 hora..." e, no painel, "Detector parado há mais de 1 hora" (o texto fala em 1 h, que é o valor do firmware normal). Ao mexer: `O detector voltou a se mexer` e o Telegram "O detector voltou a se mexer". Depois, grave o firmware normal de novo |
| Fechar o gateway, provocar uma queda, cancelar no botão e, 2 min depois, abrir o gateway | Ao conectar, o FallStatus diz "normal", como antes. Em até cerca de 5 s, o Telegram recebe "Enquanto o detector estava sem contato com o gateway, ele registrou:" com a possível queda (ou a queda) e o cancelamento, nos horários certos. No log do gateway, uma linha `Evento N da placa` para cada um |
| Com o gateway fechado, gravar `.\firmware.ps1 program -Tela -TesteWatchdog`; nos primeiros 30 s depois do boot, provocar uma queda e cancelar no SW2; esperar a placa reiniciar sozinha (cerca de 36 s depois do boot) e abrir o gateway. Depois, gravar o firmware normal de novo | O resumo traz a queda, o cancelamento e "o detector reiniciou pelo watchdog" (uma linha a cada reinício, porque esse build trava a cada ciclo), com a nota "Horários aproximados": os eventos sobrevivem ao reinício pelo watchdog. O botão de reset (SW1), a gravação e a falta de energia, ao contrário, apagam os eventos guardados (visto na bancada de 21/11/2026: depois do SW1, a numeração recomeça do 1) |
| Com o gateway aberto, olhar o log da placa por 5 min | Nenhuma linha `O gateway não confirmou` |

Os números da postura vêm do replay (`replay/postura.py` e a linha `com_postura` de `replay/resultados/tabela_final.csv`).

## 1b. Tela do E-INK

Grave pelo Eclipse com `TELA?=1` no Makefile (o valor atual), ou com `.\firmware.ps1 program -Tela`. O `firmware.ps1` sem `-Tela` grava sem a tela, e o Eclipse também, se a chave estiver em 0.

| Teste | Resultado esperado |
|---|---|
| Ligar a placa | Em alguns segundos, a tela mostra "Monitorando" e "Sem conexão com o gateway", e o terminal da placa mostra `Tela atualizada (N ms)`. Se aparecer `A tela E-INK não respondeu`, o resto do firmware segue normal |
| Abrir o gateway | Cerca de 10 s depois de conectar, a tela passa a "Conectado ao gateway". A espera é de propósito, para uma reconexão rápida não piscar a tela |
| Queda com imobilidade | "QUEDA DETECTADA" numa faixa preta, logo depois do LED vermelho. Antes, pode passar por "POSSÍVEL QUEDA" |
| Tocar em "Estou ciente" | A tela mostra "Ajuda a caminho: um cuidador viu o alerta", junto com o LED8 |
| Apertar o botão | Volta a "Monitorando", com o rodapé "Para pedir ajuda, segure o SW2 por 3 s." |
| Segurar o botão por 3 s | "PEDIDO DE SOCORRO" na faixa preta. Confira se o título cabe na largura da tela |
| `.\firmware.ps1 program -Tela -TesteSensor` | Cerca de 60 s depois de ligar, "SENSOR COM DEFEITO: Quedas não estão sendo detectadas"; aos 120 s, volta a "Monitorando" |
| Queda com o gateway fechado | "Sem conexão: o aviso sai quando o gateway voltar" |
| Tudo acima | A detecção, o LED e o Telegram se comportam como sem a tela |

## 2. Consumo

Sem depurador. Tire o jumper J8, ponha o amperímetro com o + no pino 2 e alimente pela USB J10. Depois de gravar, desligue e religue a placa. Faça 3 medições de 30 a 60 s em cada linha e anote a escala e a tensão.

O guia do kit não diz se o shield e os LEDs passam por J8. Meça a linha B com e sem o shield para descobrir.

| Linha | Firmware | Condição |
|---|---|---|
| A | `medicao\baseline\baseline.hex` (antes) | Conectado, em repouso |
| B | Final, `.\firmware.ps1 program` (sem a tela; pelo Eclipse, só com `TELA?=0` no Makefile) | Conectado, em repouso |
| C | Final | Sem gateway, anunciando |
| D | `.\firmware.ps1 program -Medicao 1 -SemDeepSleep` | Conectado, em repouso |
| E | `.\firmware.ps1 program -Tela` | Conectado, em repouso, com a tela mostrando "Monitorando". Meça também uma troca de tela (provoque uma queda e cancele), para ver o pico da atualização |

**Fotos com a tela identificando o firmware.** `-RotuloConsumo 2` grava o firmware final com uma placa fixa no E-INK ("Firmware final com Deep Sleep", ou "sem Deep Sleep" junto com `-SemDeepSleep`), desenhada uma vez só: com a tela parada, o consumo é o da linha B (medido em 22/11/2026: 0,32 mA com a tela, 0,31 mA sem ela). Para a foto da linha A, grave antes `-RotuloConsumo 1`, que escreve "Firmware anterior", e só depois o `baseline.hex`: ele não usa a tela, e o E-INK guarda a imagem sem energia.

Para gravar a linha A pelo ModusToolbox, use o Programmer apontando para o `.hex`. O build de medição da linha D consome um pouco a mais, e a comparação A com B é a principal. A linha E mostra o custo da tela: o E-INK mantém a imagem sem energia, então em repouso ela deve custar perto de zero, e o gasto fica nas atualizações.

## 3. Latência, jitter e pilha

`.\firmware.ps1 program -Medicao 1`, com o log do terminal ligado.

- **Estímulo automático:** ligue um fio de P9_0 (pino 2 do J2) a P0_4 (SW2). A cada 1000 eventos, sai um bloco `[E1]`, o que leva cerca de 2 min. Rode com o gateway conectado e depois sem ele.
- **Low-g e jitter:** tire o fio e faça ao menos 30 quedas. Cada uma gera `[E1L]`, `[BLE]` e `[E2]`. Uma análise aberta por um gatilho que chegou durante a anterior não gera `[E1L]`, porque não houve despertar por interrupção. Se ela começar antes de a anterior terminar de imprimir, fica fora do log inteira.
- **Pilha:** os blocos `[PILHA]` saem a cada 10 s. Exercite todos os caminhos: alerta, botão, reconexão.
- **Osciloscópio (se houver):** ponta em P13_1 e outra em P9_1 (pino 4 do J2). A subida de P9_1 menos a de P13_1 é a latência até a ISR; a largura do pulso é a latência até a tarefa.

Depois: `python medicao\analisar_log.py log.txt`

Confira a linha `[CLK]`. Ela deve ficar perto de 100000 ciclos por tick (clock de 100 MHz). Bem abaixo disso, o contador para durante o sono: os tempos que cruzam o sono saem subestimados, e isso precisa ser declarado no texto.

## 3b. A tela do E-INK não atrasa a queda

Com `.\firmware.ps1 program -Medicao 1 -Tela`, repita as quedas da seção 3. Cada troca de tela imprime `Tela atualizada (N ms)`, e a atualização completa bloqueia a tarefa da tela por 1 a 2 s. A tarefa de queda tem prioridade maior e deve preemptar a tela: compare `[E1L]` e `[E2]` com os da seção 3, sem a tela. Para pegar uma queda durante uma atualização, provoque a queda logo depois de cancelar a anterior, porque o cancelamento redesenha a tela. Confira também na linha `[PILHA]` quanto sobra da pilha da "Tarefa Tela" (4096 palavras).

## 4. Figura de uma queda real

`.\firmware.ps1 program -Medicao 2`, faça quedas e rode:

`python medicao\analisar_log.py log.txt --saida medicao\quedas`

Cada análise vira um CSV em mg, com tempo e magnitude. A primeira amostra vem depois do gatilho, então o que veio antes dele não aparece.

## 5. Replay no computador

Precisa de `pip install numpy matplotlib ziglang` e do `SisFall.zip` numa pasta à sua escolha, aqui `<sisfall>`.

- `python replay\replay_sisfall.py <sisfall>`: varredura completa, cerca de 10 min
- `python replay\robustez.py <sisfall>`: atraso e filtro
- `python replay\figuras.py <sisfall>`: tabela final e figuras em `replay\resultados`
- `python replay\postura.py <sisfall>`: escolha do ângulo de postura (`ANGULO_POSTURA_GRAUS`), nos sujeitos ímpares
- `python replay\classificador.py <sisfall>`: estudo da árvore de decisão para o primeiro alerta, contra a regra do firmware e a de postura
