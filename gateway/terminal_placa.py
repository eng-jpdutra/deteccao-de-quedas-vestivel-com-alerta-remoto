"""
Arquivo   : terminal_placa.py
Descricao : Le o terminal serial da placa (o printf do firmware, pela KitProg3) e
            faz o papel do Tera Term: mostra as linhas no terminal do gateway e
            grava todas, com data e hora, num log por sessao. O log tem o formato
            que o medicao/analisar_log.py aceita.

            So um programa abre a porta serial por vez: com o gateway lendo a
            placa, o Tera Term fica fechado, e vice-versa.
"""

import time
from datetime import datetime

import serial
from serial.tools import list_ports

VID_CYPRESS = 0x04B4  # a KitProg3 se apresenta como "KitProg3 USB-UART"
BAUD = 115200

# Linhas da instrumentacao que vao para o arquivo, mas nao para a tela: sao longas
# (blocos de 1000 valores) ou frequentes (200 por segundo no -Medicao 2).
SO_NO_ARQUIVO = ("[E1]", "[E2]", "[BRUTO]", "[FIM]", "[PILHA]", "[CLK]")


def achar_porta(portas=None):
    """Devolve a porta da KitProg3, ou None. `portas` substitui a lista real nos testes."""
    for porta in list_ports.comports() if portas is None else portas:
        if porta.vid == VID_CYPRESS or "KitProg" in (porta.description or ""):
            return porta.device
    return None


def separar_linhas(pendente, pedaco):
    """
    Junta o que chegou ao resto da leitura anterior e devolve (linhas completas,
    resto). A placa termina as linhas com \\n ou \\r\\n.
    """
    partes = (pendente + pedaco).split(b"\n")
    return partes[:-1], partes[-1]


def limpar(bruto):
    """
    Decodifica uma linha e diz se ela vai para a tela. O lixo do reset vira
    caracteres de substituicao; ele vai para o arquivo, mas nao para a tela.
    """
    texto = bruto.decode("utf-8", errors="replace").replace("\r", "")
    texto = "".join(c for c in texto if c.isprintable() or c == "\t").rstrip()
    lixo = texto.count("�") > len(texto) // 4
    mostrar = bool(texto.strip()) and not lixo and not texto.lstrip().startswith(SO_NO_ARQUIVO)
    return texto, mostrar


def ouvir(caminho_log, log, porta_fixa=None, dormir=time.sleep):
    """
    Laco da thread: abre a porta, le as linhas e reabre se ela cair (placa
    regravada ou cabo tirado). Avisa uma vez a cada mudanca, sem repetir a cada
    tentativa.
    """
    avisado = None
    while True:
        porta = porta_fixa or achar_porta()
        if porta is None:
            if avisado != "sem porta":
                log("Terminal da placa: KitProg3 não encontrada, tentando de novo")
                avisado = "sem porta"
            dormir(3)
            continue
        try:
            with serial.Serial(porta, BAUD, timeout=0.5) as conexao:
                log(f"Terminal da placa na {porta}, gravando em {caminho_log.name}")
                avisado = None
                pendente = b""
                while True:
                    linhas, pendente = separar_linhas(pendente, conexao.read(512))
                    for bruto in linhas:
                        texto, mostrar = limpar(bruto)
                        if not texto:
                            continue
                        with open(caminho_log, "a", encoding="utf-8") as arquivo:
                            agora = datetime.now().strftime("%d/%m/%Y %H:%M:%S.%f")[:-3]
                            arquivo.write(f"[{agora}] {texto}\n")
                        if mostrar:
                            log(f"placa › {texto}")
        except (serial.SerialException, OSError) as erro:
            if avisado != porta:
                log(
                    f"Terminal da placa: {porta} indisponível ({type(erro).__name__}). "
                    "Se o Tera Term estiver aberto nela, feche-o"
                )
                avisado = porta
            dormir(3)
