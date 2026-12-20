"""
Arquivo   : ponte.py
Descricao : Fica no computador da casa, perto da placa. Conecta por Bluetooth,
            le o terminal serial e repassa tudo ao servidor (servidor.py), que pode
            estar numa VPS. Nao decide nada sobre o alerta: so entrega, em ordem.

            Se a internet cair, os eventos da placa (quedas, cancelamentos,
            conexao) ficam guardados em ponte_fila.db e seguem quando ela voltar,
            com a hora em que aconteceram. As linhas de log sao so apoio: se o
            servidor ficar fora por muito tempo, as mais antigas se perdem.

Execucao  : python gateway/ponte.py              (servidor: URL_SERVIDOR, em settings.py)
            --servidor https://detector.exemplo.com.br        (outro servidor, so desta vez)
            --sem-serial / --porta COM5                       (como no gateway.py)
            Precisa do mesmo TOKEN_PONTE do servidor em segredos.py.
"""

import argparse
import asyncio
import collections
import json
import secrets
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from urllib.parse import urlsplit

import requests

import gateway
from gateway import LIMITE_SEM_SINAL_S, iniciar_terminal_placa, log, manter_conexao
from settings import URL_SERVIDOR

PASTA = Path(__file__).resolve().parent
INTERVALO_S = 1.0  # a ponte fala com o servidor a cada segundo, mesmo sem novidade
ESPERA_MAXIMA_S = 10  # teto entre tentativas com o servidor fora do ar
MAX_LINHAS_GUARDADAS = 2000


class FilaPonte:
    """
    Eventos da placa ainda nao entregues ao servidor, em SQLite: sobrevivem a um
    reinicio. Cada evento leva o numero da fila, que so cresce, e a fila tem uma
    `origem` sorteada na criacao: com os dois, o servidor reconhece um reenvio.
    """

    def __init__(self, caminho):
        self.caminho = caminho
        with self._conectar() as banco:
            # AUTOINCREMENT: o numero nunca e reaproveitado, nem com a fila vazia.
            banco.execute(
                "CREATE TABLE IF NOT EXISTS eventos (id INTEGER PRIMARY KEY AUTOINCREMENT, dados TEXT NOT NULL)"
            )
            banco.execute("CREATE TABLE IF NOT EXISTS config (chave TEXT PRIMARY KEY, valor TEXT NOT NULL)")
            banco.execute(
                "INSERT OR IGNORE INTO config (chave, valor) VALUES ('origem', ?)", (secrets.token_urlsafe(12),)
            )
            self.origem = banco.execute("SELECT valor FROM config WHERE chave = 'origem'").fetchone()[0]

    @contextmanager
    def _conectar(self):
        banco = sqlite3.connect(self.caminho, timeout=5)
        try:
            with banco:
                yield banco
        finally:
            banco.close()

    def adicionar(self, evento):
        with self._conectar() as banco:
            banco.execute("INSERT INTO eventos (dados) VALUES (?)", (json.dumps(evento),))

    def pendentes(self, limite=100):
        """Os eventos mais antigos primeiro: a ordem importa (queda antes do cancelamento)."""
        with self._conectar() as banco:
            linhas = banco.execute("SELECT id, dados FROM eventos ORDER BY id LIMIT ?", (limite,)).fetchall()
        return [(id_evento, json.loads(dados)) for id_evento, dados in linhas]

    def remover(self, ids):
        if ids:
            with self._conectar() as banco:
                banco.executemany("DELETE FROM eventos WHERE id = ?", [(i,) for i in ids])

    def tamanho(self):
        with self._conectar() as banco:
            return banco.execute("SELECT COUNT(*) FROM eventos").fetchone()[0]


class MonitorRemoto:
    """
    Faz o papel do Monitor para o laco BLE do gateway (manter_conexao): em vez de
    decidir, guarda cada evento para o servidor. O "ajuda a caminho" vem da
    resposta do servidor.
    """

    def __init__(self, fila, relogio=time.monotonic, parede=time.time):
        self.fila = fila
        self.relogio = relogio
        self.parede = parede  # hora do evento em segundos desde 1970: nao depende do fuso
        self.trava = threading.Lock()
        self.conectado = False
        self.ultimo_sinal = relogio()
        self.ajuda = False

    def receber_status(self, bruto):
        with self.trava:
            self.ultimo_sinal = self.relogio()
        self.fila.adicionar({"tipo": "status", "valor": int(bruto), "em": self.parede()})

    def receber_evento(self, evento):
        """Evento guardado pela placa (gateway.decodificar_evento): vai cru ao servidor."""
        with self.trava:
            self.ultimo_sinal = self.relogio()
        dados = [
            evento["numero"] & 0xFF,
            evento["numero"] >> 8,
            evento["tipo"],
            evento["detalhe"],
            evento["idade_s"] & 0xFF,
            (evento["idade_s"] >> 8) & 0xFF,
            (evento["idade_s"] >> 16) & 0xFF,
            gateway.EVENTO_IDADE_APROXIMADA if evento["aproximada"] else 0,
        ]
        self.fila.adicionar({"tipo": "evento", "bytes": dados, "em": self.parede()})

    def marcar_conexao(self, conectado):
        with self.trava:
            self.conectado = conectado
            if conectado:
                self.ultimo_sinal = self.relogio()
        self.fila.adicionar({"tipo": "conexao", "conectado": bool(conectado), "em": self.parede()})
        log("Placa conectada" if conectado else "Placa desconectada")

    def silencio_s(self):
        """Usado pelo laco BLE para forcar a reconexao de um link aberto, mas mudo."""
        with self.trava:
            return self.relogio() - self.ultimo_sinal

    def ajuda_a_caminho(self):
        return self.ajuda


class Mensageiro:
    """
    Thread que entrega ao servidor os eventos guardados e as linhas do log, a cada
    segundo. A resposta traz o "ajuda a caminho". Com o servidor fora, tenta de
    novo com espera crescente e avisa uma vez so, e outra quando ele voltar.
    """

    def __init__(self, fila, monitor, url, token, postar=requests.post, dormir=time.sleep, parede=time.time):
        self.fila = fila
        self.monitor = monitor
        self.url = url.rstrip("/") + "/api/ponte"
        self.token = token
        self.postar = postar
        self.dormir = dormir
        self.parede = parede  # a hora deste computador, mandada junto de cada lote
        self.linhas = collections.deque(maxlen=MAX_LINHAS_GUARDADAS)
        self.servidor_ok = None  # None: ainda nao tentou

    def guardar_linha(self, texto):
        """Ouvinte do log: tudo o que a ponte mostra tambem vai para o servidor."""
        self.linhas.append(texto if texto.startswith("placa › ") else f"ponte › {texto}")

    def entregar_uma_vez(self):
        """Uma rodada. Devolve True se o servidor recebeu."""
        eventos = self.fila.pendentes()
        linhas = list(self.linhas)
        try:
            resposta = self.postar(
                self.url,
                json={
                    "origem": self.fila.origem,
                    # Com a hora do envio, o servidor mede o atraso so com o relogio
                    # da ponte: um relogio da casa fora de acerto nao inventa atraso.
                    "agora": self.parede(),
                    "eventos": [{**dados, "id": id_evento} for id_evento, dados in eventos],
                    "linhas": linhas,
                },
                headers={"Authorization": f"Bearer {self.token}"},
                timeout=10,
            )
            if resposta.status_code == 401:
                self._mudou(False, "O servidor recusou a ponte: confira o TOKEN_PONTE nos dois segredos.py")
                return False
            resposta.raise_for_status()
            self.monitor.ajuda = bool(resposta.json().get("ajuda"))
        except (requests.RequestException, ValueError) as erro:
            self._mudou(False, f"Servidor fora do alcance ({type(erro).__name__}), guardando os eventos")
            return False
        self.fila.remover([id_evento for id_evento, _ in eventos])
        for _ in linhas:  # so tira as linhas que foram; as que chegaram no meio ficam
            self.linhas.popleft()
        self._mudou(True, "Servidor alcançado")
        return True

    def _mudou(self, ok, texto):
        if ok != self.servidor_ok:
            self.servidor_ok = ok
            pendentes = self.fila.tamanho()
            log(texto + (f" ({pendentes} eventos na fila)" if pendentes else ""))

    def rodar(self):
        espera = INTERVALO_S
        while True:
            espera = INTERVALO_S if self.entregar_uma_vez() else min(ESPERA_MAXIMA_S, espera * 2)
            self.dormir(espera)


def endereco_inseguro(url):
    """
    Devolve o motivo se o endereco do servidor nao serve, ou None. A ponte manda o
    TOKEN_PONTE em toda requisicao: por http, fora do proprio computador, ele e os
    eventos da pessoa passariam abertos pela internet.
    """
    partes = urlsplit(url)
    if partes.scheme not in ("http", "https") or not partes.hostname:
        return "o endereco precisa comecar com http:// ou https://"
    if partes.scheme == "http" and partes.hostname not in ("127.0.0.1", "localhost"):
        return "fora deste computador, o servidor precisa de https://"
    return None


def main():
    parser = argparse.ArgumentParser(description="Ponte entre a placa e o servidor do detector")
    parser.add_argument("--servidor", default=URL_SERVIDOR, help="endereco do servidor.py")
    parser.add_argument("--sem-serial", action="store_true", help="nao le o terminal da placa")
    parser.add_argument("--porta", help="porta serial da placa, como COM5")
    args = parser.parse_args()

    motivo = endereco_inseguro(args.servidor)
    if motivo:
        sys.exit(f"Servidor {args.servidor}: {motivo}")

    import segredos

    token = getattr(segredos, "TOKEN_PONTE", None)
    if not token:
        sys.exit("Falta o TOKEN_PONTE em segredos.py (gerado por servidor.py --configurar)")

    pasta_logs = PASTA / "logs"
    pasta_logs.mkdir(exist_ok=True)
    gateway.arquivo_log = pasta_logs / "ponte.log"

    fila = FilaPonte(PASTA / "ponte_fila.db")
    monitor = MonitorRemoto(fila)
    mensageiro = Mensageiro(fila, monitor, args.servidor, token)
    gateway.ouvintes_do_log.append(mensageiro.guardar_linha)
    threading.Thread(target=mensageiro.rodar, daemon=True).start()
    if not args.sem_serial:
        iniciar_terminal_placa(pasta_logs, args.porta)

    log(f"Ponte ligada ao servidor {args.servidor} · procurando a placa")
    try:
        asyncio.run(manter_conexao(monitor))
    except KeyboardInterrupt:
        log("Ponte encerrada")


if __name__ == "__main__":
    main()
