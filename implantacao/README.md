# Servidor na VPS

Põe o `servidor.py` numa máquina na internet, com HTTPS, e deixa em casa só a ponte (`ponte.py`), que fala com a placa por Bluetooth. Com o servidor fora de casa, os cuidadores são avisados também quando o computador da casa desliga ou perde a internet.

```
placa  --Bluetooth-->  ponte.py (computador da casa)  --HTTPS-->  Caddy --> servidor.py (VPS)  -->  Telegram e painel
```

O que roda em cada lugar:

| Onde | O quê | Guarda |
|---|---|---|
| VPS | Caddy (HTTPS) e `servidor.py`, como serviço | histórico, cadastro da pessoa, token do bot, senha do painel |
| Casa | `ponte.py` | fila dos eventos ainda não entregues e o `TOKEN_PONTE` |

O `gateway.py` não roda junto com o servidor: os dois usariam o mesmo bot do Telegram.

## O que é preciso ter

- Uma VPS com Ubuntu 22.04 ou mais novo, ou Debian 12, com IP público e as portas 22, 80 e 443 abertas. A menor configuração serve (1 vCPU, 512 MB).
- Um nome para o servidor. Sem domínio próprio, use o IP com traços e `.sslip.io` no fim: para o IP 203.0.113.9, o nome é `203-0-113-9.sslip.io`.
- O token do bot do Telegram, o mesmo do `gateway/segredos.py` deste computador.

## 1. Montar o pacote, neste computador

```powershell
.\implantacao\empacotar.ps1
```

Gera `detector-servidor.zip`, só com o código. O `segredos.py`, o banco, os logs e o cadastro da pessoa ficam de fora.

## 2. Enviar e instalar, na VPS

```powershell
scp detector-servidor.zip root@IP_DA_VPS:/root/
ssh root@IP_DA_VPS
```

Na VPS:

```bash
apt-get install -y unzip
rm -rf /root/detector && mkdir /root/detector && cd /root/detector
unzip ../detector-servidor.zip
bash implantacao/instalar.sh 203-0-113-9.sslip.io     # o seu nome aqui
# com domínio próprio, todos os nomes, o principal primeiro:
# bash implantacao/instalar.sh detector.exemplo.com.br www.detector.exemplo.com.br 203-0-113-9.sslip.io
```

O instalador cria o usuário `detector`, põe o código em `/opt/detector/gateway`, instala as bibliotecas num ambiente próprio, registra o serviço e configura o Caddy.

## 3. Configurar, uma vez

```bash
sudo -u detector /opt/detector/venv/bin/python /opt/detector/gateway/servidor.py --configurar
sudo -u detector nano /opt/detector/gateway/segredos.py     # acrescente: TOKEN = "token do bot"
chmod 600 /opt/detector/gateway/segredos.py
systemctl restart detector-servidor
systemctl status detector-servidor
```

O primeiro comando pede a senha do painel e grava o hash dela, a chave de sessão e o `TOKEN_PONTE`. Anote o `TOKEN_PONTE`: ele vai para o computador da casa.

Abra `https://SEU_NOME` no navegador. Na primeira vez, o certificado pode levar até um minuto para sair. Deve aparecer a tela de login e, depois da senha, o painel com "Sem contato com a casa".

## 4. Ligar a ponte, no computador da casa

1. Em `gateway/segredos.py`, ponha o mesmo `TOKEN_PONTE` da VPS.
2. Em `gateway/settings.py`, troque `URL_SERVIDOR` para `https://SEU_NOME`.
3. Feche o `gateway.py`, se estiver aberto, e rode:

```powershell
python gateway\ponte.py
```

A ponte mostra `Servidor alcançado` e, ao achar a placa, `Placa conectada`. Ela se recusa a usar um servidor de fora sem `https://`.

## 5. Conferir

| Teste | Resultado esperado |
|---|---|
| Abrir o painel pelo celular, fora do Wi-Fi de casa | Login e, depois, "Tudo normal" com o último sinal |
| Provocar uma queda | Telegram com o alerta; painel com a queda; a hora é a de Brasília |
| Tocar em "Estou ciente" | LED8 aceso na placa em cerca de 1 s |
| Fechar a ponte por 3 min | Painel com "Sem contato com a casa"; Telegram com "sem contato com o computador da casa" |
| Abrir a ponte de novo | Aviso de que o sinal voltou |
| Tirar a internet da casa, provocar uma queda e devolver a internet | O alerta chega quando a internet volta, dizendo a hora em que aconteceu |
| Errar a senha 5 vezes pelo celular (dados móveis) | O celular fica bloqueado por 5 min; o computador de casa ainda entra |
| `reboot` na VPS | O serviço volta sozinho; a ponte mostra `Servidor fora do alcance` e depois `Servidor alcançado` |

## Dia a dia

```bash
journalctl -u detector-servidor -f          # o que o servidor mostra
systemctl restart detector-servidor         # reiniciar
```

Para atualizar o código, repita os passos 1 e 2: o instalador troca só o código e reinicia o serviço. O banco (`/opt/detector/gateway/quedas.db`), o cadastro (`dados/`), os logs e o `segredos.py` da VPS são preservados.

Cópia do histórico e do cadastro, da VPS para este computador:

```powershell
scp root@IP_DA_VPS:/opt/detector/gateway/quedas.db .\copia-quedas.db
```

## Cuidados

- O servidor guarda dados pessoais e de saúde (nome, contato, foto, quedas). Só cadastre uma pessoa real com o consentimento dela.
- Use uma senha longa no painel e não reaproveite a de outros serviços.
- Entre na VPS por chave SSH e desligue o login por senha, se o provedor permitir.
- Mantenha o sistema atualizado: `apt-get update && apt-get upgrade`.
