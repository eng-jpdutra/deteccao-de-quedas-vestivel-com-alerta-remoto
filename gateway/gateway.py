"""
Arquivo   : gateway.py
Descricao : Ponte entre a placa e os cuidadores. Recebe o FallStatus por BLE,
            registra as quedas em SQLite e avisa por dois canais: Telegram e um
            painel web local. Mostra tambem o terminal serial da placa, no lugar
            do Tera Term (ver terminal_placa.py).

Execucao  : python gateway/gateway.py  ->  painel em http://127.0.0.1:5000
            --sem-serial   deixa a porta serial para o Tera Term
            --so-serial    so o terminal da placa, sem BLE nem Telegram (a placa
                           fica sem gateway, anunciando; usado nas medicoes)
            --porta COM5   porta serial fixa; sem ela, acha a KitProg3 sozinho
            Logs em gateway/logs: gateway.log e um placa_<data>.log por sessao.
"""

import argparse
import asyncio
import collections
import hmac
import io
import json
import logging
import math
import queue
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import requests
from bleak import BleakClient, BleakScanner
from flask import Flask, Response, jsonify, redirect, request, send_file, session
from werkzeug.security import check_password_hash

try:  # QR code do bot no painel; sem a biblioteca, o painel so mostra o link
    import segno
except ImportError:
    segno = None

import segredos
import terminal_placa
from cuidadores import Cuidadores
from pessoa import Pessoa

# O token do bot so e preciso onde o Telegram roda (gateway.py ou servidor.py): a
# ponte da casa nao precisa dele, e um segredo a menos naquele computador.
TOKEN = getattr(segredos, "TOKEN", None)
# Opcionais no notebook, obrigatorios no servidor (ver servidor.py --configurar).
SENHA_PAINEL_HASH = getattr(segredos, "SENHA_PAINEL_HASH", None)
CHAVE_SESSAO = getattr(segredos, "CHAVE_SESSAO", None)
from settings import (
    ALERT_LEVEL_UUID,
    CHAT_IDS,
    ESCALONAMENTO_S,
    EVENTOS_UUID,
    FALL_UUID,
    LIMITE_SEM_SINAL_S,
    MAX_LEMBRETES,
    NOMES_DA_PLACA,
    PORTA_PAINEL,
)

PASTA = Path(__file__).resolve().parent
ESPERA_MAXIMA_S = 60  # teto do intervalo entre tentativas de envio ao Telegram
LIMITE_PONTE_S = 20  # a ponte fala a cada 1 s; 20 s mudo = casa sem contato
ATRASO_RELEVANTE_S = 60  # evento da ponte que chega depois disto: a mensagem diz quando foi
# Niveis do alerta, nos bits 0 e 1 do FallStatus (firmware/src/comum.h). SOCORRO e o
# pedido de ajuda da propria pessoa, que segurou o botao da placa por 3 s.
NORMAL, POSSIVEL, ALTA, SOCORRO = 0, 1, 2, 3
NIVEL = 0x03
# Bit do FallStatus: o detector esta parado ha muito tempo (1 h no firmware). Ou foi
# esquecido fora do corpo, e nao protege ninguem, ou a pessoa esta imovel.
SEM_MOVIMENTO = 0x20
# Bit do FallStatus: o sensor de movimento da placa nao responde. Sem ele, uma
# placa que nao detecta mais nada pareceria saudavel: conectada e sem alertas.
FALHA_SENSOR = 0x40
# Bit do FallStatus: o ultimo alerta foi cancelado no botao da placa. Sem ele, um 0
# depois de um alerta significa que a placa reiniciou e perdeu o alerta.
CANCELADO = 0x80
# Eventos que a placa guarda ate o gateway confirmar (caracteristica Eventos,
# firmware/src/registro_eventos.h): 8 bytes, os mesmos tipos do firmware. Servem
# para o que acontece com a placa SEM conexao: o FallStatus so diz o estado atual,
# e uma queda cancelada antes de o gateway voltar passaria em branco.
EVENTO_BYTES = 8
EVENTO_IDADE_APROXIMADA = 0x01
# Evento com esta idade aconteceu com a placa sem conexao. Conectada, a placa
# entrega em ate uns 5 s (o evento espera a janela de analise de 4 s); sem o
# gateway, a idade e o tempo fora. Era 60 s: na bancada de 21/11/2026, uma queda
# cancelada 40 s antes de o gateway voltar ficou fora do resumo.
ATRASO_EVENTO_S = 15
# O "detector foi ligado" comum chega com uns 12 a 15 s (o tempo de conectar) a
# cada vez que a placa liga: so entra no resumo se for bem mais velho que isso.
ATRASO_LIGADO_S = 60
RESUMO_ESPERA_S = 3  # espera a placa terminar de mandar os guardados antes de resumir
FOLGA_REPETIDO_S = 30  # mesmo evento da placa: a mesma hora, com esta folga (registrar_evento_placa)
REPETE_LOG_S = 60  # o mesmo FallStatus repetido vai ao gateway.log uma vez por isto
# Nome de cada nivel do FallStatus, para o log.
NOME_DO_NIVEL = {0: "normal", 1: "possível queda", 2: "queda", 3: "pedido de socorro"}
MAX_MENSAGENS = 1000  # tamanho da conversa guardada para o painel
LIMITE_TEXTO_CONVERSA = 2000
# Falhas seguidas da escuta do Telegram so vao ao log depois disto: um tropeco de
# rede, que a escuta resolve sozinha em 5 s, nao precisa aparecer.
TOLERANCIA_FALHA_ESCUTA_S = 60


# Copia do log em arquivo, ligada so pelo main(): os testes nao escrevem nele.
arquivo_log = None
_trava_log = threading.Lock()  # o BLE, o Telegram e o terminal da placa escrevem juntos
# Ultimas linhas do log, numeradas, para o painel mostrar sem reler o arquivo.
LINHAS_NO_PAINEL = 300
_ultimas_linhas = collections.deque(maxlen=LINHAS_NO_PAINEL)
_numero_linha = 0
# Funcoes chamadas com cada texto do log; a ponte usa para repassar ao servidor.
ouvintes_do_log = []


def log(texto, so_no_arquivo=False):
    """
    Imprime com milissegundos, para apoiar a medicao de latencia nos ensaios. Com o
    gateway rodando, grava tambem em gateway.log, com a data, para conferir depois.
    Guarda as ultimas linhas para o painel. Com so_no_arquivo, vai so para o
    gateway.log: e o caso do estado repetido do heartbeat, que so poluiria a tela.
    """
    global _numero_linha
    agora = datetime.now()
    linha = f"[{agora.strftime('%H:%M:%S.%f')[:-3]}] {texto}"
    with _trava_log:
        if so_no_arquivo:
            if arquivo_log is not None:
                try:
                    with open(arquivo_log, "a", encoding="utf-8") as arquivo:
                        arquivo.write(f"[{agora.strftime('%d/%m/%Y %H:%M:%S.%f')[:-3]}] {texto}\n")
                except OSError:
                    pass
            return
        try:
            print(linha, flush=True)
        except UnicodeEncodeError:
            # Saida redirecionada no Windows (cp1252) e um nome com emoji, por exemplo:
            # o log nunca pode derrubar quem chamou, que pode ser o envio de um alerta.
            print(linha.encode("ascii", "replace").decode("ascii"), flush=True)
        except OSError:
            pass  # sem console (servico): o arquivo e o painel continuam
        _numero_linha += 1
        _ultimas_linhas.append((_numero_linha, linha))
        if arquivo_log is not None:
            try:
                with open(arquivo_log, "a", encoding="utf-8") as arquivo:
                    arquivo.write(f"[{agora.strftime('%d/%m/%Y %H:%M:%S.%f')[:-3]}] {texto}\n")
            except OSError:
                pass  # o log em arquivo e so apoio: nunca derruba o gateway
        for ouvinte in ouvintes_do_log:
            try:
                ouvinte(texto)
            except Exception:  # um ouvinte com defeito nao para o log
                pass


def linhas_desde(numero):
    """Devolve as linhas guardadas depois da linha `numero`, e o numero da ultima."""
    with _trava_log:
        novas = [texto for n, texto in _ultimas_linhas if n > numero]
        return novas, _numero_linha


def agora_texto():
    """Retorna o instante atual, legivel, para o historico e as mensagens."""
    return datetime.now().strftime("%d/%m/%Y %H:%M:%S")


def decodificar_evento(dados):
    """
    Le um evento da caracteristica Eventos (formato em firmware/src/registro_eventos.h).
    Devolve um dicionario, ou None para o que nao for um evento (o firmware antigo
    tinha ali a caracteristica Vitals, de 2 bytes).
    """
    if len(dados) != EVENTO_BYTES:
        return None
    tipo = dados[2]
    if tipo not in range(1, 8):
        return None
    return {
        "numero": dados[0] | (dados[1] << 8),
        "tipo": tipo,
        "detalhe": dados[3],
        "idade_s": dados[4] | (dados[5] << 8) | (dados[6] << 16),
        "aproximada": bool(dados[7] & EVENTO_IDADE_APROXIMADA),
    }


def texto_evento(evento):
    """O que o evento significa, em portugues, para o log e para os cuidadores."""
    tipo, detalhe = evento["tipo"], evento["detalhe"]
    if tipo == 1:
        return {1: "possível queda", 2: "queda (alta confiança)", 3: "pedido de socorro no botão"}.get(
            detalhe, "alerta"
        )
    if tipo == 7:
        return "o detector reiniciou pelo watchdog (tinha travado)" if detalhe else "o detector foi ligado ou reiniciado"
    return {
        2: "alerta cancelado no botão (a pessoa disse que está bem)",
        3: "o sensor de movimento parou de responder",
        4: "o sensor de movimento voltou a responder",
        5: "o detector ficou parado por mais de 1 hora",
        6: "o detector voltou a se mexer",
    }[tipo]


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
                       telegram_ms INTEGER,
                       ciente_em TEXT,
                       ciente_por TEXT,
                       reinicio_em TEXT,
                       arquivada_em TEXT)"""
            )
            colunas = {linha["name"] for linha in banco.execute("PRAGMA table_info(quedas)")}
            # banco de versao anterior; ciente_chat diz QUAL cuidador apertou "Estou ciente"
            for coluna in ("ciente_em", "ciente_por", "reinicio_em", "arquivada_em", "ciente_chat"):
                if coluna not in colunas:
                    banco.execute(f"ALTER TABLE quedas ADD COLUMN {coluna} TEXT")
            # Ultimo evento tratado de cada ponte (ver criar_painel, rota /api/ponte).
            banco.execute(
                "CREATE TABLE IF NOT EXISTS ponte_entregas (origem TEXT PRIMARY KEY, ultimo_id INTEGER NOT NULL)"
            )
            # A conversa do bot, para a aba "Conversa" do painel: o que ele mandou
            # (tipo "bot"), o que os cuidadores escreveram ("cuidador") e os toques
            # no "Estou ciente" ("toque"). A API de bots nao devolve historico: o que
            # nao for guardado aqui, na hora, nao da para recuperar depois.
            banco.execute(
                """CREATE TABLE IF NOT EXISTS mensagens (
                       id INTEGER PRIMARY KEY,
                       em TEXT NOT NULL,
                       tipo TEXT NOT NULL,
                       texto TEXT NOT NULL,
                       foto INTEGER NOT NULL DEFAULT 0,
                       id_queda INTEGER,
                       chat_id TEXT,
                       nome TEXT)"""
            )
            # O resultado de cada mensagem do bot para cada cuidador: "enviando"
            # (inclusive enquanto insiste sem internet), "enviado" (o Telegram
            # aceitou) ou "falhou" (recusada, com o motivo).
            banco.execute(
                """CREATE TABLE IF NOT EXISTS entregas (
                       id_mensagem INTEGER NOT NULL,
                       chat_id TEXT NOT NULL,
                       estado TEXT NOT NULL,
                       motivo TEXT,
                       em TEXT,
                       PRIMARY KEY (id_mensagem, chat_id))"""
            )
            # Eventos que a placa guardou e mandou (ver decodificar_evento).
            # aconteceu_ts, em segundos desde 1970, serve para descartar repetidos.
            banco.execute(
                """CREATE TABLE IF NOT EXISTS eventos_placa (
                       id INTEGER PRIMARY KEY,
                       numero INTEGER NOT NULL,
                       tipo INTEGER NOT NULL,
                       detalhe INTEGER NOT NULL,
                       aconteceu_em TEXT NOT NULL,
                       aconteceu_ts REAL NOT NULL,
                       idade_s INTEGER NOT NULL,
                       aproximada INTEGER NOT NULL,
                       recebido_em TEXT NOT NULL)"""
            )
        self._trava_versao = threading.Lock()
        self.versao_conversa = 0  # muda a cada novidade na conversa: o painel so busca de novo nesse caso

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

    def abrir(self, confianca, inicio=None):
        """Registra uma queda nova e devolve o id dela. `inicio` padrao: agora."""
        with self._conectar() as banco:
            cursor = banco.execute(
                "INSERT INTO quedas (inicio, confianca) VALUES (?, ?)",
                (inicio or agora_texto(), confianca),
            )
            return cursor.lastrowid

    def elevar(self, id_queda, confianca):
        """Atualiza a confianca quando a imobilidade confirma a queda."""
        with self._conectar() as banco:
            banco.execute(
                "UPDATE quedas SET confianca = ? WHERE id = ?", (confianca, id_queda)
            )

    def reconhecer(self, id_queda, quando=None):
        """Marca o instante em que a pessoa confirmou que esta bem. `quando` padrao: agora."""
        with self._conectar() as banco:
            banco.execute(
                "UPDATE quedas SET reconhecida_em = ? WHERE id = ?",
                (quando or agora_texto(), id_queda),
            )

    def registrar_reinicio(self, id_queda, quando=None):
        """Marca que a queda se encerrou porque a placa reiniciou, e nao pelo botao."""
        with self._conectar() as banco:
            banco.execute(
                "UPDATE quedas SET reinicio_em = ? WHERE id = ?",
                (quando or agora_texto(), id_queda),
            )

    def registrar_evento_placa(self, evento, aconteceu_ts):
        """
        Guarda um evento da placa. Devolve False se ele ja estava guardado: a placa
        manda de novo um evento cuja confirmacao se perdeu. O numero sozinho nao
        basta, porque recomeca do 1 quando a placa fica sem energia ou e reiniciada
        pelo botao; o mesmo numero, tipo e detalhe com a mesma hora e o mesmo evento.
        A folga e curta (FOLGA_REPETIDO_S): a idade vem do relogio da propria placa e,
        mesmo com um reinicio no meio, erra por poucos segundos. Com 2 min, um
        reinicio da placa 73 s depois do anterior foi tomado por repetido na bancada
        de 21/11/2026, e sumiu.
        """
        with self._conectar() as banco:
            repetido = banco.execute(
                "SELECT 1 FROM eventos_placa WHERE numero = ? AND tipo = ? AND detalhe = ? "
                "AND ABS(aconteceu_ts - ?) <= ?",
                (evento["numero"], evento["tipo"], evento["detalhe"], aconteceu_ts, FOLGA_REPETIDO_S),
            ).fetchone()
            if repetido:
                return False
            banco.execute(
                "INSERT INTO eventos_placa (numero, tipo, detalhe, aconteceu_em, aconteceu_ts, idade_s, "
                "aproximada, recebido_em) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    evento["numero"],
                    evento["tipo"],
                    evento["detalhe"],
                    datetime.fromtimestamp(aconteceu_ts).strftime("%d/%m/%Y %H:%M:%S"),
                    aconteceu_ts,
                    evento["idade_s"],
                    int(evento["aproximada"]),
                    agora_texto(),
                ),
            )
        return True

    def ultimo_evento_ponte(self, origem):
        """O numero do ultimo evento ja tratado desta ponte, ou 0."""
        with self._conectar() as banco:
            linha = banco.execute("SELECT ultimo_id FROM ponte_entregas WHERE origem = ?", (origem,)).fetchone()
        return linha["ultimo_id"] if linha else 0

    def registrar_evento_ponte(self, origem, numero):
        """Anota que o evento `numero` desta ponte ja foi tratado."""
        with self._conectar() as banco:
            banco.execute(
                "INSERT INTO ponte_entregas (origem, ultimo_id) VALUES (?, ?) "
                "ON CONFLICT(origem) DO UPDATE SET ultimo_id = excluded.ultimo_id",
                (origem, numero),
            )

    def registrar_ciencia(self, id_queda, nome, chat_id=None):
        """Registra qual cuidador confirmou ter visto o alerta (nome e chat), e quando."""
        with self._conectar() as banco:
            banco.execute(
                "UPDATE quedas SET ciente_em = ?, ciente_por = ?, ciente_chat = ? WHERE id = ?",
                (agora_texto(), nome, None if chat_id is None else str(chat_id), id_queda),
            )

    def _nova_versao(self):
        with self._trava_versao:
            self.versao_conversa += 1

    def registrar_mensagem(self, tipo, texto, foto=False, id_queda=None, chat_id=None, nome=None):
        """
        Guarda uma mensagem da conversa e devolve o id dela. Fica so com as
        MAX_MENSAGENS mais recentes: a conversa e para consulta, o que importa para
        as medicoes ja esta na tabela de quedas.
        """
        with self._conectar() as banco:
            cursor = banco.execute(
                "INSERT INTO mensagens (em, tipo, texto, foto, id_queda, chat_id, nome) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (agora_texto(), tipo, str(texto)[:LIMITE_TEXTO_CONVERSA], int(bool(foto)), id_queda,
                 None if chat_id is None else str(chat_id), nome),
            )
            id_mensagem = cursor.lastrowid
            corte = id_mensagem - MAX_MENSAGENS
            if corte > 0 and id_mensagem % 50 == 0:  # poda de vez em quando, nao a cada mensagem
                banco.execute("DELETE FROM entregas WHERE id_mensagem <= ?", (corte,))
                banco.execute("DELETE FROM mensagens WHERE id <= ?", (corte,))
        self._nova_versao()
        return id_mensagem

    def corrigir_mensagem(self, id_mensagem, texto):
        """Troca o texto de uma mensagem ja guardada (o toque que nao foi aceito)."""
        with self._conectar() as banco:
            banco.execute("UPDATE mensagens SET texto = ? WHERE id = ?", (str(texto)[:LIMITE_TEXTO_CONVERSA], id_mensagem))
        self._nova_versao()

    def marcar_entrega(self, id_mensagem, chat_id, estado, motivo=None):
        """Anota o resultado de uma mensagem do bot para um cuidador."""
        with self._conectar() as banco:
            banco.execute(
                "INSERT INTO entregas (id_mensagem, chat_id, estado, motivo, em) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(id_mensagem, chat_id) DO UPDATE SET estado = excluded.estado, "
                "motivo = excluded.motivo, em = excluded.em",
                (id_mensagem, str(chat_id), estado, motivo, agora_texto()),
            )
        self._nova_versao()

    def conversa(self, limite=200):
        """As mensagens mais recentes, da mais antiga para a mais nova, cada uma com as entregas."""
        with self._conectar() as banco:
            linhas = banco.execute(
                "SELECT * FROM (SELECT * FROM mensagens ORDER BY id DESC LIMIT ?) ORDER BY id", (limite,)
            ).fetchall()
            mensagens = [dict(linha) for linha in linhas]
            if mensagens:
                entregas = banco.execute(
                    "SELECT id_mensagem, chat_id, estado, motivo FROM entregas WHERE id_mensagem >= ?",
                    (mensagens[0]["id"],),
                ).fetchall()
            else:
                entregas = []
        por_mensagem = collections.defaultdict(list)
        for entrega in entregas:
            por_mensagem[entrega["id_mensagem"]].append(
                {"chat_id": entrega["chat_id"], "estado": entrega["estado"], "motivo": entrega["motivo"]}
            )
        for mensagem in mensagens:
            mensagem["foto"] = bool(mensagem["foto"])
            mensagem["entregas"] = por_mensagem.get(mensagem["id"], [])
        return mensagens

    def entregas_das_quedas(self, ids):
        """
        Para cada queda, o resultado dos avisos com o botao dela, por cuidador:
        "enviado" se algum chegou ao Telegram, senao "enviando" se ainda insiste,
        senao "falhou", com o motivo da ultima recusa.
        """
        if not ids:
            return {}
        marcas = ",".join("?" * len(ids))
        with self._conectar() as banco:
            linhas = banco.execute(
                f"SELECT m.id_queda, e.chat_id, e.estado, e.motivo FROM entregas e "
                f"JOIN mensagens m ON m.id = e.id_mensagem "
                f"WHERE m.tipo = 'bot' AND m.id_queda IN ({marcas}) ORDER BY e.id_mensagem",
                list(ids),
            ).fetchall()
        prioridade = {"enviado": 3, "enviando": 2, "falhou": 1}
        resultado = collections.defaultdict(dict)
        for linha in linhas:
            atual = resultado[linha["id_queda"]].get(linha["chat_id"])
            if atual is None or prioridade.get(linha["estado"], 0) >= prioridade.get(atual["estado"], 0):
                resultado[linha["id_queda"]][linha["chat_id"]] = {"estado": linha["estado"], "motivo": linha["motivo"]}
        return dict(resultado)

    def registrar_envio(self, id_queda, milissegundos):
        """Guarda o tempo entre receber a notificacao e o Telegram aceitar o aviso."""
        with self._conectar() as banco:
            banco.execute(
                "UPDATE quedas SET telegram_ms = ? WHERE id = ?",
                (milissegundos, id_queda),
            )

    def ultima_aberta(self):
        """
        Devolve a queda mais recente se ela ainda estiver aberta, ou None. So a mais
        recente conta: uma queda aberta mais antiga ficou de uma versao do gateway
        que nao retomava alertas, e a placa so guarda um alerta por vez.
        """
        with self._conectar() as banco:
            linha = banco.execute("SELECT * FROM quedas ORDER BY id DESC LIMIT 1").fetchone()
        if linha is None or linha["reconhecida_em"] or linha["reinicio_em"]:
            return None
        return dict(linha)

    def recentes(self, limite=50):
        """
        Lista as quedas mais recentes para o painel, sem as arquivadas, cada uma
        com o resultado do aviso para cada cuidador (ver entregas_das_quedas).
        """
        with self._conectar() as banco:
            linhas = banco.execute(
                "SELECT * FROM quedas WHERE arquivada_em IS NULL ORDER BY id DESC LIMIT ?", (limite,)
            ).fetchall()
        quedas = [dict(linha) for linha in linhas]
        entregas = self.entregas_das_quedas([queda["id"] for queda in quedas])
        for queda in quedas:
            queda["entregas"] = entregas.get(queda["id"], {})
        return quedas

    def arquivar(self):
        """
        Tira as quedas do painel sem apaga-las: os dados continuam no banco, para
        as medicoes. Apagar faria os numeros recomecarem, e um botao "Estou ciente"
        antigo no Telegram poderia confirmar uma queda nova de mesmo numero.
        Devolve quantas quedas foram arquivadas.
        """
        with self._conectar() as banco:
            cursor = banco.execute(
                "UPDATE quedas SET arquivada_em = ? WHERE arquivada_em IS NULL", (agora_texto(),)
            )
            return cursor.rowcount


# Recusas do Telegram que tem a ver com um cuidador so, em palavras do painel.
MOTIVOS_TELEGRAM = (
    ("bot was blocked", "bloqueou o bot"),
    ("chat not found", "o chat não existe mais ou nunca falou com o bot"),
    ("user is deactivated", "conta do Telegram desativada"),
    ("can't initiate conversation", "ainda não iniciou a conversa com o bot"),
    ("bot was kicked", "o bot foi tirado do grupo"),
)


def motivo_legivel(codigo_http, descricao):
    """Traduz a recusa do Telegram para o painel; o que nao for conhecido vai como veio."""
    for trecho, texto in MOTIVOS_TELEGRAM:
        if trecho in descricao:
            return texto
    if codigo_http == 401:
        return "token do bot recusado"
    return f"recusada pelo Telegram (HTTP {codigo_http}: {descricao[:120]})"


class FalhasSeguidas:
    """
    Junta as falhas seguidas de uma tarefa que tenta de novo sozinha, como a escuta
    do Telegram. A escuta usa long polling: a conexao fica aberta ate 25 s esperando
    um toque, e a rede de casa derruba uma conexao dessas de vez em quando. Ela
    tenta de novo em 5 s e volta sozinha. Antes, cada tropeco ia ao log como
    "Falha ao escutar o Telegram", e o log parecia ter um problema que nao havia.
    Agora so vai ao log uma sequencia de falhas que dure `tolerancia_s`, e a volta.
    """

    def __init__(self, tolerancia_s=TOLERANCIA_FALHA_ESCUTA_S, relogio=time.monotonic):
        self.tolerancia_s = tolerancia_s
        self.relogio = relogio
        self.desde = None  # inicio da sequencia de falhas atual
        self.avisado = False

    def falhou(self, tipo):
        """Conta uma falha; devolve o texto para o log, ou None se ainda nao e o caso."""
        if self.desde is None:
            self.desde = self.relogio()
        if self.avisado or self.relogio() - self.desde < self.tolerancia_s:
            return None
        self.avisado = True
        return (
            f"Sem contato com o Telegram há {duracao_legivel(self.relogio() - self.desde)} ({tipo}); "
            "a escuta continua tentando"
        )

    def funcionou(self):
        """Fecha a sequencia; devolve o texto da volta se a falha chegou ao log."""
        texto = None
        if self.avisado:
            texto = f"Telegram voltou a responder depois de {duracao_legivel(self.relogio() - self.desde)}"
        self.desde, self.avisado = None, False
        return texto


def duracao_legivel(segundos):
    """'45 s', '3 min' ou '1 h 05 min', para o log."""
    segundos = int(segundos)
    if segundos < 60:
        return f"{segundos} s"
    if segundos < 3600:
        return f"{segundos // 60} min"
    return f"{segundos // 3600} h {segundos % 3600 // 60:02d} min"


class FilaTelegram:
    """
    Envia as mensagens em uma thread propria. A rede pode demorar ou falhar, e
    isso nao pode travar o laco BLE que recebe as notificacoes da placa.
    """

    def __init__(self, historico, postar=requests.post, dormir=time.sleep, ativo=True, destinos=None):
        self.historico = historico
        # Quem recebe, lido a cada mensagem: um cuidador aceito no painel recebe ja o
        # proximo aviso. Sem o cadastro (testes), vale o CHAT_IDS do settings.py.
        self.destinos = destinos if destinos is not None else (lambda: CHAT_IDS)
        self.postar = postar  # substituiveis nos testes, que nao usam a rede
        self.dormir = dormir
        self.ativo = ativo  # False: so registra no log (demonstracao sem mandar nada)
        self.fila = queue.Queue()
        self.ultimo_envio_falhou = False
        self.ultimo_motivo = None  # por que o Telegram recusou a ultima mensagem recusada
        # Para o painel separar os dois problemas: sem internet (o envio insiste ate
        # conseguir) e um cuidador que recusa (bloqueou o bot, por exemplo).
        self.insistindo = False
        self.recusas = {}  # chat_id -> motivo, dos que recusaram a ultima mensagem
        threading.Thread(target=self._trabalhar, daemon=True).start()

    def situacao(self):
        """
        O que o painel mostra do Telegram: se o envio esta insistindo (sem internet,
        ou o Telegram sem responder) e quais cuidadores recusaram a ultima mensagem,
        com o motivo. Um cuidador que bloqueou o bot nao e o Telegram fora do ar.
        """
        return {
            "insistindo": self.insistindo,
            "recusas": [{"chat_id": chat, "motivo": motivo} for chat, motivo in self.recusas.items()],
        }

    def enviar(self, texto, id_botao=None, medir_envio=False, foto=None, para=None, teclado=None):
        """
        Enfileira uma mensagem. Com id_botao, ela leva o botao "Estou ciente" daquela
        queda; com medir_envio, registra o tempo de envio no historico; com foto (um
        caminho), vai como foto com o texto de legenda; com para (um chat_id), vai so
        para esse chat, como as boas-vindas de um cuidador novo, e tira o botao de
        compartilhar o telefone, a nao ser que teclado diga outro.
        """
        self.fila.put((texto, id_botao, medir_envio, time.monotonic(), foto, para, teclado))

    def _trabalhar(self):
        """
        Consome a fila, na ordem, entregando a todos os cuidadores. Um erro inesperado
        numa mensagem (banco travado, por exemplo) e registrado e a fila segue: se esta
        thread morresse, nenhum alerta sairia mais, e nada avisaria.
        """
        while True:
            mensagem = self.fila.get()
            try:
                self._tratar(*mensagem)
            except Exception as erro:
                self.ultimo_envio_falhou = True
                log(f"Telegram: erro inesperado ({type(erro).__name__}), seguindo com a fila")

    def _tratar(self, texto, id_botao, medir_envio, inicio, foto, para=None, teclado=None):
        """
        Entrega uma mensagem enfileirada a cada cuidador e anota, na conversa do
        painel, o resultado de cada um: assim o painel mostra que o aviso chegou a
        um e falhou para outro. A mensagem para um chat so (para) nao mexe no estado
        do Telegram que o painel mostra: a despedida de quem saiu nao e um alerta.
        """
        if not self.ativo:
            log(f"Telegram desligado (demonstração), não enviado: {texto}")
            return
        chats = [str(para)] if para is not None else [str(chat) for chat in self.destinos()]
        if teclado is None and para is not None:
            teclado = SEM_TECLADO  # boas-vindas e despedida: some o botao de compartilhar
        id_mensagem = self._anotar(lambda: self.historico.registrar_mensagem("bot", texto, foto is not None, id_botao))
        for chat_id in chats:
            self._marcar(id_mensagem, chat_id, "enviando")
        entregas = []
        for chat_id in chats:
            entregue = self._enviar_para(chat_id, texto, id_botao, foto, teclado)
            entregas.append(entregue)
            if para is None and entregue:
                self.recusas.pop(chat_id, None)
            elif para is None:
                self.recusas[chat_id] = self.ultimo_motivo
            self._marcar(id_mensagem, chat_id, "enviado" if entregue else "falhou",
                         None if entregue else self.ultimo_motivo)
        if para is not None:
            return
        self.ultimo_envio_falhou = not all(entregas)
        if medir_envio and any(entregas):
            milissegundos = int((time.monotonic() - inicio) * 1000)
            log(f"Telegram: aviso entregue em {milissegundos} ms")
            self.historico.registrar_envio(id_botao, milissegundos)

    @staticmethod
    def _anotar(registrar):
        """
        Roda um registro da conversa sem deixar que um erro nele (banco travado, por
        exemplo) impeça o envio: a conversa e so para consulta, o alerta nao espera.
        """
        try:
            return registrar()
        except Exception as erro:
            log(f"Não deu para registrar a conversa ({type(erro).__name__}); o envio continua")
            return None

    def _marcar(self, id_mensagem, chat_id, estado, motivo=None):
        """Anota o resultado para um cuidador, se a mensagem foi registrada."""
        if id_mensagem is not None:
            self._anotar(lambda: self.historico.marcar_entrega(id_mensagem, chat_id, estado, motivo))

    def _enviar_para(self, chat_id, texto, id_botao, foto=None, teclado=None):
        """
        Entrega a um cuidador, insistindo ate conseguir: um alerta de queda nao pode
        se perder porque a internet do notebook caiu por alguns minutos. A fila
        espera, entao a ordem das mensagens se mantem. So desiste quando o Telegram
        recusa a mensagem (token ou chat invalidos), pois repetir nao resolve. No log
        entra so o tipo do erro: a mensagem da excecao traz a URL, que contem o token.
        """
        dados = {"chat_id": chat_id}
        if foto is not None and Path(foto).exists():
            url = f"https://api.telegram.org/bot{TOKEN}/sendPhoto"
            dados["caption"] = texto[:1024]  # limite da legenda no Telegram
        else:
            url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
            dados["text"] = texto
            foto = None
        if id_botao is not None:
            dados["reply_markup"] = json.dumps(
                {"inline_keyboard": [[{"text": "Estou ciente", "callback_data": f"ciente:{id_botao}"}]]}
            )
        elif teclado is not None:
            dados["reply_markup"] = teclado
        tentativa = 0
        while True:
            tentativa += 1
            espera = min(ESPERA_MAXIMA_S, 2**tentativa)
            try:
                if foto is None:
                    resposta = self.postar(url, data=dados, timeout=10)
                else:
                    arquivos = {"photo": (Path(foto).name, Path(foto).read_bytes())}
                    resposta = self.postar(url, data=dados, files=arquivos, timeout=30)
                if resposta.status_code == 429:  # limite de envio do Telegram
                    self.insistindo = True
                    espera = self._espera_pedida(resposta, espera)
                    log(f"Telegram pediu para esperar {espera} s (limite de envio)")
                elif 400 <= resposta.status_code < 500:
                    motivo = self._motivo(resposta)
                    log(
                        f"Telegram recusou a mensagem (HTTP {resposta.status_code}: {motivo})"
                    )
                    self.ultimo_motivo = motivo_legivel(resposta.status_code, motivo)
                    self.insistindo = False
                    return False
                else:
                    resposta.raise_for_status()
                    self.insistindo = False
                    return True
            except (requests.RequestException, OSError) as erro:  # OSError: foto apagada no meio
                log(f"Telegram sem resposta ({type(erro).__name__}), tentativa {tentativa}")
                if isinstance(erro, OSError) and not isinstance(erro, requests.RequestException):
                    foto = None  # manda so o texto na proxima tentativa
                    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
                    dados["text"] = dados.pop("caption", texto)
            self.ultimo_envio_falhou = True  # o painel mostra enquanto insiste
            self.insistindo = True
            self.dormir(espera)

    @staticmethod
    def _motivo(resposta):
        """A descricao do erro que o Telegram devolve (nunca traz o token)."""
        try:
            return str(resposta.json()["description"])[:200]
        except (ValueError, KeyError, TypeError, AttributeError):
            return "sem descricao"

    @staticmethod
    def _espera_pedida(resposta, padrao):
        """Le o retry_after que o Telegram manda junto do erro 429."""
        try:
            return int(resposta.json()["parameters"]["retry_after"])
        except (ValueError, KeyError, TypeError):
            return padrao


class Monitor:
    """
    Regras do gateway: decide o que cada notificacao significa e quando avisar.
    O heartbeat repete o mesmo status, entao so a MUDANCA de valor gera aviso.
    """

    def __init__(
        self, historico, avisar, relogio=time.monotonic, pessoa=None, avisar_foto=None, cuidadores=None, parede=time.time
    ):
        self.historico = historico
        self.avisar = avisar
        self.relogio = relogio
        self.parede = parede  # hora de verdade, para a hora dos eventos da placa
        self._atrasados = []  # eventos que aconteceram sem conexao, a resumir
        self._ultimo_atrasado = 0.0
        self.pessoa = pessoa  # cadastro da pessoa monitorada (pessoa.py), opcional
        self.cuidadores = cuidadores  # nome e foto de cada cuidador (cuidadores.py), opcional
        self.avisar_foto = avisar_foto  # envia a foto da pessoa, com uma legenda
        self.contato_ponte = None  # so no servidor: ultimo contato da ponte da casa
        self.usuario_bot = None  # o @ do bot, para o painel mostrar como pedir os alertas
        self.trava = threading.Lock()
        self.status = NORMAL
        self.id_queda = None
        self.conectado = False
        self.sem_sinal = False
        self.falha_sensor = False
        self.sem_movimento = False
        self._ultimo_bruto = None  # ultimo FallStatus escrito no log, e quando
        self._ultimo_log = 0.0
        self.ultimo_sinal = relogio()
        self.ultimo_sinal_texto = None
        self.ciente_por = None
        self.ultimo_aviso = 0.0
        self.lembretes = 0
        self.retomada = None
        self._retomar_queda_aberta()

    def _retomar_queda_aberta(self):
        """
        Se o gateway fechou com uma queda aberta, retoma essa queda em vez de
        esquece-la. Sem isto, a queda ficava aberta para sempre no historico, e a
        mesma queda da placa virava um registro novo. A primeira leitura da placa
        decide o que aconteceu enquanto o gateway estava fechado (ver receber_status).
        """
        aberta = self.historico.ultima_aberta()
        if aberta is None:
            return
        self.status = aberta["confianca"]
        self.id_queda = aberta["id"]
        self.ciente_por = aberta["ciente_por"]
        self.ultimo_aviso = self.relogio()
        self.retomada = aberta
        log(f"A queda {self.id_queda} ficou aberta quando o gateway fechou; esperando a placa")

    def _abrir_alerta(self, valor, inicio=None):
        """
        Comeca uma queda nova: registra e prepara os lembretes. O banco vem antes do
        estado: se gravar falhar, o status nao muda, e a repeticao do mesmo valor
        (heartbeat, ou a ponte reenviando) ainda abre o alerta e avisa.
        """
        self.id_queda = self.historico.abrir(valor, inicio)
        self.status = valor
        self.ciente_por = None
        self.ultimo_aviso = self.relogio()
        self.lembretes = 0

    def _registrar_sinal(self):
        """Anota um sinal de vida da placa e avisa se ela estava sumida."""
        self.ultimo_sinal = self.relogio()
        self.ultimo_sinal_texto = agora_texto()
        if self.sem_sinal:
            self.sem_sinal = False
            log("A placa voltou a dar sinal")
            self.avisar("O detector de quedas voltou a responder.")

    def receber_status(self, bruto, instante=None, atraso_s=0.0):
        """
        Trata uma notificacao do FallStatus (queda, socorro, cancelamento ou
        heartbeat). O byte traz o nivel, a marca CANCELADO, que separa o botao de um
        reinicio, e as marcas FALHA_SENSOR e SEM_MOVIMENTO. Um byte com bits
        desconhecidos e descartado inteiro: lido pela metade, ele poderia virar um
        "nivel 0" e fechar um alerta aberto. Por isso, um bit novo no firmware exige
        este gateway atualizado ANTES. `instante` e a hora em que a ponte recebeu
        o valor, e `atraso_s`, quanto tempo ele levou para chegar (internet fora): o
        instante vira a hora da queda no historico, e um atraso grande e dito nas
        mensagens.
        """
        with self.trava:
            self._registrar_sinal()
            if bruto & ~(NIVEL | SEM_MOVIMENTO | FALHA_SENSOR | CANCELADO):
                log(f"Estado desconhecido vindo da placa ({bruto}), ignorado")
                return
            valor, cancelado, falha = bruto & NIVEL, bool(bruto & CANCELADO), bool(bruto & FALHA_SENSOR)
            parado = bool(bruto & SEM_MOVIMENTO)
            # Com alerta aberto, a placa repete o status a cada 5 s: a tela so mostra
            # o que mudou; o mesmo valor vai ao gateway.log uma vez por minuto.
            mudou = bruto != self._ultimo_bruto
            if mudou or self.relogio() - self._ultimo_log >= REPETE_LOG_S:
                self._ultimo_bruto, self._ultimo_log = bruto, self.relogio()
                log(
                    f"Estado: {NOME_DO_NIVEL.get(valor, valor)}"
                    + (" · cancelado no botão" if cancelado else "")
                    + (" · SENSOR NÃO RESPONDE" if falha else "")
                    + (" · parado há muito tempo" if parado else ""),
                    so_no_arquivo=not mudou,
                )
            nota = self._nota_de_atraso(instante, atraso_s)
            self._conferir_sensor(falha)
            self._conferir_movimento(parado, nota, falha)

            if self.retomada is not None:
                self._conferir_retomada(valor)
            anterior = self.status
            if valor == NORMAL and anterior != NORMAL:
                self._encerrar_alerta(cancelado, instante, nota)
            elif anterior == NORMAL and valor != NORMAL:
                self._abrir_alerta(valor, instante)
                self.avisar(self._texto_alerta(valor) + nota, self.id_queda, medir_envio=True)
                self._mandar_foto()
            elif valor > anterior:
                self.historico.elevar(self.id_queda, valor)
                self.status = valor
                if valor == SOCORRO:
                    texto = f"SOCORRO: {self._quem()} pediu ajuda no botão do detector, depois da queda. Verifique agora."
                else:
                    texto = f"ALERTA: queda confirmada, {self._quem()} está imóvel desde o impacto. Verifique agora."
                self.avisar(texto + nota, None if self.ciente_por else self.id_queda)

    def _conferir_sensor(self, falha):
        """
        Avisa quando o sensor de movimento da placa para de responder, e quando
        volta. A placa segue conectada e mandando heartbeat: sem este aviso, ninguem
        saberia que as quedas deixaram de ser detectadas.
        """
        if falha == self.falha_sensor:
            return
        self.falha_sensor = falha
        if falha:
            log("O sensor de movimento da placa não responde")
            self.avisar(
                "ATENÇÃO: o detector está ligado, mas o sensor de movimento não responde. "
                "Quedas NÃO estão sendo detectadas. O botão de socorro continua funcionando. "
                "Verifique o aparelho."
            )
        else:
            log("O sensor de movimento voltou a responder")
            self.avisar("O sensor de movimento do detector voltou a funcionar. Quedas voltaram a ser detectadas.")

    def receber_evento(self, evento, atraso_s=0.0):
        """
        Trata um evento guardado pela placa (ver decodificar_evento). Todos vao para o
        banco e para o log. Os que esperaram na placa mais de ATRASO_EVENTO_S
        (ATRASO_LIGADO_S para o "foi ligado" comum) aconteceram sem conexao com o gateway: esses sao juntados num resumo para os
        cuidadores (verificar_eventos_atrasados), porque o FallStatus que chega na
        reconexao so mostra o estado de agora. `atraso_s` e o tempo que a ponte
        levou para entregar o evento ao servidor (internet fora).
        """
        with self.trava:
            self._registrar_sinal()
            aconteceu_ts = self.parede() - atraso_s - evento["idade_s"]
            if not self.historico.registrar_evento_placa(evento, aconteceu_ts):
                return  # repetido: a confirmacao anterior se perdeu
            quando = datetime.fromtimestamp(aconteceu_ts).strftime("%d/%m %H:%M")
            log(
                f"Evento {evento['numero']} da placa: {texto_evento(evento)} ({quando}"
                + (", hora aproximada)" if evento["aproximada"] else ")")
            )
            ligado = evento["tipo"] == 7 and not evento["detalhe"]  # liga comum, sem watchdog
            if evento["idade_s"] >= (ATRASO_LIGADO_S if ligado else ATRASO_EVENTO_S):
                self._atrasados.append((aconteceu_ts, evento))
                self._ultimo_atrasado = self.relogio()

    def verificar_eventos_atrasados(self):
        """
        Manda aos cuidadores, numa mensagem so, o que a placa registrou enquanto
        estava sem conexao. Espera RESUMO_ESPERA_S sem eventos novos, para a placa
        terminar de mandar os guardados.
        """
        with self.trava:
            if not self._atrasados or self.relogio() - self._ultimo_atrasado < RESUMO_ESPERA_S:
                return
            atrasados, self._atrasados = sorted(self._atrasados, key=lambda par: par[0]), []
        linhas = [
            f"• {datetime.fromtimestamp(ts).strftime('%d/%m %H:%M')}: {texto_evento(evento)}"
            for ts, evento in atrasados
        ]
        texto = "Enquanto o detector estava sem contato com o gateway, ele registrou:\n" + "\n".join(linhas)
        if any(evento["aproximada"] for _, evento in atrasados):
            texto += "\n(Horários aproximados: o detector reiniciou nesse meio-tempo.)"
        quantos = "1 evento" if len(atrasados) == 1 else f"{len(atrasados)} eventos"
        log(f"Resumo de {quantos} de quando a placa estava sem conexão enviado aos cuidadores")
        self.avisar(texto)

    def _conferir_movimento(self, parado, nota="", falha=False):
        """
        Avisa quando o detector fica parado por muito tempo, e quando volta a se
        mexer. Um detector esquecido na mesa continua conectado e sem alertas, e
        portanto parece proteger a pessoa; e quem esta imovel ha uma hora tambem
        merece uma checagem. Com o sensor em falha, a placa apaga a marca porque nao
        tem mais leitura, e nao porque o detector se mexeu: o aviso da falha ja vai
        aos cuidadores, e "voltou a se mexer" seria falso.
        """
        if parado == self.sem_movimento:
            return
        self.sem_movimento = parado
        if parado:
            log("O detector está parado há mais de 1 hora")
            self.avisar(
                "ATENÇÃO: o detector está parado há mais de 1 hora. Ele pode ter ficado "
                f"fora do corpo, ou {self._quem()} pode estar imóvel. Verifique." + nota
            )
        elif falha:
            log("Sem o sensor, a placa parou de contar o tempo parado")
        else:
            log("O detector voltou a se mexer")
            self.avisar("O detector voltou a se mexer." + nota)

    @staticmethod
    def _nota_de_atraso(instante, atraso_s):
        """
        Frase para o fim da mensagem quando o evento chega muito depois de acontecer:
        sem ela, um "Tudo bem" que atrasou 10 min parece ter acabado de acontecer.
        """
        if not instante or atraso_s < ATRASO_RELEVANTE_S:
            return ""
        minutos = max(1, round(atraso_s / 60))
        return (
            f"\n(Aconteceu em {instante}, há {minutos} min: o aviso atrasou porque "
            "o computador da casa ficou sem internet.)"
        )

    def _quem(self):
        """O nome cadastrado, ou "a pessoa monitorada"."""
        nome = self.pessoa.nome() if self.pessoa else None
        return nome or "a pessoa monitorada"

    def _texto_alerta(self, valor):
        """Texto do primeiro aviso de um alerta, com o contato de emergencia, se houver."""
        if valor == SOCORRO:
            texto = f"SOCORRO: {self._quem()} pediu ajuda no botão do detector. Verifique agora."
        elif valor == ALTA:
            texto = f"ALERTA: queda detectada (alta confiança)! Verifique {self._quem()}."
        else:
            texto = f"AVISO: possível queda detectada. Verifique {self._quem()}."
        contato = self.pessoa.dados()["contato"] if self.pessoa else ""
        return f"{texto}\nContato de emergência: {contato}" if contato else texto

    def _mandar_foto(self):
        """
        Manda a foto da pessoa logo depois do primeiro aviso, e nao junto: o envio da
        foto demora mais, e o aviso em texto nao pode esperar por ele.
        """
        if self.avisar_foto is not None and self.pessoa is not None and self.pessoa.foto():
            self.avisar_foto(f"Foto de {self._quem()}, para quem for ajudar.")

    def _encerrar_alerta(self, cancelado, quando=None, nota=""):
        """
        Fecha a queda aberta, pelo botao ou porque a placa reiniciou. `quando` e a
        hora real do fim, se o evento chegou atrasado; `nota` explica o atraso.
        """
        if cancelado:
            self.historico.reconhecer(self.id_queda, quando)
            texto = "Tudo bem: a pessoa confirmou no botão que está bem. Alerta cancelado."
        else:
            # A placa so volta a 0 sem a marca se reiniciou: o alerta se perdeu.
            self.historico.registrar_reinicio(self.id_queda, quando)
            log(f"A placa reiniciou com a queda {self.id_queda} em aberto")
            texto = (
                "ATENÇÃO: o detector reiniciou e perdeu o alerta de queda em aberto. "
                f"A pessoa NÃO cancelou o alerta. Verifique {self._quem()}."
            )
        self.status, self.id_queda, self.ciente_por = NORMAL, None, None
        self.avisar(texto + nota)

    def _conferir_retomada(self, valor):
        """
        Primeira leitura depois de retomar uma queda. Um 0 segue o caminho normal
        (botao ou reinicio, pela marca). O mesmo nivel, ou maior, e a mesma queda.
        Um nivel menor, mas nao 0, so acontece se a placa reiniciou e ja detectou
        outra queda: a antiga fecha como reinicio, e a nova abre em seguida.
        """
        aberta, self.retomada = self.retomada, None
        if valor == NORMAL:
            return
        if valor < self.status:
            self._encerrar_alerta(cancelado=False)
            return
        log(f"A placa confirmou a queda {self.id_queda}, ainda em aberto")
        if aberta["telegram_ms"] is None:
            # O aviso ficou na fila quando o gateway fechou: os cuidadores podem nao
            # ter recebido nada. Repete, com o botao "Estou ciente".
            self.avisar(self._texto_alerta(self.status), self.id_queda, medir_envio=True)

    def reconhecer_cuidador(self, id_queda, nome, chat_id=None):
        """
        Trata o botao "Estou ciente". Como o Telegram nao informa leitura, este toque e
        a unica prova de que alguem viu o alerta. Devolve o texto mostrado a quem tocou.
        O chat_id diz qual cuidador foi, para o painel marcar o rosto certo.
        """
        with self.trava:
            if id_queda != self.id_queda:
                return "Este alerta já foi encerrado."
            if self.ciente_por:
                return f"{self.ciente_por} já confirmou este alerta."
            self.ciente_por = nome
            self.historico.registrar_ciencia(id_queda, nome, chat_id)
            log(f"Cuidador ciente da queda {id_queda}")
            if self.conectado:
                self.avisar(f"{nome} está ciente do alerta. O detector vai mostrar que a ajuda está a caminho.")
            else:
                self.avisar(f"{nome} está ciente do alerta.")
            return "Confirmado. Obrigado."

    def limpar_historico(self):
        """
        Arquiva as quedas do painel (ver Historico.arquivar). Recusa com um alerta
        aberto, que precisa continuar a vista. Devolve quantas sairam, ou None.
        """
        with self.trava:
            if self.status != NORMAL:
                return None
            quantas = self.historico.arquivar()
        log(f"Histórico limpo pelo painel: {quantas} quedas arquivadas")
        return quantas

    def ajuda_a_caminho(self):
        """Diz se a placa deve mostrar que um cuidador confirmou o alerta aberto."""
        with self.trava:
            return self.status != NORMAL and self.ciente_por is not None

    def verificar_lembretes(self):
        """Lembra os cuidadores enquanto um alerta seguir ativo e sem resposta."""
        with self.trava:
            if self.status == NORMAL or self.ciente_por or self.lembretes >= MAX_LEMBRETES:
                return
            if self.relogio() - self.ultimo_aviso >= ESCALONAMENTO_S:
                self.ultimo_aviso = self.relogio()
                self.lembretes += 1
                log(f"Lembrete {self.lembretes} da queda {self.id_queda} enviado")
                self.avisar(
                    f"LEMBRETE {self.lembretes}/{MAX_LEMBRETES}: "
                    + ("pedido de socorro" if self.status == SOCORRO else "alerta de queda")
                    + " sem resposta. A pessoa não cancelou e nenhum cuidador confirmou.",
                    self.id_queda,
                )

    def marcar_conexao(self, conectado):
        """
        Atualiza a conexao BLE. Conectar NAO conta como sinal de vida: a pilha
        Bluetooth da placa aceita a conexao mesmo com a tarefa de queda parada. So o
        FallStatus prova que ela esta viva, e a placa o envia logo que o gateway
        assina a caracteristica. Antes, uma placa muda era reconectada a cada 150 s,
        cada conexao zerava a contagem, e os avisos de "sem sinal" e "voltou" se
        alternavam sem fim.
        """
        with self.trava:
            self.conectado = conectado
        log("Placa conectada" if conectado else "Placa desconectada")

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
                if self._ponte_online() is False:
                    # No servidor, o silencio pode ser da casa inteira, e nao so da placa.
                    log("Sem sinal da placa nem do computador da casa")
                    self.avisar(
                        f"ATENÇÃO: sem contato com o computador da casa há mais de {LIMITE_SEM_SINAL_S} s "
                        "(desligado ou sem internet). Quedas podem não estar sendo detectadas."
                    )
                else:
                    log("Sem sinal da placa")
                    self.avisar(
                        f"ATENÇÃO: sem sinal do detector há mais de {LIMITE_SEM_SINAL_S} s. "
                        "Quedas podem não estar sendo detectadas."
                    )

    def usar_ponte(self):
        """
        Modo servidor: a placa fala com uma ponte na casa, que repassa tudo pela
        internet. A partir daqui, o silencio da ponte tambem e acompanhado.
        """
        with self.trava:
            self.contato_ponte = self.relogio()

    def registrar_contato_ponte(self):
        """A ponte deu noticia (ela manda algo a cada segundo, mesmo sem novidade)."""
        with self.trava:
            self.contato_ponte = self.relogio()

    def _ponte_online(self):
        """None no modo local (sem ponte); senao, se a ponte falou ha pouco."""
        if self.contato_ponte is None:
            return None
        return self.relogio() - self.contato_ponte <= LIMITE_PONTE_S

    def retrato(self):
        """Resume o estado atual para o painel."""
        with self.trava:
            return {
                "status": self.status,
                "conectado": self.conectado,
                "sem_sinal": self.sem_sinal,
                "falha_sensor": self.falha_sensor,
                "sem_movimento": self.sem_movimento,
                "ultimo_sinal": self.ultimo_sinal_texto,
                "ciente_por": self.ciente_por,
                "ponte_online": self._ponte_online(),
            }


# Botao que o Telegram mostra no lugar do teclado: ao toque, manda o contato da
# propria pessoa. E o unico jeito de um bot saber o telefone de alguem.
BOTAO_TELEFONE = "Compartilhar meu telefone"
TECLADO_TELEFONE = json.dumps(
    {"keyboard": [[{"text": BOTAO_TELEFONE, "request_contact": True}]], "resize_keyboard": True,
     "one_time_keyboard": True}
)
SEM_TECLADO = json.dumps({"remove_keyboard": True})


def ouvir_reconhecimentos(monitor):
    """
    Escuta o Telegram em thread propria: os toques no botao "Estou ciente" e o que
    os cuidadores escrevem ao bot (vai para a aba "Conversa" do painel). Aceita
    apenas os chats cadastrados: qualquer pessoa pode achar um bot, e nem toda pode
    encerrar lembretes. A mensagem de quem ainda nao e cuidador vira um pedido, que
    o painel aceita ou recusa (tratar_pedido). Quedas de rede curtas nao vao ao log
    (ver FalhasSeguidas).
    """
    base = f"https://api.telegram.org/bot{TOKEN}"
    deslocamento = None
    falhas = FalhasSeguidas()
    while True:
        try:
            if monitor.usuario_bot is None:
                eu = requests.get(f"{base}/getMe", timeout=10)
                eu.raise_for_status()
                monitor.usuario_bot = str(eu.json()["result"].get("username") or "")
            resposta = requests.get(
                f"{base}/getUpdates",
                params={
                    "timeout": 25,
                    "offset": deslocamento,
                    "allowed_updates": json.dumps(["callback_query", "message"]),
                },
                timeout=35,
            )
            resposta.raise_for_status()
            atualizacoes = resposta.json()["result"]
            texto = falhas.funcionou()
            if texto:
                log(texto)
            for atualizacao in atualizacoes:
                deslocamento = atualizacao["update_id"] + 1
                consulta = atualizacao.get("callback_query")
                if consulta:
                    texto = tratar_toque(monitor, consulta)
                    requests.post(
                        f"{base}/answerCallbackQuery",
                        data={"callback_query_id": consulta["id"], "text": texto},
                        timeout=10,
                    )
                elif isinstance(atualizacao.get("message"), dict):
                    mensagem = atualizacao["message"]
                    texto, teclado = tratar_contato(monitor, mensagem), SEM_TECLADO
                    if texto is None and not tratar_mensagem(monitor, mensagem):
                        texto, teclado = tratar_pedido(monitor, mensagem), TECLADO_TELEFONE
                    if texto:
                        requests.post(
                            f"{base}/sendMessage",
                            data={"chat_id": mensagem["chat"]["id"], "text": texto, "reply_markup": teclado},
                            timeout=10,
                        )
        except Exception as erro:  # rede, resposta estranha ou banco: a escuta nao pode morrer
            texto = falhas.falhou(type(erro).__name__)
            if texto:
                log(texto)
            time.sleep(5)


def nome_do_cuidador(monitor, chat_id, nome_telegram):
    """
    O nome cadastrado no painel; sem ele, o primeiro nome do Telegram, que tambem
    fica guardado para o painel mostrar.
    """
    cuidadores = getattr(monitor, "cuidadores", None)
    if cuidadores is None:
        return nome_telegram
    cuidadores.aprender_nome(chat_id, nome_telegram)
    return cuidadores.nome(chat_id) or nome_telegram


def recebe_alertas(monitor, chat_id):
    """Se o chat e de um cuidador: os do CHAT_IDS e os aceitos no painel."""
    if monitor.cuidadores is not None:
        return monitor.cuidadores.conhece(chat_id)
    return str(chat_id) in CHAT_IDS


def tratar_pedido(monitor, mensagem):
    """
    Mensagem de quem ainda nao e cuidador, numa conversa direta com o bot (o /start
    do Telegram ja conta): vira um pedido para receber os alertas, que aparece no
    painel. Devolve a resposta do bot, so no primeiro pedido de cada chat, ou None.
    Grupos nao pedem: quem entra e uma pessoa, aceita pelo nome.
    """
    chat = mensagem.get("chat", {})
    if monitor.cuidadores is None or chat.get("type") != "private":
        return None
    remetente = mensagem.get("from", {})
    nome = str(remetente.get("first_name") or "").strip()
    # O nome completo vai para o pedido (e dali para o campo de nome do painel); a
    # resposta do bot chama a pessoa so pelo primeiro nome.
    completo = " ".join(str(remetente.get(campo) or "").strip() for campo in ("first_name", "last_name")).strip()
    if not monitor.cuidadores.pedir(chat.get("id"), completo, remetente.get("username")):
        return None
    log(f"Pedido para receber os alertas: {completo or 'sem nome'}")
    return (
        f"Olá{', ' + nome if nome else ''}! Recebi seu pedido para receber os alertas do detector de quedas. "
        "Assim que ele for aceito no painel, você recebe uma confirmação aqui.\n\n"
        f'Se quiser, toque em "{BOTAO_TELEFONE}" aqui embaixo: o número aparece no painel, '
        "no botão de ligar para você."
    )


def tratar_contato(monitor, mensagem):
    """
    Telefone compartilhado pelo botao do bot (o Telegram nao entrega o numero de
    outro jeito). So vale o contato da propria pessoa: um cartao de contato de
    outra pessoa, encaminhado, e ignorado. Vai para o pedido em aberto ou para o
    cuidador. Devolve a resposta do bot, ou None se a mensagem nao e um contato.
    """
    contato = mensagem.get("contact")
    if not isinstance(contato, dict) or monitor.cuidadores is None:
        return None
    remetente = mensagem.get("from", {})
    if contato.get("user_id") is None or contato.get("user_id") != remetente.get("id"):
        return "Para compartilhar o seu telefone, use o botão do bot, aqui embaixo."
    chat_id = mensagem.get("chat", {}).get("id")
    onde = monitor.cuidadores.guardar_telefone(chat_id, contato.get("phone_number"))
    if onde is None:
        return None
    log("Telefone compartilhado pelo Telegram (" + ("pedido" if onde == "pedido" else "cuidador") + ")")
    if onde == "cuidador":
        FilaTelegram._anotar(
            lambda: monitor.historico.registrar_mensagem(
                "cuidador", "(compartilhou o telefone)", chat_id=str(chat_id),
                nome=monitor.cuidadores.nome(chat_id),
            )
        )
        return "Obrigado! Seu telefone já aparece no painel, no botão de ligar para você."
    return "Obrigado! O telefone vai junto do seu pedido."


def trazer_foto_do_telegram(cuidadores, chat_id, pegar=requests.get, forcar=False):
    """
    Usa a foto de perfil do Telegram como foto do cuidador, se ele ainda nao tem
    uma escolhida no painel. Roda em thread propria, depois do aceite: a rede pode
    demorar. Quem esconde a foto na privacidade do Telegram fica com as iniciais.
    Com forcar (o botao do painel), troca tambem uma foto que ja existia. No log
    entra so o tipo do erro: a URL do arquivo contem o token. Devolve se trouxe.
    """
    if not TOKEN or (cuidadores.tem_foto(chat_id) and not forcar):
        return False
    base = f"https://api.telegram.org/bot{TOKEN}"
    try:
        resposta = pegar(f"{base}/getUserProfilePhotos", params={"user_id": chat_id, "limit": 1}, timeout=10)
        resposta.raise_for_status()
        fotos = resposta.json()["result"]["photos"]
        if not fotos:
            log("O cuidador não tem foto de perfil visível para o bot no Telegram")
            return False
        # Cada foto vem em varios tamanhos, do menor ao maior; ate 640 px basta.
        tamanhos = [t for t in fotos[0] if max(t.get("width", 0), t.get("height", 0)) <= 640] or fotos[0][:1]
        arquivo = pegar(f"{base}/getFile", params={"file_id": tamanhos[-1]["file_id"]}, timeout=10)
        arquivo.raise_for_status()
        caminho = arquivo.json()["result"]["file_path"]
        conteudo = pegar(f"https://api.telegram.org/file/bot{TOKEN}/{caminho}", timeout=20)
        conteudo.raise_for_status()
        motivo = cuidadores.salvar_foto(chat_id, conteudo.content)
    except Exception as erro:  # rede ou resposta estranha: fica com as iniciais
        log(f"Não deu para trazer a foto do Telegram ({type(erro).__name__})")
        return False
    if motivo:
        log(f"Foto do Telegram recusada: {motivo}")
        return False
    log("Foto do cuidador trazida do Telegram")
    return True


def tratar_toque(monitor, consulta):
    """
    Valida um toque no botao e o repassa ao Monitor; devolve o texto de resposta. O
    toque fica na conversa do painel, com a resposta quando nao foi aceito.
    """
    chat_id = str(consulta.get("message", {}).get("chat", {}).get("id"))
    if not recebe_alertas(monitor, chat_id):
        return "Este chat não está cadastrado."
    dado = str(consulta.get("data", ""))
    if not re.fullmatch(r"ciente:[0-9]{1,9}", dado):
        return "Botão desconhecido."
    nome = nome_do_cuidador(monitor, chat_id, consulta.get("from", {}).get("first_name") or "Um cuidador")
    # Anotado antes de repassar: a resposta do bot ("Ana esta ciente") sai da fila
    # e tem de aparecer depois do toque na conversa.
    texto = 'Apertou "Estou ciente"'
    id_mensagem = FilaTelegram._anotar(
        lambda: monitor.historico.registrar_mensagem("toque", texto, id_queda=int(dado[7:]), chat_id=chat_id, nome=nome)
    )
    resposta = monitor.reconhecer_cuidador(int(dado[7:]), nome, chat_id)
    if resposta != "Confirmado. Obrigado." and id_mensagem is not None:
        FilaTelegram._anotar(lambda: monitor.historico.corrigir_mensagem(id_mensagem, f"{texto} ({resposta})"))
    return resposta


def tratar_mensagem(monitor, mensagem):
    """
    Guarda na conversa do painel o que um cuidador escreveu ao bot. De chat que nao
    esta em CHAT_IDS, nada e guardado: pode ser qualquer pessoa que achou o bot.
    Devolve se guardou.
    """
    chat_id = str(mensagem.get("chat", {}).get("id"))
    if not recebe_alertas(monitor, chat_id):
        return False
    nome = nome_do_cuidador(monitor, chat_id, mensagem.get("from", {}).get("first_name") or "")
    texto = mensagem.get("text") or mensagem.get("caption") or "(mensagem sem texto: foto, áudio ou figurinha)"
    FilaTelegram._anotar(
        lambda: monitor.historico.registrar_mensagem("cuidador", str(texto), chat_id=chat_id, nome=nome or None)
    )
    return True


TENTATIVAS_DE_LOGIN = 5  # por endereco, a cada JANELA_LOGIN_S
JANELA_LOGIN_S = 300
IDADE_MAXIMA_EVENTO_S = 30 * 24 * 3600  # evento da ponte mais velho que isto: hora descartada
ORIGEM_PONTE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

# Cabecalhos de seguranca de toda resposta. O painel usa script e estilo embutidos,
# mas nada de fora: o resto so pode vir do proprio gateway. O worker-src blob: e
# para o relogio do painel, um worker de uma linha criado pela propria pagina (o
# Chrome nao atrasa os timers de um worker quando a aba fica escondida).
CABECALHOS_DE_SEGURANCA = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; worker-src 'self' blob:; frame-ancestors 'none'; "
        "form-action 'self'; base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


def _e_hora(valor):
    """Um numero de segundos desde 1970 de verdade (nem texto, nem bool, nem NaN)."""
    return isinstance(valor, (int, float)) and not isinstance(valor, bool) and math.isfinite(valor) and valor > 0


def instante_da_ponte(em, agora=None, agora_ponte=None):
    """
    Converte a hora que a ponte mandou (segundos desde 1970, que nao dependem de
    fuso) em (texto na hora local do servidor, atraso em segundos). Devolve
    (None, 0.0) para o que nao for uma hora plausivel.

    `agora_ponte` e a hora da ponte no envio do lote. Com ela, o atraso sai da
    diferenca entre duas horas do MESMO relogio, o da ponte, e a hora do evento e
    trazida para o relogio do servidor. Sem isso, um computador da casa com o
    relogio 2 min atrasado fazia todo aviso parecer atrasado ("o aviso atrasou
    porque o computador da casa ficou sem internet"), e o historico ficava com a
    hora errada. Uma ponte antiga, que nao manda a hora do envio, cai na
    comparacao direta com o relogio do servidor.
    """
    agora = time.time() if agora is None else agora
    if not _e_hora(em):
        return None, 0.0
    if _e_hora(agora_ponte):
        atraso = agora_ponte - em
        quando = agora - max(0.0, atraso)  # no relogio do servidor
    else:
        atraso = agora - em
        quando = em
    if not -300 <= atraso <= IDADE_MAXIMA_EVENTO_S:  # relogios fora de acerto, ou lixo
        return None, 0.0
    return datetime.fromtimestamp(quando).strftime("%d/%m/%Y %H:%M:%S"), max(0.0, atraso)


def criar_painel(
    monitor,
    historico,
    fila,
    pessoa=None,
    senha_hash=None,
    chave_sessao=None,
    token_ponte=None,
    cookie_seguro=False,
    hosts_permitidos=None,
    cuidadores=None,
    foto_do_telegram=None,
):
    """
    Monta o servidor web: a pagina e a API que ela consulta.

    pessoa       : cadastro da pessoa monitorada (pessoa.py); sem ele, o painel nao
                   mostra o cartao da pessoa.
    cuidadores   : nome e foto de cada cuidador (cuidadores.py); sem ele, o painel
                   nao mostra os rostos nem a entrega por cuidador.
    foto_do_telegram: funcao (cuidadores, chat_id) que traz a foto de perfil de
                   quem e aceito no painel; sem ela (testes), nada e buscado.
    senha_hash   : liga o login (hash do werkzeug). Obrigatorio no servidor, que
                   fica na internet; opcional no notebook.
    token_ponte  : liga a rota /api/ponte, por onde a ponte da casa entrega o que
                   recebe da placa. Ela se identifica com este token.
    cookie_seguro: so manda o cookie de sessao por HTTPS (ligar na VPS).
    hosts_permitidos: nomes aceitos no cabecalho Host. No notebook, sem login, isso
                   barra o "DNS rebinding": um site que, depois de aberto, passa a
                   apontar para 127.0.0.1 e leria o painel e a foto da pessoa.
    """
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 6 * 1024 * 1024  # a foto tem no maximo 5 MB
    falhas_de_login = collections.defaultdict(collections.deque)
    trava_login = threading.Lock()
    trava_ponte = threading.Lock()  # um reenvio da ponte nao corre junto com o original

    if senha_hash:
        app.secret_key = chave_sessao
        app.config.update(
            SESSION_COOKIE_HTTPONLY=True,
            SESSION_COOKIE_SAMESITE="Lax",
            SESSION_COOKIE_SECURE=cookie_seguro,
            PERMANENT_SESSION_LIFETIME=timedelta(days=7),
        )

    @app.before_request
    def proteger():
        """
        Login (se ligado) em tudo, menos na tela de login e na rota da ponte, que
        tem o token. Nas alteracoes, exige o cabecalho X-Painel: um site de fora nao
        consegue manda-lo sem permissao do servidor, entao nao forja um clique.
        """
        if hosts_permitidos is not None and request.host not in hosts_permitidos:
            return jsonify(erro="Endereco nao permitido."), 400
        if request.path == "/login" or request.path == "/api/ponte":
            return None
        if senha_hash and not session.get("logado"):
            if request.path.startswith("/api/"):
                return jsonify(erro="Entre com a senha."), 401
            return redirect("/login")
        if request.method in ("POST", "PUT", "DELETE") and request.headers.get("X-Painel") != "1":
            return jsonify(erro="Requisicao recusada."), 403
        return None

    @app.after_request
    def cabecalhos_de_seguranca(resposta):
        for nome, valor in CABECALHOS_DE_SEGURANCA.items():
            resposta.headers.setdefault(nome, valor)
        return resposta

    @app.route("/login", methods=["GET", "POST"])
    def entrar():
        if not senha_hash:
            return redirect("/")
        if request.method == "GET":
            return send_file(PASTA / "login.html")
        endereco = request.remote_addr or "?"
        agora = time.monotonic()
        with trava_login:
            falhas = falhas_de_login[endereco]
            while falhas and agora - falhas[0] > JANELA_LOGIN_S:
                falhas.popleft()
            if len(falhas) >= TENTATIVAS_DE_LOGIN:
                log(f"Login bloqueado depois de muitas tentativas ({endereco})")
                return redirect("/login?erro=bloqueado")
            if check_password_hash(senha_hash, request.form.get("senha", "")):
                falhas.clear()
                session.clear()
                session["logado"] = True
                session.permanent = True
                log(f"Login no painel ({endereco})")
                return redirect("/")
            falhas.append(agora)
        log(f"Senha errada no painel ({endereco})")
        return redirect("/login?erro=senha")

    @app.post("/sair")
    def sair():
        session.clear()
        return jsonify(ok=True)

    @app.get("/")
    def pagina():
        return send_file(PASTA / "painel.html")

    @app.get("/api/estado")
    def estado():
        return jsonify(
            **monitor.retrato(),
            telegram_falhou=fila.ultimo_envio_falhou,
            # Uma fila sem situacao() (a dos testes, ou mais antiga) diz que esta tudo bem.
            telegram=fila.situacao() if hasattr(fila, "situacao") else {"insistindo": False, "recusas": []},
            quedas=historico.recentes(),
            cuidadores=cuidadores.lista() if cuidadores is not None else [],
            pedidos=cuidadores.pedidos() if cuidadores is not None else [],
            bot=getattr(monitor, "usuario_bot", None),
            qr=segno is not None and bool(getattr(monitor, "usuario_bot", None)),
            conversa_versao=historico.versao_conversa,
            login=bool(senha_hash),
        )

    @app.get("/api/bot/qr.svg")
    def qr_do_bot():
        """
        QR code com o link do bot (t.me), para entrar apontando a camera do celular
        para a tela. O ?start=painel vira a mensagem "/start painel", um pedido como
        outro qualquer. Gerado aqui: o painel nao carrega bibliotecas de fora.
        """
        bot = getattr(monitor, "usuario_bot", None)
        if segno is None or not bot:
            return jsonify(erro="QR code indisponível."), 404
        saida = io.BytesIO()
        segno.make(f"https://t.me/{bot}?start=painel", error="m").save(
            saida, kind="svg", scale=10, border=2, dark="#000000", light="#ffffff", xmldecl=False
        )
        return Response(saida.getvalue(), mimetype="image/svg+xml")

    @app.get("/api/conversa")
    def conversa():
        """A conversa do bot com os cuidadores, para a aba "Conversa"."""
        return jsonify(mensagens=historico.conversa(), versao=historico.versao_conversa)

    @app.post("/api/limpar-historico")
    def limpar_historico():
        quantas = monitor.limpar_historico()
        if quantas is None:
            return jsonify(erro="Há um alerta aberto. Cancele no botão da placa antes de limpar."), 409
        return jsonify(arquivadas=quantas)

    @app.get("/api/log")
    def ultimas_linhas():
        """Linhas do log depois de `desde`; o painel pede so as novas a cada consulta."""
        linhas, ultima = linhas_desde(request.args.get("desde", default=0, type=int))
        return jsonify(linhas=linhas, ultima=ultima)

    if pessoa is not None:

        @app.get("/api/pessoa")
        def ler_pessoa():
            return jsonify(pessoa.dados())

        @app.post("/api/pessoa")
        def salvar_pessoa():
            campos = request.get_json(silent=True)
            if not isinstance(campos, dict):
                return jsonify(erro="Dados invalidos."), 400
            log("Cadastro da pessoa atualizado")
            return jsonify(pessoa.salvar(campos))

        @app.get("/api/pessoa/foto")
        def ler_foto():
            foto = pessoa.foto()
            if foto is None:
                return jsonify(erro="Sem foto."), 404
            resposta = send_file(foto[0], mimetype=foto[1])
            resposta.headers["Cache-Control"] = "no-store"  # dado pessoal: sem copia em cache
            return resposta

        @app.post("/api/pessoa/foto")
        def salvar_foto():
            motivo = pessoa.salvar_foto(request.get_data())
            if motivo:
                return jsonify(erro=motivo), 400
            log("Foto da pessoa trocada")
            return jsonify(pessoa.dados())

        @app.delete("/api/pessoa/foto")
        def apagar_foto():
            pessoa.apagar_foto()
            log("Foto da pessoa apagada")
            return jsonify(pessoa.dados())

    if cuidadores is not None:

        @app.post("/api/cuidadores/<chat_id>")
        def salvar_cuidador(chat_id):
            campos = request.get_json(silent=True)
            if not isinstance(campos, dict):
                return jsonify(erro="Dados invalidos."), 400
            lista = cuidadores.salvar(chat_id, campos.get("nome"), campos.get("telefone"))
            if lista is None:
                return jsonify(erro="Cuidador desconhecido."), 404
            log("Cadastro de cuidador atualizado")
            return jsonify(cuidadores=lista)

        @app.get("/api/cuidadores/<chat_id>/foto")
        def ler_foto_cuidador(chat_id):
            foto = cuidadores.foto(chat_id)
            if foto is None:
                return jsonify(erro="Sem foto."), 404
            resposta = send_file(foto[0], mimetype=foto[1])
            resposta.headers["Cache-Control"] = "no-store"  # dado pessoal: sem copia em cache
            return resposta

        @app.post("/api/cuidadores/<chat_id>/foto")
        def salvar_foto_cuidador(chat_id):
            motivo = cuidadores.salvar_foto(chat_id, request.get_data())
            if motivo:
                return jsonify(erro=motivo), 404 if motivo == "Cuidador desconhecido." else 400
            log("Foto de cuidador trocada")
            return jsonify(cuidadores=cuidadores.lista())

        @app.delete("/api/cuidadores/<chat_id>/foto")
        def apagar_foto_cuidador(chat_id):
            if not cuidadores.conhece(chat_id):
                return jsonify(erro="Cuidador desconhecido."), 404
            cuidadores.apagar_foto(chat_id)
            log("Foto de cuidador apagada")
            return jsonify(cuidadores=cuidadores.lista())

        def avisar_um(chat_id, texto, teclado=None):
            """Mensagem so para um chat, pela fila (a dos testes pode nao ter envio)."""
            enviar = getattr(fila, "enviar", None)
            if enviar is not None:
                enviar(texto, para=chat_id, teclado=teclado)

        def lista_e_pedidos():
            return jsonify(cuidadores=cuidadores.lista(), pedidos=cuidadores.pedidos())

        @app.post("/api/cuidadores/pedidos/<chat_id>/aceitar")
        def aceitar_pedido(chat_id):
            """O pedido feito pelo bot vira cuidador, que recebe ja o proximo alerta."""
            nome = cuidadores.aceitar(chat_id)
            if nome is None:
                return jsonify(erro="Pedido não encontrado."), 404
            log(f"Cuidador aceito no painel: {nome}")
            if foto_do_telegram is not None:
                threading.Thread(target=foto_do_telegram, args=(cuidadores, chat_id), daemon=True).start()
            quem = pessoa.nome() if pessoa is not None else None
            sem_telefone = not any(c["chat_id"] == str(chat_id) and c["telefone"] for c in cuidadores.lista())
            avisar_um(
                chat_id,
                f"Pronto, {nome}! A partir de agora você recebe os alertas do detector de quedas"
                + (f" de {quem}" if quem else "")
                + '. Quando chegar um alerta, toque em "Estou ciente" para avisar que viu.'
                + (
                    f'\n\nSe quiser, toque em "{BOTAO_TELEFONE}" aqui embaixo: o número aparece no painel, '
                    "no botão de ligar para você."
                    if sem_telefone
                    else ""
                ),
                # Sem telefone, o botao de compartilhar continua: ele pode nao ter dado tempo.
                teclado=TECLADO_TELEFONE if sem_telefone else None,
            )
            return lista_e_pedidos()

        if foto_do_telegram is not None:

            @app.post("/api/cuidadores/<chat_id>/foto-do-telegram")
            def foto_do_telegram_agora(chat_id):
                """Busca de novo a foto de perfil, pelo botao da janela do cuidador."""
                if not cuidadores.conhece(chat_id):
                    return jsonify(erro="Cuidador desconhecido."), 404
                if not foto_do_telegram(cuidadores, chat_id, forcar=True):
                    return jsonify(
                        erro="O Telegram não mostrou a foto. Ela pode estar visível só para os contatos "
                        "(no Telegram: Configurações > Privacidade e Segurança > Foto do perfil > Todos)."
                    ), 404
                return jsonify(cuidadores=cuidadores.lista())

        @app.post("/api/cuidadores/pedidos/<chat_id>/recusar")
        def recusar_pedido(chat_id):
            """Descarta o pedido, sem resposta no Telegram."""
            if not cuidadores.recusar(chat_id):
                return jsonify(erro="Pedido não encontrado."), 404
            log("Pedido de cuidador recusado no painel")
            return lista_e_pedidos()

        @app.delete("/api/cuidadores/<chat_id>")
        def remover_cuidador(chat_id):
            """Tira um cuidador aceito no painel; os do settings.py ficam."""
            nome = cuidadores.remover(chat_id)
            if nome is None:
                return jsonify(erro="Este cuidador não pode ser removido pelo painel."), 404
            log(f"Cuidador removido no painel: {nome}")
            avisar_um(chat_id, "Você não recebe mais os alertas do detector de quedas. Obrigado por ter ajudado.")
            return lista_e_pedidos()

    if token_ponte:

        @app.post("/api/ponte")
        def receber_da_ponte():
            """
            A ponte da casa entrega, em ordem, o que recebeu da placa (eventos) e as
            linhas do log dela. Responde se a placa deve mostrar "ajuda a caminho".

            Se a resposta se perde no caminho, a ponte reenvia o mesmo lote. Cada
            evento tem um numero crescente, e o ultimo tratado fica no banco: um
            reenvio nao vira uma segunda queda nem um segundo "Tudo bem".
            """
            enviado = request.headers.get("Authorization", "")
            if not hmac.compare_digest(enviado.encode(), f"Bearer {token_ponte}".encode()):
                log(f"Ponte recusada: token errado ({request.remote_addr})")
                return jsonify(erro="Token invalido."), 401
            corpo = request.get_json(silent=True)
            corpo = corpo if isinstance(corpo, dict) else {}
            eventos = corpo.get("eventos", [])
            linhas = corpo.get("linhas", [])
            origem = corpo.get("origem")
            if not isinstance(eventos, list) or not isinstance(linhas, list):
                return jsonify(erro="Formato invalido."), 400
            if not (isinstance(origem, str) and ORIGEM_PONTE.match(origem)):
                origem = None  # sem origem, nao ha como descartar repetidos
            monitor.registrar_contato_ponte()
            for linha in linhas[:500]:
                log(str(linha)[:500])
            with trava_ponte:
                ultimo = historico.ultimo_evento_ponte(origem) if origem else 0
                for evento in eventos[:200]:
                    if not isinstance(evento, dict):
                        continue
                    numero = evento.get("id")
                    numerado = origem is not None and isinstance(numero, int) and not isinstance(numero, bool)
                    if numerado and numero <= ultimo:
                        continue  # ja tratado, num envio cuja resposta se perdeu
                    if evento.get("tipo") == "status" and isinstance(evento.get("valor"), int):
                        instante, atraso = instante_da_ponte(evento.get("em"), agora_ponte=corpo.get("agora"))
                        monitor.receber_status(evento["valor"] & 0xFF, instante, atraso)
                    elif evento.get("tipo") == "conexao":
                        monitor.marcar_conexao(bool(evento.get("conectado")))
                    elif evento.get("tipo") == "evento" and isinstance(evento.get("bytes"), list):
                        try:
                            dados = decodificar_evento(bytes(evento["bytes"]))
                        except (ValueError, TypeError):
                            dados = None  # lista que nao e de bytes
                        if dados is not None:
                            _, atraso = instante_da_ponte(evento.get("em"), agora_ponte=corpo.get("agora"))
                            monitor.receber_evento(dados, atraso)
                    if numerado:
                        ultimo = numero
                        historico.registrar_evento_ponte(origem, numero)
            return jsonify(ajuda=monitor.ajuda_a_caminho())

    return app


async def vigiar_sinal(monitor):
    """Confere o heartbeat mesmo sem conexao (placa sumida tambem e alerta) e os lembretes."""
    while True:
        monitor.verificar_sinal()
        monitor.verificar_lembretes()
        monitor.verificar_eventos_atrasados()
        await asyncio.sleep(5)


async def sincronizar_ajuda(cliente, desejado, na_placa):
    """
    Grava o Alert Level na placa quando o "ajuda a caminho" muda, e uma vez a cada
    conexao (na_placa = None), para a placa nao ficar com o valor de antes. A placa
    so acende um LED: o alerta continua aberto ate o botao, para um engano do
    gateway nunca silenciar uma queda. Devolve o valor que a placa tem agora.
    """
    if desejado == na_placa:
        return na_placa
    try:
        await cliente.write_gatt_char(ALERT_LEVEL_UUID, bytes([1 if desejado else 0]), response=False)
        if desejado or na_placa is not None:
            log("Placa avisada: ajuda a caminho" if desejado else "Placa avisada: fim da ajuda a caminho")
    except Exception as erro:  # nao derruba a conexao: o alerta em si nao depende disto
        log(f"Não deu para avisar a placa ({type(erro).__name__})")
    return desejado  # numa falha, tenta de novo na proxima mudanca ou conexao


def e_a_placa(dispositivo, anuncio):
    """Filtro da procura: o nome anunciado e um dos nomes da placa (settings.py)."""
    nome = getattr(anuncio, "local_name", None) or getattr(dispositivo, "name", None)
    return nome in NOMES_DA_PLACA


async def manter_conexao(monitor):
    """
    Procura, conecta e assina o FallStatus e os Eventos; se cair, recomeca para
    sempre. A placa pode mandar os dois por indicacao (com confirmacao): o bleak e
    o Windows confirmam sozinhos, e aqui nada muda.
    """
    laco = asyncio.get_running_loop()

    def ao_notificar(_caracteristica, dados: bytearray):
        if dados:
            monitor.receber_status(dados[0])

    def ao_evento(_caracteristica, dados: bytearray):
        evento = decodificar_evento(bytes(dados))
        if evento is not None:
            monitor.receber_evento(evento)

    while True:
        try:
            # Pelo nome, e nao pelo endereco: a placa anuncia com endereco privado
            # resolvivel (RPA), que muda a cada boot e a cada 15 min, e o gateway nao
            # tem vinculo com ela para resolve-lo. Visto na bancada de 14/11/2026.
            placa = await BleakScanner.find_device_by_filter(e_a_placa, timeout=10.0)
            if placa is None:
                log("Placa não encontrada, procurando de novo")
                continue

            caiu = asyncio.Event()
            async with BleakClient(
                placa, disconnected_callback=lambda _: laco.call_soon_threadsafe(caiu.set)
            ) as cliente:
                await cliente.start_notify(FALL_UUID, ao_notificar)
                if cliente.services.get_characteristic(EVENTOS_UUID) is not None:
                    try:  # o firmware antigo nao manda eventos; a conexao segue sem eles
                        await cliente.start_notify(EVENTOS_UUID, ao_evento)
                    except Exception as erro:
                        log(f"Eventos da placa indisponíveis ({type(erro).__name__})")
                monitor.marcar_conexao(True)
                # Conexao aberta e muda tambem conta como perda: forca reconectar.
                # O silencio conta a partir desta conexao, senao uma placa que
                # ficou muito tempo fora seria derrubada antes de mandar o status.
                # A volta de 1 s tambem leva o "Estou ciente" a placa sem demora.
                na_placa = None
                conectado_em = time.monotonic()
                while not caiu.is_set() and (
                    min(monitor.silencio_s(), time.monotonic() - conectado_em) <= LIMITE_SEM_SINAL_S
                ):
                    na_placa = await sincronizar_ajuda(cliente, monitor.ajuda_a_caminho(), na_placa)
                    try:
                        await asyncio.wait_for(caiu.wait(), timeout=1)
                    except asyncio.TimeoutError:
                        pass
        except Exception as erro:  # BLE falha de varios modos; o gateway nao pode parar
            log(f"Erro no Bluetooth ({type(erro).__name__}): {erro}")

        if monitor.conectado:
            monitor.marcar_conexao(False)
        await asyncio.sleep(2)


async def rodar_ble(monitor):
    """Executa juntas a conexao com a placa e a vigilancia do sinal."""
    await asyncio.gather(manter_conexao(monitor), vigiar_sinal(monitor))


def criar_monitor(historico, fila, pessoa, cuidadores=None):
    """
    Monitor ligado ao Telegram, com o nome, o contato e a foto da pessoa nos
    alertas, e o nome cadastrado de cada cuidador no "Estou ciente".
    """

    def avisar_foto(legenda):
        foto = pessoa.foto()
        if foto is not None:
            fila.enviar(legenda, foto=foto[0])

    return Monitor(historico, fila.enviar, pessoa=pessoa, avisar_foto=avisar_foto, cuidadores=cuidadores)


def iniciar_terminal_placa(pasta_logs, porta):
    """Le o terminal serial da placa em thread propria, num log novo por sessao."""
    caminho = pasta_logs / f"placa_{datetime.now().strftime('%Y-%m-%d_%Hh%M')}.log"
    threading.Thread(
        target=terminal_placa.ouvir, args=(caminho, log), kwargs={"porta_fixa": porta}, daemon=True
    ).start()


def main():
    """Liga tudo. O BLE fica na thread principal; o painel e o resto, em secundarias."""
    parser = argparse.ArgumentParser(description="Gateway do detector de quedas")
    serial_opcoes = parser.add_mutually_exclusive_group()
    serial_opcoes.add_argument("--sem-serial", action="store_true", help="nao le o terminal da placa")
    serial_opcoes.add_argument("--so-serial", action="store_true", help="so o terminal da placa, sem BLE")
    parser.add_argument("--porta", help="porta serial da placa, como COM5")
    args = parser.parse_args()

    global arquivo_log
    pasta_logs = PASTA / "logs"
    pasta_logs.mkdir(exist_ok=True)
    arquivo_log = pasta_logs / "gateway.log"

    if not args.sem_serial:
        iniciar_terminal_placa(pasta_logs, args.porta)
    if args.so_serial:
        log("Só o terminal da placa, sem Bluetooth, Telegram e painel. Ctrl+C encerra")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            log("Terminal da placa encerrado")
        return

    if not TOKEN:
        raise SystemExit("Falta o TOKEN do bot do Telegram em gateway/segredos.py")

    historico = Historico(PASTA / "quedas.db")
    cuidadores = Cuidadores(PASTA / "dados", CHAT_IDS)
    fila = FilaTelegram(historico, destinos=cuidadores.chat_ids)
    pessoa = Pessoa(PASTA / "dados")
    monitor = criar_monitor(historico, fila, pessoa, cuidadores)
    # No notebook, o painel so atende o proprio notebook; o login vale se configurado.
    app = criar_painel(
        monitor,
        historico,
        fila,
        pessoa,
        SENHA_PAINEL_HASH,
        CHAVE_SESSAO,
        hosts_permitidos={f"127.0.0.1:{PORTA_PAINEL}", f"localhost:{PORTA_PAINEL}"},
        cuidadores=cuidadores,
        foto_do_telegram=trazer_foto_do_telegram,
    )

    logging.getLogger("werkzeug").setLevel(logging.WARNING)  # sem log de cada consulta
    threading.Thread(
        target=lambda: app.run(host="127.0.0.1", port=PORTA_PAINEL, use_reloader=False),
        daemon=True,
    ).start()
    threading.Thread(target=ouvir_reconhecimentos, args=(monitor,), daemon=True).start()

    log(f"Painel em http://127.0.0.1:{PORTA_PAINEL} · procurando a placa")
    try:
        asyncio.run(rodar_ble(monitor))
    except KeyboardInterrupt:
        log("Gateway encerrado")


if __name__ == "__main__":
    main()
