"""
Arquivo   : servidor.py
Descricao : O gateway sem o Bluetooth, para rodar numa VPS (ou no notebook, para
            testar). Recebe da ponte da casa (ponte.py) o que a placa mandou e
            cuida do resto: regras do alerta, historico, Telegram, painel com login
            e cadastro da pessoa monitorada.

            A VPS nao tem Bluetooth, entao a placa sempre fala com algo perto dela
            (a ponte). Em troca, o servidor vigia a casa de fora: se o computador da
            casa desligar ou perder a internet, os cuidadores sao avisados, coisa que
            o gateway no notebook nao consegue fazer sobre si mesmo.

Execucao  : python gateway/servidor.py --configurar     (uma vez: senha e chaves)
            python gateway/servidor.py                  (painel em http://127.0.0.1:8000)
            --sem-telegram   so registra as mensagens no log (demonstracao)
            --porta 8000     --host 127.0.0.1 (na VPS, atras do Caddy com HTTPS)
            --https          cookie de sessao so por HTTPS (ligar na VPS)
            --atras-de-proxy o endereco de quem acessa vem do proxy da propria
                             maquina (ligar na VPS, atras do Caddy)

            O passo a passo da VPS esta em implantacao/README.md.

            Nao rode junto com o gateway.py: os dois usariam o mesmo bot do Telegram
            e o mesmo banco.
"""

import argparse
import getpass
import secrets
import sys
import threading
import time
from pathlib import Path

from werkzeug.security import generate_password_hash

# O gateway.py so e importado dentro de main(), depois do --configurar: ele le o
# segredos.py ao ser importado, e numa VPS nova esse arquivo ainda nao existe. E o
# --configurar que o cria.

PASTA = Path(__file__).resolve().parent
ARQUIVO_SEGREDOS = PASTA / "segredos.py"


def configurar():
    """
    Cria, no segredos.py, o que o servidor precisa: o hash da senha do painel, a
    chave que assina o cookie de sessao e o token que a ponte usa. A senha e
    digitada aqui e so o hash fica gravado.
    """
    # Numa VPS nova o arquivo ainda nao existe; o TOKEN do bot entra depois, a mao.
    texto = ARQUIVO_SEGREDOS.read_text(encoding="utf-8") if ARQUIVO_SEGREDOS.exists() else ""
    novos = []
    senha = getpass.getpass("Senha do painel (minimo 8 caracteres): ")
    if len(senha) < 8 or senha != getpass.getpass("Repita a senha: "):
        sys.exit("Senha curta ou diferente na repeticao. Nada foi gravado.")
    texto = _sem_variavel(texto, "SENHA_PAINEL_HASH")
    novos.append(f'SENHA_PAINEL_HASH = "{generate_password_hash(senha)}"')
    if "CHAVE_SESSAO" not in texto:
        novos.append(f'CHAVE_SESSAO = "{secrets.token_hex(32)}"')
    if "TOKEN_PONTE" not in texto:
        novos.append(f'TOKEN_PONTE = "{secrets.token_urlsafe(32)}"')
    texto = texto.rstrip("\n") + "\n\n# Servidor e ponte (servidor.py --configurar)\n" + "\n".join(novos) + "\n"
    ARQUIVO_SEGREDOS.write_text(texto, encoding="utf-8", newline="\n")
    print("Gravado em gateway/segredos.py. Na VPS, copie para la o mesmo TOKEN_PONTE.")


def _sem_variavel(texto, nome):
    """Tira uma atribuicao antiga, para a nova senha substituir a anterior."""
    return "\n".join(linha for linha in texto.splitlines() if not linha.startswith(f"{nome} ="))


def vigiar(monitor):
    """Confere o silencio da casa e os lembretes a cada 5 s (como o gateway local)."""
    while True:
        monitor.verificar_sinal()
        monitor.verificar_lembretes()
        monitor.verificar_eventos_atrasados()
        time.sleep(5)


def opcoes_do_servidor_web(host, porta, atras_de_proxy):
    """
    Opcoes do waitress. Atras de um proxy (o Caddy, na VPS), toda requisicao chega
    de 127.0.0.1: sem confiar no cabecalho X-Forwarded-For, o bloqueio de login por
    endereco contaria todo mundo como um so, e cinco senhas erradas de um estranho
    trancariam o painel para todos. So o proxy da propria maquina e aceito como
    fonte desse cabecalho; vindo de outro lugar, ele e descartado.
    """
    opcoes = {"host": host, "port": porta, "threads": 8, "ident": "detector"}
    if atras_de_proxy:
        opcoes.update(
            trusted_proxy="127.0.0.1",
            trusted_proxy_headers={"x-forwarded-for", "x-forwarded-proto", "x-forwarded-host"},
            clear_untrusted_proxy_headers=True,
        )
    return opcoes


def main():
    parser = argparse.ArgumentParser(description="Servidor do detector de quedas (para a VPS)")
    parser.add_argument("--configurar", action="store_true", help="define a senha e cria as chaves")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--porta", type=int, default=8000)
    parser.add_argument("--sem-telegram", action="store_true", help="nao manda mensagens, so registra")
    parser.add_argument("--https", action="store_true", help="cookie de sessao so por HTTPS")
    parser.add_argument(
        "--atras-de-proxy", action="store_true", help="confia no X-Forwarded-For do proxy desta maquina (Caddy)"
    )
    args = parser.parse_args()

    if args.configurar:
        configurar()
        return

    if not ARQUIVO_SEGREDOS.exists():
        sys.exit("Falta configurar: rode  python gateway/servidor.py --configurar")

    import gateway
    import segredos
    from cuidadores import Cuidadores
    from gateway import (
        FilaTelegram,
        Historico,
        criar_monitor,
        criar_painel,
        log,
        ouvir_reconhecimentos,
        trazer_foto_do_telegram,
    )
    from pessoa import Pessoa
    from settings import CHAT_IDS

    senha_hash = getattr(segredos, "SENHA_PAINEL_HASH", None)
    chave = getattr(segredos, "CHAVE_SESSAO", None)
    token_ponte = getattr(segredos, "TOKEN_PONTE", None)
    if not (senha_hash and chave and token_ponte):
        sys.exit("Falta configurar: rode  python gateway/servidor.py --configurar")
    if not gateway.TOKEN and not args.sem_telegram:
        sys.exit("Falta o TOKEN do bot do Telegram em gateway/segredos.py (ou use --sem-telegram)")

    pasta_logs = PASTA / "logs"
    pasta_logs.mkdir(exist_ok=True)
    gateway.arquivo_log = pasta_logs / "servidor.log"

    historico = Historico(PASTA / "quedas.db")
    cuidadores = Cuidadores(PASTA / "dados", CHAT_IDS)
    fila = FilaTelegram(historico, ativo=not args.sem_telegram, destinos=cuidadores.chat_ids)
    pessoa = Pessoa(PASTA / "dados")
    monitor = criar_monitor(historico, fila, pessoa, cuidadores)
    monitor.usar_ponte()
    app = criar_painel(
        monitor,
        historico,
        fila,
        pessoa,
        senha_hash,
        chave,
        token_ponte,
        args.https,
        cuidadores=cuidadores,
        foto_do_telegram=None if args.sem_telegram else trazer_foto_do_telegram,
    )

    if not args.sem_telegram:
        threading.Thread(target=ouvir_reconhecimentos, args=(monitor,), daemon=True).start()
    threading.Thread(target=vigiar, args=(monitor,), daemon=True).start()

    from waitress import serve

    log(
        f"Servidor em http://{args.host}:{args.porta} · esperando a ponte"
        + (" · Telegram desligado (demonstração)" if args.sem_telegram else "")
        + (" | atras de proxy" if args.atras_de_proxy else "")
    )
    if args.host not in ("127.0.0.1", "localhost") and not args.atras_de_proxy:
        log("ATENÇÃO: servidor exposto direto na rede, sem HTTPS. Na VPS, use o Caddy (implantacao/README.md)")
    try:
        serve(app, **opcoes_do_servidor_web(args.host, args.porta, args.atras_de_proxy))
    except KeyboardInterrupt:
        log("Servidor encerrado")


if __name__ == "__main__":
    main()
