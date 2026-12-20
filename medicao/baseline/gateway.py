"""
Arquivo   : gateway.py
Descricao : Ponte entre a placa e os cuidadores. Recebe o FallStatus por BLE,
            registra as quedas em SQLite e avisa por dois canais: Telegram e um
            painel web local. Substitui o listen_fall.py, que era um teste de
            120 s, sem reconexao nem historico.

Execucao  : python gateway.py  ->  painel em http://127.0.0.1:5000
"""

import asyncio
import logging
import queue
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import requests
from bleak import BleakClient, BleakScanner
from flask import Flask, jsonify, send_file

from segredos import TOKEN
from settings import CHAT_IDS, FALL_UUID, LIMITE_SEM_SINAL_S, PORTA_PAINEL, TARGET_NAME

PASTA = Path(__file__).resolve().parent
TENTATIVAS_TELEGRAM = 3
NORMAL, POSSIVEL, ALTA = 0, 1, 2


def log(texto):
    """Imprime com milissegundos, para apoiar a medicao de latencia nos ensaios."""
    print(f"[{datetime.now().strftime('%H:%M:%S.%f')[:-3]}] {texto}", flush=True)


def agora_texto():
    """Retorna o instante atual, legivel, para o historico e as mensagens."""
    return datetime.now().strftime("%d/%m/%Y %H:%M:%S")


class Historico:
    """Guarda as quedas em SQLite, para o historico sobreviver a um reinicio."""

    def __init__(self, caminho):
        self.caminho = caminho
        with self._conectar() as banco:
            banco.execute(
                """CREATE TABLE IF NOT EXISTS quedas (
                       id INTEGER PRIMARY KEY,
                       inicio TEXT NOT NULL,
                       confianca INTEGER NOT NULL,
                       reconhecida_em TEXT,
                       telegram_ms INTEGER)"""
            )

    @contextmanager
    def _conectar(self):
        """Abre uma conexao curta: cada thread (BLE, Telegram, web) usa a sua."""
        banco = sqlite3.connect(self.caminho, timeout=5)
        banco.row_factory = sqlite3.Row
        try:
            with banco:  # confirma a transacao, mas nao fecha a conexao
                yield banco
        finally:
            banco.close()

    def abrir(self, confianca):
        """Registra uma queda nova e devolve o id dela."""
        with self._conectar() as banco:
            cursor = banco.execute(
                "INSERT INTO quedas (inicio, confianca) VALUES (?, ?)",
                (agora_texto(), confianca),
            )
            return cursor.lastrowid

    def elevar(self, id_queda, confianca):
        """Atualiza a confianca quando a imobilidade confirma a queda."""
        with self._conectar() as banco:
            banco.execute(
                "UPDATE quedas SET confianca = ? WHERE id = ?", (confianca, id_queda)
            )

    def reconhecer(self, id_queda):
        """Marca o instante em que a pessoa confirmou que esta bem."""
        with self._conectar() as banco:
            banco.execute(
                "UPDATE quedas SET reconhecida_em = ? WHERE id = ?",
                (agora_texto(), id_queda),
            )

    def registrar_envio(self, id_queda, milissegundos):
        """Guarda o tempo entre receber a notificacao e o Telegram aceitar o aviso."""
        with self._conectar() as banco:
            banco.execute(
                "UPDATE quedas SET telegram_ms = ? WHERE id = ?",
                (milissegundos, id_queda),
            )

    def recentes(self, limite=50):
        """Lista as quedas mais recentes para o painel."""
        with self._conectar() as banco:
            linhas = banco.execute(
                "SELECT * FROM quedas ORDER BY id DESC LIMIT ?", (limite,)
            ).fetchall()
        return [dict(linha) for linha in linhas]


class FilaTelegram:
    """
    Envia as mensagens em uma thread propria. A rede pode demorar ou falhar, e
    isso nao pode travar o laco BLE que recebe as notificacoes da placa.
    """

    def __init__(self, historico):
        self.historico = historico
        self.fila = queue.Queue()
        self.ultimo_envio_falhou = False
        threading.Thread(target=self._trabalhar, daemon=True).start()

    def enviar(self, texto, id_queda=None):
        """Enfileira uma mensagem; com id_queda, mede o tempo do envio."""
        self.fila.put((texto, id_queda, time.monotonic()))

    def _trabalhar(self):
        """Consome a fila, na ordem, entregando a todos os cuidadores."""
        while True:
            texto, id_queda, inicio = self.fila.get()
            entregas = [self._enviar_para(chat_id, texto) for chat_id in CHAT_IDS]
            self.ultimo_envio_falhou = not all(entregas)
            if id_queda is not None and any(entregas):
                milissegundos = int((time.monotonic() - inicio) * 1000)
                self.historico.registrar_envio(id_queda, milissegundos)
                log(f"Telegram aceitou o aviso em {milissegundos} ms")

    def _enviar_para(self, chat_id, texto):
        """
        Tenta entregar a um cuidador, com novas tentativas. No log entra so o
        tipo do erro: a mensagem da excecao traz a URL, que contem o token.
        """
        url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
        for tentativa in range(TENTATIVAS_TELEGRAM):
            try:
                resposta = requests.post(
                    url, data={"chat_id": chat_id, "text": texto}, timeout=10
                )
                resposta.raise_for_status()
                return True
            except requests.RequestException as erro:
                log(f"Falha no Telegram ({type(erro).__name__}), tentativa {tentativa + 1}")
                if tentativa + 1 < TENTATIVAS_TELEGRAM:
                    time.sleep(2 ** (tentativa + 1))
        return False


class Monitor:
    """
    Regras do gateway: decide o que cada notificacao significa e quando avisar.
    O heartbeat repete o mesmo status, entao so a MUDANCA de valor gera aviso.
    """

    def __init__(self, historico, avisar, relogio=time.monotonic):
        self.historico = historico
        self.avisar = avisar
        self.relogio = relogio
        self.trava = threading.Lock()
        self.status = NORMAL
        self.id_queda = None
        self.conectado = False
        self.sem_sinal = False
        self.ultimo_sinal = relogio()
        self.ultimo_sinal_texto = None

    def _registrar_sinal(self):
        """Anota um sinal de vida da placa e avisa se ela estava sumida."""
        self.ultimo_sinal = self.relogio()
        self.ultimo_sinal_texto = agora_texto()
        if self.sem_sinal:
            self.sem_sinal = False
            log("Sinal da placa restabelecido")
            self.avisar("O detector de quedas voltou a responder.")

    def receber_status(self, valor):
        """Trata uma notificacao do FallStatus (queda, cancelamento ou heartbeat)."""
        with self.trava:
            self._registrar_sinal()
            if valor not in (NORMAL, POSSIVEL, ALTA):
                log(f"Valor de FallStatus desconhecido, ignorado: {valor}")
                return
            log(f"FallStatus = {valor}")

            anterior = self.status
            if valor == NORMAL and anterior != NORMAL:
                self.historico.reconhecer(self.id_queda)
                self.status, self.id_queda = NORMAL, None
                self.avisar("Tudo bem: a pessoa confirmou no botão que está bem. Alerta cancelado.")
            elif anterior == NORMAL and valor != NORMAL:
                self.status = valor
                self.id_queda = self.historico.abrir(valor)
                if valor == ALTA:
                    texto = "ALERTA: queda detectada (alta confiança)! Verifique a pessoa monitorada."
                else:
                    texto = "AVISO: possível queda detectada. Verifique a pessoa monitorada."
                self.avisar(texto, self.id_queda)
            elif valor > anterior:
                self.status = valor
                self.historico.elevar(self.id_queda, valor)
                self.avisar("ALERTA: queda confirmada, a pessoa está imóvel desde o impacto. Verifique agora.")

    def marcar_conexao(self, conectado):
        """Atualiza a conexao BLE; conectar tambem prova que a placa esta viva."""
        with self.trava:
            self.conectado = conectado
            if conectado:
                self._registrar_sinal()
        log("Conectado a placa" if conectado else "Desconectado da placa")

    def silencio_s(self):
        """Segundos desde o ultimo sinal de vida da placa."""
        with self.trava:
            return self.relogio() - self.ultimo_sinal

    def verificar_sinal(self):
        """Avisa uma unica vez se a placa ficou muda alem do limite."""
        with self.trava:
            mudo = self.relogio() - self.ultimo_sinal > LIMITE_SEM_SINAL_S
            if mudo and not self.sem_sinal:
                self.sem_sinal = True
                log("Sem sinal da placa")
                self.avisar(
                    f"ATENÇÃO: sem sinal do detector há mais de {LIMITE_SEM_SINAL_S} s. "
                    "Quedas podem não estar sendo detectadas."
                )

    def retrato(self):
        """Resume o estado atual para o painel."""
        with self.trava:
            return {
                "status": self.status,
                "conectado": self.conectado,
                "sem_sinal": self.sem_sinal,
                "ultimo_sinal": self.ultimo_sinal_texto,
            }


def criar_painel(monitor, historico, fila):
    """Monta o servidor web local: a pagina e a API que ela consulta."""
    app = Flask(__name__)

    @app.get("/")
    def pagina():
        return send_file(PASTA / "painel.html")

    @app.get("/api/estado")
    def estado():
        return jsonify(
            **monitor.retrato(),
            telegram_falhou=fila.ultimo_envio_falhou,
            quedas=historico.recentes(),
        )

    return app


async def vigiar_sinal(monitor):
    """Confere o heartbeat mesmo sem conexao: placa sumida tambem e um alerta."""
    while True:
        monitor.verificar_sinal()
        await asyncio.sleep(5)


async def manter_conexao(monitor):
    """Procura, conecta e assina o FallStatus; se cair, recomeca para sempre."""
    laco = asyncio.get_running_loop()

    def ao_notificar(_caracteristica, dados: bytearray):
        if dados:
            monitor.receber_status(dados[0])

    while True:
        try:
            placa = await BleakScanner.find_device_by_name(TARGET_NAME, timeout=10.0)
            if placa is None:
                log(f"'{TARGET_NAME}' nao encontrada, procurando de novo...")
                continue

            caiu = asyncio.Event()
            async with BleakClient(
                placa, disconnected_callback=lambda _: laco.call_soon_threadsafe(caiu.set)
            ) as cliente:
                await cliente.start_notify(FALL_UUID, ao_notificar)
                monitor.marcar_conexao(True)
                # Conexao aberta e muda tambem conta como perda: forca reconectar.
                while not caiu.is_set() and monitor.silencio_s() <= LIMITE_SEM_SINAL_S:
                    try:
                        await asyncio.wait_for(caiu.wait(), timeout=5)
                    except asyncio.TimeoutError:
                        pass
        except Exception as erro:  # BLE falha de varios modos; o gateway nao pode parar
            log(f"Erro no BLE ({type(erro).__name__}): {erro}")

        if monitor.conectado:
            monitor.marcar_conexao(False)
        await asyncio.sleep(2)


async def rodar_ble(monitor):
    """Executa juntas a conexao com a placa e a vigilancia do sinal."""
    await asyncio.gather(manter_conexao(monitor), vigiar_sinal(monitor))


def main():
    """Liga tudo. O BLE fica na thread principal; o painel, em uma secundaria."""
    historico = Historico(PASTA / "quedas.db")
    fila = FilaTelegram(historico)
    monitor = Monitor(historico, fila.enviar)
    app = criar_painel(monitor, historico, fila)

    logging.getLogger("werkzeug").setLevel(logging.WARNING)  # sem log de cada consulta
    threading.Thread(
        target=lambda: app.run(host="127.0.0.1", port=PORTA_PAINEL, use_reloader=False),
        daemon=True,
    ).start()

    log(f"Painel em http://127.0.0.1:{PORTA_PAINEL} | procurando '{TARGET_NAME}'...")
    try:
        asyncio.run(rodar_ble(monitor))
    except KeyboardInterrupt:
        log("Gateway encerrado")


if __name__ == "__main__":
    main()
