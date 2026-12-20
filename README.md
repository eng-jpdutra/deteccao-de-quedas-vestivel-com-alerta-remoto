# Detecção de quedas com dispositivo vestível e alerta remoto a cuidadores

Protótipo de sistema embarcado que detecta quedas e avisa cuidadores à distância, pelo Telegram e por um painel web. É o código do Trabalho de Conclusão de Curso *Protótipo de sistema embarcado para aplicação em dispositivo vestível de detecção de quedas, com alerta remoto a cuidadores*, de João Pedro Soares Dutra, Engenharia de Computação, Centro Universitário de Lins (Unilins), 2026, com orientação da Profa. Ma. Giovana Carla Calsavari.

A monografia completa está em [docs/monografia.pdf](docs/monografia.pdf).

> Prova de conceito acadêmica, sem indicação médica e sem regularização como dispositivo de saúde.

![Kit PSoC 6 BLE Pioneer com o shield E-INK](docs/imagens/kit.jpg)

## O que o sistema faz

- **Detecta a queda na placa**, a 200 amostras por segundo, com um algoritmo por limiares inspirado no modelo de três fases da queda (queda livre, impacto e imobilidade).
- **Classifica em dois níveis**: *possível queda*, no instante do impacto, e *alta confiança*, quando o impacto é seguido de imobilidade numa postura diferente da anterior.
- **Avisa os cuidadores** pelo Telegram e por um painel web, que mostra quem recebeu o alerta e quem já está ciente.
- **Tem um botão**: um aperto curto cancela o alerta; segurar por 3 segundos pede socorro.
- **Não perde eventos**: o que acontece sem conexão fica guardado na placa e é entregue quando o Bluetooth volta.
- **Vigia a si mesmo**: um *watchdog* reinicia a placa se ela travar, e o servidor avisa os cuidadores se a casa ou a placa ficarem sem sinal.

## Arquitetura

![Arquitetura do sistema](docs/imagens/arquitetura.png)

| Parte | Onde roda | O que faz |
|---|---|---|
| Firmware | PSoC 6 BLE Pioneer Kit, com FreeRTOS | Lê o acelerômetro BMI160, decide se houve queda e envia o estado por *Bluetooth Low Energy* |
| Ponte | Computador da casa | Recebe a placa por Bluetooth e repassa ao servidor por HTTPS; sem internet, guarda os eventos numa fila em disco |
| Servidor | Máquina na internet (VPS) | Envia os alertas ao Telegram, recebe o "Estou ciente", serve o painel e guarda o histórico |
| Gateway | Um computador só | Ponte e servidor num programa só, para a bancada e os testes |

![Painel do cuidador (dados fictícios)](docs/imagens/painel.png)

## Resultados

O algoritmo do firmware foi avaliado, sem alterações, sobre a base pública SisFall. Os limiares foram escolhidos nos voluntários ímpares e testados nos pares, e a escolha foi conferida por validação cruzada, deixando um voluntário de fora por vez.

| Avaliação (nível de alta confiança) | Sensibilidade | Especificidade |
|---|---|---|
| Voluntários de teste (pares) | 87,2% | 99,6% |
| Validação cruzada por voluntário | 88,0% | 99,5% |

![Limiares de partida e escolhidos](docs/imagens/limiares.png)

Nos ensaios de bancada, o Telegram aceitou os alertas em menos de um segundo. Conectada e em repouso, a placa consome 0,31 mA (0,13 mA só anunciando, sem conexão).

## Pastas

| Pasta | O que tem |
|---|---|
| [firmware/](firmware/) | Aplicação do ModusToolbox. O código do projeto está em `firmware/src/` |
| [gateway/](gateway/) | Programas do computador, em Python: `gateway.py`, `servidor.py`, `ponte.py`, o painel e os testes |
| [implantacao/](implantacao/) | Como pôr o servidor numa VPS com HTTPS |
| [replay/](replay/) | Roda o núcleo do algoritmo sobre a base SisFall; resultados e figuras em `replay/resultados/` |
| [medicao/](medicao/) | Roteiro dos ensaios, análise dos logs, registros dos ensaios e o firmware anterior, usado na comparação de consumo |
| [docs/](docs/) | A monografia e as figuras deste README |

Arquivos de `firmware/src/`:

| Arquivo | Papel |
|---|---|
| `main.c` | Inicia o hardware e cria as tarefas |
| `deteccao_queda.c` | Tarefa de queda: gatilhos do sensor, análise, botão e saúde do sensor |
| `nucleo_queda.c` | A decisão da queda, sem dependência de hardware; é o mesmo código usado no replay |
| `ui_saude.c` | LED, sinal de funcionamento e *watchdog* |
| `ble_servico.c`, `app_bt_utils.c` | Bluetooth: anúncio, conexão e as características |
| `registro_eventos.c` | Eventos guardados até o computador confirmar o recebimento |
| `caixa_preta.c` | Registro do que a placa fazia antes de um reinício pelo *watchdog* |
| `tela.c` | Tela de status no E-INK (opcional) |
| `medicao.c` | Instrumentação dos builds de medição |
| `comum.h` | Definições compartilhadas, entre elas o byte de estado |

## Como montar

### O que é preciso

- **Placa**: PSoC 6 BLE Pioneer Kit (CY8CKIT-062-BLE) com o shield E-INK (CY8CKIT-028-EPD), que traz o acelerômetro BMI160.
- **ModusToolbox 3.8**, da Infineon, para compilar e gravar o firmware.
- **Um computador com Bluetooth** (um adaptador USB basta), com Windows ou Linux e Python 3 (os ensaios usaram o 3.14).
- **Um bot do Telegram**: no Telegram, converse com o [@BotFather](https://t.me/BotFather), envie `/newbot` e guarde o token que ele devolve.

Clone o repositório num caminho **sem espaços**: o `make` do ModusToolbox não aceita espaços no caminho.

```bash
git clone https://github.com/eng-jpdutra/deteccao-de-quedas-vestivel-com-alerta-remoto.git
cd deteccao-de-quedas-vestivel-com-alerta-remoto
```

### 1. Firmware

Com o kit ligado ao computador pelo USB da KitProg3:

```bash
cd firmware
make getlibs                     # baixa as bibliotecas para ../mtb_shared (só na primeira vez)
make build TELA=0 MEDICAO=0      # compila
make program TELA=0 MEDICAO=0    # compila e grava na placa
```

No Windows, rode esses comandos no `modus-shell` que vem com o ModusToolbox, ou use o atalho `.\firmware.ps1 program`, na raiz do repositório (as opções estão no início do arquivo). No Linux, se o ModusToolbox estiver em `/opt/Tools`, acrescente `CY_TOOLS_PATHS=/opt/Tools/ModusToolbox/tools_3.8` aos comandos.

| Opção do build | Efeito |
|---|---|
| `TELA=1` | Liga a tela de status no E-INK (veja abaixo) |
| `MEDICAO=1` | Build de medição, com a instrumentação de tempos (`2` acrescenta o log bruto) |
| `SEM_DEEPSLEEP=1`, `SEM_TICKLESS=1` | Desligam os modos de baixo consumo, para comparar o consumo |

As demais opções, usadas nos ensaios de falha, estão no `firmware/Makefile`.

**Tela E-INK (opcional).** As duas bibliotecas da tela não estão em `firmware/deps/` e precisam ser baixadas à mão, uma vez:

```bash
cd ../mtb_shared
git clone -b release-v6.32.0 https://github.com/Infineon/emwin.git emwin/release-v6.32.0
git clone -b release-v1.1.0 https://github.com/Infineon/display-eink-e2271cs021.git display-eink-e2271cs021/release-v1.1.0
```

Depois, compile e grave com `TELA=1`.

### 2. Segredos

```bash
cp gateway/segredos.exemplo.py gateway/segredos.py
```

Abra o `gateway/segredos.py` e ponha o token do bot em `TOKEN`. Esse arquivo fica fora do git.

### 3. Tudo num computador (o jeito mais simples)

```bash
python -m venv .venv
source .venv/bin/activate          # no Windows: .venv\Scripts\activate
pip install -r gateway/requirements.txt
python gateway/gateway.py
```

O painel abre em <http://127.0.0.1:5000>. Para receber os alertas, abra o seu bot no Telegram e toque em **Iniciar**: o pedido aparece no painel, em **Contatos**, com **Aceitar** e **Recusar**. O painel também mostra um QR code do bot, para quem for cuidador apontar a câmera do celular.

No Windows, o `iniciar.bat` (dois cliques) faz isso sozinho: confere o Python, cria o ambiente, instala as bibliotecas e abre o gateway e o painel.

Opções úteis: `--sem-serial` deixa a porta serial da placa livre para outro programa; `--so-serial` mostra só o terminal da placa, sem Bluetooth.

### 4. Servidor na internet e ponte em casa (opcional)

Com o servidor numa VPS, os cuidadores são avisados também quando o computador da casa desliga ou perde a internet. O passo a passo está em [implantacao/README.md](implantacao/README.md). Em resumo:

1. Na VPS, instale com o `implantacao/instalar.sh` (Caddy com HTTPS e o `servidor.py` como serviço) e rode `servidor.py --configurar`, que cria a senha do painel e o `TOKEN_PONTE`.
2. No computador da casa, ponha o endereço do servidor em `URL_SERVIDOR`, no `gateway/settings.py`, e o mesmo `TOKEN_PONTE` no `segredos.py`.
3. Rode `python gateway/ponte.py`.

Use um modo de cada vez: o `gateway.py` e o servidor usariam o mesmo bot do Telegram.

Para experimentar os dois no mesmo computador: `python gateway/servidor.py --configurar`, depois `python gateway/servidor.py` e, em outro terminal, `python gateway/ponte.py`.

### 5. Testes

Os testes do gateway, do servidor e da ponte rodam sem a placa e sem rede:

```bash
cd gateway
python -m unittest
```

### 6. Replay sobre a base SisFall

O replay compila para o computador o mesmo `nucleo_queda.c` do firmware e o roda sobre os ensaios da base SisFall.

1. Baixe o `SisFall.zip`. A cópia usada no trabalho veio do Zenodo (registro 22212281), porque o endereço original da base estava fora do ar.
2. Instale as bibliotecas e rode, apontando a pasta onde está o `.zip`:

```bash
pip install -r replay/requirements.txt
python replay/replay_sisfall.py <pasta com o SisFall.zip>
```

Os outros scripts da pasta (`validacao_cruzada.py`, `postura.py`, `robustez.py`, `classificador.py`, `figuras.py`) refazem as demais análises da monografia. O cabeçalho de cada um explica o que faz e como rodar.

### 7. Ensaios e medições

O roteiro dos ensaios de bancada, do consumo e dos tempos está em [medicao/COMO_MEDIR.md](medicao/COMO_MEDIR.md).

## O byte de estado (FallStatus)

A placa informa o seu estado num único byte:

| Bits | Significado |
|---|---|
| 0 e 1 | Nível: 0 normal, 1 possível queda, 2 alta confiança, 3 pedido de socorro |
| 5 | O detector está parado há mais de 1 hora (fora do corpo, ou a pessoa imóvel) |
| 6 | O sensor de movimento não responde |
| 7 | O último alerta foi cancelado no botão |

O firmware (`comum.h`) e o computador (`gateway.py`) mudam juntos, e o computador vai primeiro: ele descarta um byte com bits que não conhece.

## Origem e licença

O firmware partiu do exemplo "Bluetooth LE Find Me", da Infineon, distribuído sob a licença do arquivo [LICENSE](LICENSE). A base SisFall é de Sucerquia, López e Vargas-Bonilla (*Sensors*, 2017) e não está incluída neste repositório.

## Como citar

DUTRA, João Pedro Soares. **Protótipo de sistema embarcado para aplicação em dispositivo vestível de detecção de quedas, com alerta remoto a cuidadores**. 2026. Trabalho de Conclusão de Curso (Engenharia de Computação) – Centro Universitário de Lins, Lins, 2026.
