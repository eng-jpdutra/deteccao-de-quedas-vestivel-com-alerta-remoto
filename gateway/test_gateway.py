"""
Arquivo   : test_gateway.py
Descricao : Testa as regras do gateway sem placa e sem Telegram: as transicoes
            do FallStatus, a vigilancia do heartbeat e a API do painel.

Execucao  : cd gateway; python -m unittest test_gateway -v
"""

import asyncio
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import requests

import gateway
import terminal_placa
from gateway import (
    ALTA,
    CANCELADO,
    ESPERA_MAXIMA_S,
    FALHA_SENSOR,
    NORMAL,
    POSSIVEL,
    REPETE_LOG_S,
    SEM_MOVIMENTO,
    SOCORRO,
    FilaTelegram,
    Historico,
    Monitor,
    criar_painel,
    decodificar_evento,
    e_a_placa,
    sincronizar_ajuda,
    texto_evento,
    tratar_toque,
)
from settings import ALERT_LEVEL_UUID, ESCALONAMENTO_S, LIMITE_SEM_SINAL_S, MAX_LEMBRETES


# Os testes nao dependem de quem esta no settings.py (a lista fixa pode estar
# vazia): usam um chat proprio, posto no gateway durante o modulo inteiro.
CHAT_IDS = ["111222333"]
_lista_fixa = mock.patch.object(gateway, "CHAT_IDS", CHAT_IDS)


def setUpModule():
    _lista_fixa.start()


def tearDownModule():
    _lista_fixa.stop()


class TesteMonitor(unittest.TestCase):
    def setUp(self):
        self.pasta = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.pasta.cleanup)
        self.historico = Historico(Path(self.pasta.name) / "teste.db")
        self.avisos = []
        self.tempo = 0.0
        self.monitor = Monitor(
            self.historico,
            lambda texto, id_botao=None, medir_envio=False: self.avisos.append(texto),
            relogio=lambda: self.tempo,
        )

    def test_heartbeat_normal_nao_avisa(self):
        self.monitor.receber_status(NORMAL)
        self.assertEqual(self.avisos, [])
        self.assertEqual(self.historico.recentes(), [])

    def test_impacto_avisa_e_imobilidade_refina_a_mesma_queda(self):
        self.monitor.receber_status(POSSIVEL)
        self.monitor.receber_status(ALTA)
        self.assertEqual(len(self.avisos), 2)
        self.assertIn("possível queda", self.avisos[0])
        self.assertIn("confirmada", self.avisos[1])
        quedas = self.historico.recentes()
        self.assertEqual(len(quedas), 1)
        self.assertEqual(quedas[0]["confianca"], ALTA)

    def test_heartbeat_com_alerta_pendente_nao_repete_aviso(self):
        self.monitor.receber_status(ALTA)
        self.monitor.receber_status(ALTA)
        self.assertEqual(len(self.avisos), 1)

    def test_status_menor_nao_rebaixa_alerta(self):
        self.monitor.receber_status(ALTA)
        self.monitor.receber_status(POSSIVEL)
        self.assertEqual(self.monitor.status, ALTA)
        self.assertEqual(len(self.avisos), 1)

    def test_botao_cancela_e_avisa_o_cuidador(self):
        self.monitor.receber_status(ALTA)
        self.monitor.receber_status(NORMAL | CANCELADO)
        self.assertIn("Alerta cancelado", self.avisos[-1])
        self.assertIsNotNone(self.historico.recentes()[0]["reconhecida_em"])
        self.assertEqual(self.monitor.status, NORMAL)

    def test_reinicio_da_placa_com_alerta_aberto_nao_vira_cancelamento(self):
        self.monitor.receber_status(ALTA)
        self.monitor.receber_status(NORMAL)  # placa religou: 0 sem a marca
        self.assertIn("reiniciou", self.avisos[-1])
        self.assertNotIn("cancelado", self.avisos[-1])
        queda = self.historico.recentes()[0]
        self.assertIsNone(queda["reconhecida_em"])
        self.assertIsNotNone(queda["reinicio_em"])
        self.assertEqual(self.monitor.status, NORMAL)

    def test_marca_de_cancelamento_no_heartbeat_nao_avisa(self):
        self.monitor.receber_status(NORMAL | CANCELADO)
        self.monitor.receber_status(NORMAL)
        self.assertEqual(self.avisos, [])

    def test_nova_queda_depois_do_cancelamento_gera_novo_registro(self):
        self.monitor.receber_status(ALTA)
        self.monitor.receber_status(NORMAL | CANCELADO)
        self.monitor.receber_status(POSSIVEL)
        self.assertEqual(len(self.historico.recentes()), 2)

    def test_valor_desconhecido_nao_cancela_alerta(self):
        self.monitor.receber_status(ALTA)
        self.monitor.receber_status(7)
        self.assertEqual(self.monitor.status, ALTA)

    def test_silencio_avisa_uma_vez_e_retorno_avisa(self):
        self.tempo = LIMITE_SEM_SINAL_S + 1
        self.monitor.verificar_sinal()
        self.monitor.verificar_sinal()
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("sem sinal", self.avisos[0])
        self.monitor.receber_status(NORMAL)
        self.assertEqual(len(self.avisos), 2)
        self.assertIn("voltou", self.avisos[1])

    def test_dentro_do_limite_nao_avisa(self):
        self.tempo = LIMITE_SEM_SINAL_S
        self.monitor.verificar_sinal()
        self.assertEqual(self.avisos, [])

    def test_lembra_sem_resposta_ate_o_maximo(self):
        self.monitor.receber_status(ALTA)
        for _ in range(MAX_LEMBRETES + 3):
            self.tempo += ESCALONAMENTO_S
            self.monitor.verificar_lembretes()
        self.assertEqual(sum("LEMBRETE" in a for a in self.avisos), MAX_LEMBRETES)

    def test_cuidador_ciente_para_os_lembretes_e_fica_registrado(self):
        self.monitor.receber_status(POSSIVEL)
        id_queda = self.monitor.id_queda
        self.assertEqual(self.monitor.reconhecer_cuidador(id_queda, "Ana"), "Confirmado. Obrigado.")
        self.tempo += ESCALONAMENTO_S
        self.monitor.verificar_lembretes()
        self.assertFalse(any("LEMBRETE" in a for a in self.avisos))
        self.assertEqual(self.historico.recentes()[0]["ciente_por"], "Ana")
        self.assertIn("já confirmou", self.monitor.reconhecer_cuidador(id_queda, "Bia"))

    def test_toque_em_alerta_encerrado_nao_tem_efeito(self):
        self.monitor.receber_status(ALTA)
        id_queda = self.monitor.id_queda
        self.monitor.receber_status(NORMAL | CANCELADO)
        self.assertIn("encerrado", self.monitor.reconhecer_cuidador(id_queda, "Ana"))
        self.assertIsNone(self.historico.recentes()[0]["ciente_por"])

    def test_toque_de_chat_nao_cadastrado_e_recusado(self):
        self.monitor.receber_status(ALTA)
        consulta = {
            "message": {"chat": {"id": 999}},
            "from": {"first_name": "Intruso"},
            "data": f"ciente:{self.monitor.id_queda}",
        }
        self.assertIn("não está cadastrado", tratar_toque(self.monitor, consulta))
        self.assertIsNone(self.monitor.ciente_por)

    def test_toque_de_chat_cadastrado_e_aceito(self):
        self.monitor.receber_status(ALTA)
        consulta = {
            "message": {"chat": {"id": int(CHAT_IDS[0])}},
            "from": {"first_name": "Ana"},
            "data": f"ciente:{self.monitor.id_queda}",
        }
        self.assertEqual(tratar_toque(self.monitor, consulta), "Confirmado. Obrigado.")
        self.assertEqual(self.monitor.ciente_por, "Ana")

    def test_ajuda_a_caminho_so_com_alerta_aberto_e_cuidador_ciente(self):
        self.assertFalse(self.monitor.ajuda_a_caminho())
        self.monitor.receber_status(POSSIVEL)
        self.assertFalse(self.monitor.ajuda_a_caminho())
        self.monitor.reconhecer_cuidador(self.monitor.id_queda, "Ana")
        self.assertTrue(self.monitor.ajuda_a_caminho())
        self.monitor.receber_status(ALTA)  # refinar a queda nao apaga a confirmacao
        self.assertTrue(self.monitor.ajuda_a_caminho())
        self.monitor.receber_status(NORMAL | CANCELADO)
        self.assertFalse(self.monitor.ajuda_a_caminho())

    def test_api_do_painel(self):
        self.monitor.receber_status(POSSIVEL)
        fila = SimpleNamespace(ultimo_envio_falhou=False)
        cliente = criar_painel(self.monitor, self.historico, fila).test_client()

        dados = cliente.get("/api/estado").get_json()
        self.assertEqual(dados["status"], POSSIVEL)
        self.assertFalse(dados["telegram_falhou"])
        self.assertEqual(dados["telegram"], {"insistindo": False, "recusas": []})
        self.assertEqual(len(dados["quedas"]), 1)

        pagina = cliente.get("/")
        self.assertEqual(pagina.status_code, 200)
        pagina.close()

    def test_limpar_historico_arquiva_sem_apagar(self):
        self.monitor.receber_status(ALTA)
        self.monitor.receber_status(NORMAL | CANCELADO)
        cliente = criar_painel(self.monitor, self.historico, SimpleNamespace(ultimo_envio_falhou=False)).test_client()

        resposta = cliente.post("/api/limpar-historico", headers={"X-Painel": "1"})
        self.assertEqual(resposta.get_json(), {"arquivadas": 1})
        self.assertEqual(self.historico.recentes(), [])
        with sqlite3.connect(self.historico.caminho) as banco:  # o dado continua no banco
            self.assertEqual(banco.execute("SELECT COUNT(*) FROM quedas").fetchone()[0], 1)

        # A numeracao continua: um botao antigo do Telegram nao confirma a queda nova.
        self.monitor.receber_status(POSSIVEL)
        self.assertEqual(self.monitor.id_queda, 2)
        self.assertIn("encerrado", self.monitor.reconhecer_cuidador(1, "Ana"))

    def test_limpar_historico_recusa_com_alerta_aberto(self):
        self.monitor.receber_status(ALTA)
        cliente = criar_painel(self.monitor, self.historico, SimpleNamespace(ultimo_envio_falhou=False)).test_client()
        resposta = cliente.post("/api/limpar-historico", headers={"X-Painel": "1"})
        self.assertEqual(resposta.status_code, 409)
        self.assertEqual(len(self.historico.recentes()), 1)

    def test_banco_antigo_ganha_a_coluna_de_arquivo(self):
        caminho = Path(self.pasta.name) / "antigo.db"
        with sqlite3.connect(caminho) as banco:
            banco.execute(
                "CREATE TABLE quedas (id INTEGER PRIMARY KEY, inicio TEXT NOT NULL, "
                "confianca INTEGER NOT NULL, reconhecida_em TEXT, telegram_ms INTEGER)"
            )
            banco.execute("INSERT INTO quedas (inicio, confianca) VALUES ('02/11/2026 06:31:39', 2)")
        banco.close()
        historico = Historico(caminho)
        self.assertEqual(len(historico.recentes()), 1)
        self.assertEqual(historico.arquivar(), 1)

    def test_api_do_log_entrega_so_as_linhas_novas(self):
        cliente = criar_painel(self.monitor, self.historico, SimpleNamespace(ultimo_envio_falhou=False)).test_client()
        gateway.log("primeira linha do teste")
        inicio = cliente.get("/api/log").get_json()
        self.assertTrue(inicio["linhas"][-1].endswith("primeira linha do teste"))

        gateway.log("placa › >>> QUEDA DETECTADA (alta confiança)")
        novas = cliente.get(f"/api/log?desde={inicio['ultima']}").get_json()
        self.assertEqual(len(novas["linhas"]), 1)
        self.assertIn("] placa › >>> QUEDA", novas["linhas"][0])  # a marca que o painel destaca
        self.assertEqual(novas["ultima"], inicio["ultima"] + 1)

        nada = cliente.get(f"/api/log?desde={novas['ultima']}").get_json()
        self.assertEqual(nada["linhas"], [])


class TesteSocorroESensor(unittest.TestCase):
    """
    O que entrou em 15/11/2026: o pedido de socorro (nivel 3, botao segurado), a
    marca de falha do sensor no FallStatus e a conexao que deixou de contar como
    sinal de vida.
    """

    def setUp(self):
        self.pasta = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.pasta.cleanup)
        self.historico = Historico(Path(self.pasta.name) / "teste.db")
        self.avisos = []
        self.botoes = []
        self.tempo = 0.0

        def avisar(texto, id_botao=None, medir_envio=False):
            self.avisos.append(texto)
            self.botoes.append(id_botao)

        self.monitor = Monitor(self.historico, avisar, relogio=lambda: self.tempo)

    def test_socorro_sem_queda_abre_alerta_com_botao_de_ciente(self):
        self.monitor.receber_status(SOCORRO)
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("SOCORRO", self.avisos[0])
        self.assertIn("pediu ajuda", self.avisos[0])
        self.assertEqual(self.botoes[0], self.monitor.id_queda)
        self.assertEqual(self.historico.recentes()[0]["confianca"], SOCORRO)

    def test_socorro_depois_da_queda_eleva_o_mesmo_registro(self):
        self.monitor.receber_status(ALTA)
        self.monitor.receber_status(SOCORRO)
        self.assertEqual(len(self.avisos), 2)
        self.assertIn("depois da queda", self.avisos[1])
        quedas = self.historico.recentes()
        self.assertEqual(len(quedas), 1)
        self.assertEqual(quedas[0]["confianca"], SOCORRO)

    def test_queda_depois_do_socorro_nao_rebaixa_nem_repete(self):
        self.monitor.receber_status(SOCORRO)
        self.monitor.receber_status(ALTA)
        self.assertEqual(self.monitor.status, SOCORRO)
        self.assertEqual(len(self.avisos), 1)

    def test_aperto_curto_cancela_o_socorro(self):
        self.monitor.receber_status(SOCORRO)
        self.monitor.receber_status(NORMAL | CANCELADO)
        self.assertIn("Alerta cancelado", self.avisos[-1])
        self.assertEqual(self.monitor.status, NORMAL)
        self.assertIsNotNone(self.historico.recentes()[0]["reconhecida_em"])

    def test_lembrete_do_socorro_diz_que_e_socorro(self):
        self.monitor.receber_status(SOCORRO)
        self.tempo += ESCALONAMENTO_S
        self.monitor.verificar_lembretes()
        self.assertIn("pedido de socorro sem resposta", self.avisos[-1])

    def test_falha_do_sensor_avisa_uma_vez_e_a_volta_tambem(self):
        self.monitor.receber_status(NORMAL | FALHA_SENSOR)
        self.monitor.receber_status(NORMAL | FALHA_SENSOR)  # heartbeat seguinte
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("sensor de movimento não responde", self.avisos[0])
        self.assertIn("NÃO estão sendo detectadas", self.avisos[0])
        self.assertTrue(self.monitor.retrato()["falha_sensor"])
        self.assertEqual(self.historico.recentes(), [])  # falha nao e queda

        self.monitor.receber_status(NORMAL)
        self.assertEqual(len(self.avisos), 2)
        self.assertIn("voltou a funcionar", self.avisos[1])
        self.assertFalse(self.monitor.retrato()["falha_sensor"])

    def test_falha_do_sensor_nao_atrapalha_o_socorro_nem_o_cancelamento(self):
        self.monitor.receber_status(NORMAL | FALHA_SENSOR)
        self.monitor.receber_status(SOCORRO | FALHA_SENSOR)
        self.assertEqual(self.monitor.status, SOCORRO)
        self.monitor.receber_status(NORMAL | FALHA_SENSOR | CANCELADO)
        self.assertEqual(self.monitor.status, NORMAL)
        self.assertIn("Alerta cancelado", self.avisos[-1])
        self.assertTrue(self.monitor.falha_sensor)
        self.assertEqual(sum("sensor de movimento" in a for a in self.avisos), 1)

    def test_bits_desconhecidos_sao_ignorados(self):
        self.monitor.receber_status(ALTA)
        for estranho in (0x04, 0x08, 0x10, 0x24, 0x30):
            self.monitor.receber_status(estranho)
        self.assertEqual(self.monitor.status, ALTA)
        self.assertEqual(len(self.avisos), 1)

    def test_conectar_nao_conta_como_sinal_de_vida(self):
        """Placa com a tarefa de queda parada: aceita a conexao, mas nao manda nada."""
        self.tempo = LIMITE_SEM_SINAL_S + 1
        self.monitor.verificar_sinal()
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("sem sinal", self.avisos[0])

        for _ in range(3):  # o gateway reconecta a cada 150 s de silencio
            self.monitor.marcar_conexao(False)
            self.monitor.marcar_conexao(True)
            self.tempo += LIMITE_SEM_SINAL_S + 1
            self.monitor.verificar_sinal()
        self.assertEqual(len(self.avisos), 1)  # nada de "voltou" e "sem sinal" alternados
        self.assertTrue(self.monitor.retrato()["sem_sinal"])

        self.monitor.receber_status(NORMAL)  # so o FallStatus prova que ela vive
        self.assertIn("voltou", self.avisos[-1])
        self.assertFalse(self.monitor.retrato()["sem_sinal"])

    def test_status_repetido_nao_enche_o_log(self):
        """Com alerta aberto, a placa repete o status a cada 5 s: a tela mostra so a mudanca."""
        _, inicio = gateway.linhas_desde(0)
        self.monitor.receber_status(ALTA)
        for _ in range(5):
            self.tempo += 5
            self.monitor.receber_status(ALTA)
        linhas, _ = gateway.linhas_desde(inicio)
        self.assertEqual(sum("Estado: queda" in linha for linha in linhas), 1)

        # O mesmo valor, um minuto depois, vai so ao gateway.log (arquivo).
        with mock.patch.object(gateway, "arquivo_log", Path(self.pasta.name) / "gateway.log"):
            self.tempo += REPETE_LOG_S
            self.monitor.receber_status(ALTA)
            arquivo = (Path(self.pasta.name) / "gateway.log").read_text(encoding="utf-8")
        linhas, _ = gateway.linhas_desde(inicio)
        self.assertEqual(sum("Estado: queda" in linha for linha in linhas), 1)
        self.assertIn("Estado: queda", arquivo)

    def test_procura_a_placa_pelo_nome_novo_e_pelo_do_exemplo(self):
        anuncio = lambda nome: SimpleNamespace(local_name=nome)
        self.assertTrue(e_a_placa(SimpleNamespace(name=None), anuncio("Detector de Quedas")))
        self.assertTrue(e_a_placa(SimpleNamespace(name=None), anuncio("Find Me Target")))
        self.assertTrue(e_a_placa(SimpleNamespace(name="Find Me Target"), anuncio(None)))
        self.assertFalse(e_a_placa(SimpleNamespace(name="Fone de ouvido"), anuncio(None)))
        self.assertFalse(e_a_placa(SimpleNamespace(name=None), anuncio(None)))


class TesteSemMovimento(unittest.TestCase):
    """
    O que entrou em 21/11/2026: o bit 5 do FallStatus, ligado pela placa quando o
    detector fica parado por 1 h (esquecido fora do corpo, ou a pessoa imovel).
    """

    def setUp(self):
        self.pasta = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.pasta.cleanup)
        self.historico = Historico(Path(self.pasta.name) / "teste.db")
        self.avisos = []
        self.monitor = Monitor(self.historico, lambda texto, *a, **k: self.avisos.append(texto), relogio=lambda: 0.0)

    def test_avisa_uma_vez_ao_parar_e_uma_vez_ao_voltar(self):
        self.monitor.receber_status(NORMAL)
        for _ in range(3):  # o heartbeat repete o mesmo valor
            self.monitor.receber_status(NORMAL | SEM_MOVIMENTO)
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("parado há mais de 1 hora", self.avisos[0])
        self.assertTrue(self.monitor.retrato()["sem_movimento"])
        self.monitor.receber_status(NORMAL)
        self.monitor.receber_status(NORMAL)
        self.assertEqual(len(self.avisos), 2)
        self.assertIn("voltou a se mexer", self.avisos[1])
        self.assertFalse(self.monitor.retrato()["sem_movimento"])

    def test_falha_do_sensor_nao_vira_voltou_a_se_mexer(self):
        """Sem leitura, a placa apaga a marca de parado: nao e movimento."""
        self.monitor.receber_status(NORMAL | SEM_MOVIMENTO)
        self.monitor.receber_status(NORMAL | FALHA_SENSOR)
        self.assertFalse(any("voltou a se mexer" in a for a in self.avisos))
        self.assertTrue(self.monitor.falha_sensor)
        self.assertFalse(self.monitor.retrato()["sem_movimento"])

    def test_socorro_com_o_detector_parado_nao_se_perde(self):
        """Um gateway sem o bit 5 descartaria este byte inteiro, e o socorro junto."""
        self.monitor.receber_status(NORMAL | SEM_MOVIMENTO)
        self.monitor.receber_status(SOCORRO | SEM_MOVIMENTO)
        self.assertEqual(self.monitor.status, SOCORRO)
        self.assertTrue(any("SOCORRO" in a for a in self.avisos))

    def test_a_marca_nao_fecha_nem_abre_alerta(self):
        self.monitor.receber_status(ALTA)
        id_queda = self.monitor.id_queda
        self.monitor.receber_status(ALTA | SEM_MOVIMENTO)
        self.assertEqual(self.monitor.status, ALTA)
        self.assertEqual(self.monitor.id_queda, id_queda)
        self.assertEqual(len(self.historico.recentes()), 1)


def evento_em_bytes(numero, tipo, detalhe=0, idade_s=0, aproximada=False):
    """Um evento como a placa manda (firmware/src/registro_eventos.h)."""
    return bytes(
        [numero & 0xFF, numero >> 8, tipo, detalhe, idade_s & 0xFF, (idade_s >> 8) & 0xFF, idade_s >> 16, int(aproximada)]
    )


class TesteEventosDaPlaca(unittest.TestCase):
    """
    O que entrou em 21/11/2026: a placa guarda os eventos ate o gateway confirmar
    (caracteristica Eventos). Os que aconteceram sem conexao viram um resumo.
    """

    def setUp(self):
        self.pasta = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.pasta.cleanup)
        self.historico = Historico(Path(self.pasta.name) / "teste.db")
        self.avisos = []
        self.tempo = 0.0
        self.parede = 1_800_000_000.0
        self.monitor = Monitor(
            self.historico,
            lambda texto, *a, **k: self.avisos.append(texto),
            relogio=lambda: self.tempo,
            parede=lambda: self.parede,
        )

    def receber(self, *args, **kwargs):
        self.monitor.receber_evento(decodificar_evento(evento_em_bytes(*args, **kwargs)))

    def contar_guardados(self):
        with sqlite3.connect(self.historico.caminho) as banco:
            return banco.execute("SELECT COUNT(*) FROM eventos_placa").fetchone()[0]

    def test_decodifica_o_formato_do_firmware(self):
        evento = decodificar_evento(evento_em_bytes(300, 1, 2, 70000, aproximada=True))
        self.assertEqual(evento, {"numero": 300, "tipo": 1, "detalhe": 2, "idade_s": 70000, "aproximada": True})

    def test_recusa_o_que_nao_e_evento(self):
        self.assertIsNone(decodificar_evento(b"\x00\x00"))  # a antiga Vitals, de 2 bytes
        self.assertIsNone(decodificar_evento(evento_em_bytes(1, 0)))
        self.assertIsNone(decodificar_evento(evento_em_bytes(1, 9)))

    def test_todo_tipo_tem_texto(self):
        for tipo in range(1, 8):
            for detalhe in (0, 1, 2, 3):
                self.assertTrue(texto_evento({"tipo": tipo, "detalhe": detalhe}))

    def test_evento_na_hora_e_guardado_sem_aviso(self):
        self.receber(5, 1, 1, idade_s=1)
        self.tempo += 10
        self.monitor.verificar_eventos_atrasados()
        self.assertEqual(self.avisos, [])
        self.assertEqual(self.contar_guardados(), 1)

    def test_eventos_sem_conexao_viram_um_resumo_em_ordem(self):
        self.receber(8, 2, 0, idade_s=540)  # cancelado, 9 min atras
        self.receber(7, 1, 1, idade_s=600)  # possivel queda, 10 min atras
        self.monitor.verificar_eventos_atrasados()
        self.assertEqual(self.avisos, [], "espera a placa terminar de mandar")
        self.tempo += 3
        self.monitor.verificar_eventos_atrasados()
        self.assertEqual(len(self.avisos), 1)
        resumo = self.avisos[0]
        self.assertIn("sem contato com o gateway", resumo)
        self.assertLess(resumo.index("possível queda"), resumo.index("cancelado no botão"))
        self.assertNotIn("aproximados", resumo)
        self.monitor.verificar_eventos_atrasados()
        self.assertEqual(len(self.avisos), 1)

    def test_queda_pouco_antes_de_o_gateway_voltar_entra_no_resumo(self):
        """Bancada de 21/11: gateway fechado por menos de 1 min, com watchdog no meio."""
        self.receber(1, 7, 0, idade_s=50, aproximada=True)  # a gravacao ligou a placa
        self.receber(2, 1, 1, idade_s=40, aproximada=True)
        self.receber(3, 1, 2, idade_s=36, aproximada=True)
        self.receber(4, 2, 0, idade_s=30, aproximada=True)
        self.receber(5, 7, 1, idade_s=20)  # reiniciou pelo watchdog
        self.tempo += 3
        self.monitor.verificar_eventos_atrasados()
        resumo = self.avisos[0]
        for texto in ("possível queda", "queda (alta confiança)", "cancelado no botão", "watchdog", "aproximados"):
            self.assertIn(texto, resumo)
        self.assertNotIn("foi ligado", resumo)  # o liga comum, recente, nao e novidade

    def test_ligar_a_placa_nao_gera_resumo(self):
        self.receber(1, 7, 0, idade_s=14)  # o tempo de conectar depois de ligar
        self.tempo += 3
        self.monitor.verificar_eventos_atrasados()
        self.assertEqual(self.avisos, [])

    def test_evento_repetido_nao_entra_duas_vezes(self):
        """A placa manda de novo um evento cuja confirmacao se perdeu."""
        self.receber(7, 1, 1, idade_s=600)
        self.parede += 5
        self.receber(7, 1, 1, idade_s=605)
        self.tempo += 3
        self.monitor.verificar_eventos_atrasados()
        self.assertEqual(self.contar_guardados(), 1)
        self.assertEqual(self.avisos[0].count("possível queda"), 1)

    def test_numero_que_recomeca_depois_de_faltar_energia_nao_e_repetido(self):
        self.receber(1, 7, 0, idade_s=0)
        self.parede += 3600
        self.receber(1, 7, 0, idade_s=0)
        self.assertEqual(self.contar_guardados(), 2)

    def test_reinicio_pouco_depois_do_anterior_nao_e_repetido(self):
        """Bancada de 21/11/2026: o SW1 renumera do 1; 73 s depois nao e o mesmo evento."""
        self.receber(1, 7, 0, idade_s=28)
        self.parede += 73
        self.receber(1, 7, 0, idade_s=13)
        self.assertEqual(self.contar_guardados(), 2)

    def test_hora_aproximada_e_avisada(self):
        self.receber(3, 1, 2, idade_s=900, aproximada=True)
        self.tempo += 3
        self.monitor.verificar_eventos_atrasados()
        self.assertIn("Horários aproximados", self.avisos[0])


class TesteGatewayReaberto(unittest.TestCase):
    """
    O gateway fechado (Ctrl+C) e aberto de novo com uma queda aberta. Visto na
    bancada de 14/11/2026: antes, a queda ficava aberta para sempre no historico,
    e a mesma queda da placa virava um registro novo.
    """

    def setUp(self):
        self.pasta = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.pasta.cleanup)
        self.historico = Historico(Path(self.pasta.name) / "teste.db")
        self.tempo = 0.0
        self.monitor = self._abrir_gateway()
        self.monitor.receber_status(ALTA)
        self.id_queda = self.monitor.id_queda
        self.historico.registrar_envio(self.id_queda, 800)  # o aviso tinha saido

    def _abrir_gateway(self):
        """Um processo novo do gateway sobre o mesmo banco."""
        self.avisos = []
        return Monitor(
            self.historico,
            lambda texto, id_botao=None, medir_envio=False: self.avisos.append((texto, id_botao, medir_envio)),
            relogio=lambda: self.tempo,
        )

    def _textos(self):
        return [texto for texto, _, _ in self.avisos]

    def test_placa_ainda_em_alerta_continua_a_mesma_queda(self):
        monitor = self._abrir_gateway()
        self.assertEqual(monitor.status, ALTA)
        monitor.receber_status(ALTA)
        self.assertEqual(self.avisos, [])  # os cuidadores ja tinham sido avisados
        self.assertEqual(len(self.historico.recentes()), 1)
        monitor.receber_status(NORMAL | CANCELADO)
        queda = self.historico.recentes()[0]
        self.assertEqual(queda["id"], self.id_queda)
        self.assertIsNotNone(queda["reconhecida_em"])

    def test_botao_apertado_com_o_gateway_fechado_fecha_a_queda(self):
        monitor = self._abrir_gateway()
        monitor.receber_status(NORMAL | CANCELADO)
        self.assertIn("Alerta cancelado", self._textos()[-1])
        self.assertIsNotNone(self.historico.recentes()[0]["reconhecida_em"])
        self.assertEqual(monitor.status, NORMAL)

    def test_placa_reiniciada_com_o_gateway_fechado_avisa_o_reinicio(self):
        monitor = self._abrir_gateway()
        monitor.receber_status(NORMAL)
        self.assertIn("reiniciou", self._textos()[-1])
        self.assertIsNotNone(self.historico.recentes()[0]["reinicio_em"])

    def test_aviso_que_nao_saiu_e_repetido_com_o_botao(self):
        self.historico.registrar_envio(self.id_queda, None)  # ficou na fila ao fechar
        monitor = self._abrir_gateway()
        monitor.receber_status(ALTA)
        self.assertEqual(len(self.avisos), 1)
        texto, id_botao, medir_envio = self.avisos[0]
        self.assertIn("queda detectada", texto)
        self.assertEqual(id_botao, self.id_queda)
        self.assertTrue(medir_envio)
        self.assertEqual(len(self.historico.recentes()), 1)

    def test_cuidador_ciente_continua_valendo(self):
        self.monitor.reconhecer_cuidador(self.id_queda, "Ana")
        monitor = self._abrir_gateway()
        monitor.receber_status(ALTA)
        self.assertTrue(monitor.ajuda_a_caminho())  # o LED8 continua aceso
        self.tempo += ESCALONAMENTO_S
        monitor.verificar_lembretes()
        self.assertFalse(any("LEMBRETE" in t for t in self._textos()))

    def test_sem_cuidador_ciente_os_lembretes_continuam(self):
        monitor = self._abrir_gateway()
        monitor.receber_status(ALTA)
        self.tempo += ESCALONAMENTO_S
        monitor.verificar_lembretes()
        self.assertIn("LEMBRETE", self._textos()[-1])
        self.assertEqual(self.avisos[-1][1], self.id_queda)

    def test_placa_com_nivel_menor_reiniciou_e_tem_queda_nova(self):
        monitor = self._abrir_gateway()
        monitor.receber_status(POSSIVEL)
        quedas = self.historico.recentes()
        self.assertEqual(len(quedas), 2)
        self.assertIsNotNone(quedas[1]["reinicio_em"])  # a antiga
        self.assertEqual(quedas[0]["confianca"], POSSIVEL)  # a nova
        self.assertIn("reiniciou", self._textos()[0])
        self.assertIn("possível queda", self._textos()[1])

    def test_queda_ja_encerrada_nao_e_retomada(self):
        self.monitor.receber_status(NORMAL | CANCELADO)
        monitor = self._abrir_gateway()
        self.assertEqual(monitor.status, NORMAL)
        monitor.receber_status(NORMAL | CANCELADO)
        self.assertEqual(self.avisos, [])

    def test_so_a_queda_mais_recente_e_retomada(self):
        # Uma queda aberta antiga, deixada por um gateway sem esta correcao.
        self.monitor.receber_status(NORMAL | CANCELADO)
        antiga = self.historico.abrir(ALTA)
        self.historico.abrir(POSSIVEL)
        self.historico.reconhecer(antiga + 1)
        monitor = self._abrir_gateway()
        self.assertEqual(monitor.status, NORMAL)

    def test_retomada_vale_so_para_a_primeira_leitura(self):
        monitor = self._abrir_gateway()
        monitor.receber_status(ALTA)
        monitor.receber_status(POSSIVEL)  # depois disso, menor nao rebaixa, como sempre
        self.assertEqual(monitor.status, ALTA)
        self.assertEqual(len(self.historico.recentes()), 1)


def resposta(codigo, corpo=None):
    """Imita o requests.Response no que a FilaTelegram usa."""

    def levantar():
        if codigo >= 400:
            raise requests.HTTPError(f"HTTP {codigo}")

    return SimpleNamespace(status_code=codigo, json=lambda: corpo or {}, raise_for_status=levantar)


class TesteFilaTelegram(unittest.TestCase):
    """O envio ao Telegram, com as respostas da rede simuladas e sem esperar de verdade."""

    def setUp(self):
        self.pasta = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.pasta.cleanup)
        self.esperas = []
        self.respostas = []

    def enviar(self, *respostas):
        """Entrega uma mensagem com estas respostas, na ordem, e devolve se conseguiu."""
        self.respostas = list(respostas)

        def postar(*_args, **_kwargs):
            atual = self.respostas.pop(0)
            if isinstance(atual, Exception):
                raise atual
            return atual

        self.fila = FilaTelegram(Historico(Path(self.pasta.name) / "teste.db"), postar, self.esperas.append)
        return self.fila._enviar_para(CHAT_IDS[0], "ALERTA", None)

    def test_insiste_ate_a_internet_voltar(self):
        erro = requests.ConnectionError("sem rede")
        self.assertTrue(self.enviar(erro, erro, erro, resposta(200)))
        self.assertEqual(self.esperas, [2, 4, 8])
        self.assertTrue(self.fila.ultimo_envio_falhou)

    def test_espera_entre_tentativas_tem_teto(self):
        erro = requests.Timeout("lento")
        self.assertTrue(self.enviar(*[erro] * 8, resposta(200)))
        self.assertEqual(max(self.esperas), ESPERA_MAXIMA_S)

    def test_erro_do_servidor_tambem_e_repetido(self):
        self.assertTrue(self.enviar(resposta(502), resposta(200)))
        self.assertEqual(len(self.esperas), 1)

    def test_respeita_o_retry_after_do_limite_de_envio(self):
        limite = resposta(429, {"ok": False, "parameters": {"retry_after": 7}})
        self.assertTrue(self.enviar(limite, resposta(200)))
        self.assertEqual(self.esperas, [7])

    def test_desiste_quando_o_telegram_recusa(self):
        self.assertFalse(self.enviar(resposta(401)))
        self.assertEqual(self.esperas, [])


class ClienteFalso:
    """Imita o BleakClient no que sincronizar_ajuda usa."""

    def __init__(self, falhar=False):
        self.escritas = []
        self.falhar = falhar

    async def write_gatt_char(self, uuid, dados, response):
        if self.falhar:
            raise OSError("link caiu")
        self.escritas.append((uuid, bytes(dados), response))


class TesteAjudaACaminho(unittest.TestCase):
    def sincronizar(self, cliente, desejado, na_placa):
        return asyncio.run(sincronizar_ajuda(cliente, desejado, na_placa))

    def test_cada_conexao_comeca_gravando_o_estado_atual(self):
        cliente = ClienteFalso()
        self.assertFalse(self.sincronizar(cliente, False, None))
        self.assertEqual(cliente.escritas, [(ALERT_LEVEL_UUID, b"\x00", False)])

    def test_so_grava_quando_muda(self):
        cliente = ClienteFalso()
        self.assertTrue(self.sincronizar(cliente, True, False))
        self.assertTrue(self.sincronizar(cliente, True, True))
        self.assertEqual(cliente.escritas, [(ALERT_LEVEL_UUID, b"\x01", False)])

    def test_falha_na_escrita_nao_derruba_a_conexao(self):
        self.assertTrue(self.sincronizar(ClienteFalso(falhar=True), True, False))


class Parar(Exception):
    """Interrompe o laco infinito do terminal da placa nos testes."""


class SerialFalsa:
    """Imita a serial.Serial: entrega os pedacos na ordem e depois cai, como um cabo tirado."""

    def __init__(self, pedacos):
        self.pedacos = list(pedacos)

    def __call__(self, porta, baud, timeout):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *erro):
        return False

    def read(self, _tamanho):
        if not self.pedacos:
            raise terminal_placa.serial.SerialException("porta sumiu")
        return self.pedacos.pop(0)


class TesteTerminalPlaca(unittest.TestCase):
    """O terminal serial da placa lido pelo gateway, sem placa."""

    def test_acha_a_kitprog3_e_ignora_as_outras_portas(self):
        portas = [
            SimpleNamespace(device="COM4", vid=None, description="Serial por link Bluetooth"),
            SimpleNamespace(device="COM5", vid=0x04B4, description="KitProg3 USB-UART (COM5)"),
        ]
        self.assertEqual(terminal_placa.achar_porta(portas), "COM5")
        self.assertIsNone(terminal_placa.achar_porta(portas[:1]))

    def test_linha_partida_entre_leituras_e_juntada(self):
        linhas, resto = terminal_placa.separar_linhas(b"", b"Conec")
        self.assertEqual((linhas, resto), ([], b"Conec"))
        linhas, resto = terminal_placa.separar_linhas(resto, b"tado. Conn ID 32768\r\n[diag")
        self.assertEqual(linhas, [b"Conectado. Conn ID 32768\r"])
        self.assertEqual(resto, b"[diag")

    def test_limpeza_das_linhas(self):
        self.assertEqual(terminal_placa.limpar(b"   [diag] pico=7109 mg\r"), ("   [diag] pico=7109 mg", True))
        self.assertEqual(terminal_placa.limpar(b"[E1] 1000 2000"), ("[E1] 1000 2000", False))
        self.assertFalse(terminal_placa.limpar(b"[BRUTO] 1 2 3 4")[1])
        self.assertFalse(terminal_placa.limpar(b"\xff\xfe\xfd\xfc*** Pro")[1])  # lixo do reset
        self.assertEqual(terminal_placa.limpar(b"\r"), ("", False))

    def test_grava_tudo_com_horario_e_mostra_so_o_que_interessa(self):
        pasta = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(pasta.cleanup)
        caminho = Path(pasta.name) / "placa.log"
        mostrado = []
        falsa = SerialFalsa([">>> QUEDA DETECTADA (alta confiança)\r\n[E2] 0 50".encode(), b"0000\r\n", b""])
        original = terminal_placa.serial.Serial
        terminal_placa.serial.Serial = falsa
        self.addCleanup(setattr, terminal_placa.serial, "Serial", original)

        def dormir(_segundos):
            raise Parar

        with self.assertRaises(Parar):
            terminal_placa.ouvir(caminho, mostrado.append, porta_fixa="COM5", dormir=dormir)

        gravado = caminho.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(gravado), 2)
        self.assertRegex(gravado[0], r"^\[\d\d/\d\d/\d{4} \d\d:\d\d:\d\d\.\d{3}\] >>> QUEDA")
        self.assertTrue(gravado[1].endswith("[E2] 0 500000"))
        self.assertIn("placa › >>> QUEDA DETECTADA (alta confiança)", mostrado)
        self.assertFalse(any("[E2]" in m for m in mostrado))
        self.assertIn("indisponível", mostrado[-1])  # o cabo caiu e foi avisado

    def test_horario_do_log_e_aceito_pelo_analisador(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "medicao"))
        self.addCleanup(sys.path.pop, 0)
        import analisar_log

        linha = "[14/11/2026 10:30:00.123] [E1] 1000 2000"
        self.assertEqual(analisar_log.HORARIO_TERA_TERM.sub("", linha, count=1), "[E1] 1000 2000")


if __name__ == "__main__":
    unittest.main()
