"""
Arquivo   : test_servidor.py
Descricao : Testa o que foi feito para a VPS, sem rede e sem placa: o cadastro da
            pessoa monitorada, o login do painel, a rota da ponte, a foto no
            Telegram e a ponte entregando ao servidor de ponta a ponta.

Execucao  : cd gateway; python -m unittest -v      (roda este e o test_gateway)
"""

import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import requests
from werkzeug.security import generate_password_hash

import gateway
from gateway import ALTA, CANCELADO, LIMITE_PONTE_S, NORMAL, POSSIVEL, FilaTelegram, Historico, Monitor, criar_painel
from pessoa import Pessoa
from ponte import FilaPonte, Mensageiro, MonitorRemoto, endereco_inseguro
from servidor import opcoes_do_servidor_web
from settings import LIMITE_SEM_SINAL_S


# Os testes nao dependem de quem esta no settings.py (a lista fixa pode estar
# vazia): usam um chat proprio, posto no gateway durante o modulo inteiro.
CHAT_IDS = ["111222333"]
_lista_fixa = mock.patch.object(gateway, "CHAT_IDS", CHAT_IDS)


def setUpModule():
    _lista_fixa.start()


def tearDownModule():
    _lista_fixa.stop()

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100
TOKEN = "token-de-teste"
SENHA = "senha-de-teste"
PAINEL = {"X-Painel": "1"}


class Base(unittest.TestCase):
    def setUp(self):
        self.pasta = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.pasta.cleanup)
        self.caminho = Path(self.pasta.name)
        self.historico = Historico(self.caminho / "teste.db")
        self.pessoa = Pessoa(self.caminho / "dados")
        self.avisos = []
        self.fotos = []
        self.tempo = 0.0
        self.monitor = Monitor(
            self.historico,
            lambda texto, id_botao=None, medir_envio=False: self.avisos.append(texto),
            relogio=lambda: self.tempo,
            pessoa=self.pessoa,
            avisar_foto=self.fotos.append,
        )

    def painel(self, **opcoes):
        fila = SimpleNamespace(ultimo_envio_falhou=False)
        return criar_painel(self.monitor, self.historico, fila, self.pessoa, **opcoes).test_client()


class TestePessoa(Base):
    def test_cadastro_vazio_e_salvo(self):
        self.assertEqual(self.pessoa.dados()["nome"], "")
        self.assertIsNone(self.pessoa.nome())
        self.pessoa.salvar({"nome": "  Maria  ", "contato": "Ana (14) 99999-0000", "extra": "ignorado"})
        dados = self.pessoa.dados()
        self.assertEqual(dados["nome"], "Maria")
        self.assertNotIn("extra", dados)

    def test_ficha_e_salva_e_o_que_nao_veio_fica(self):
        self.pessoa.salvar({"nome": "Maria", "endereco": "Rua A, 1", "alergias": "dipirona", "acesso": "chave no 12"})
        self.pessoa.salvar({"nome": "Maria", "contato": "Ana"})  # painel antigo, sem a ficha
        dados = self.pessoa.dados()
        self.assertEqual((dados["endereco"], dados["alergias"], dados["acesso"]), ("Rua A, 1", "dipirona", "chave no 12"))
        self.assertEqual(dados["saude"], "")
        self.pessoa.salvar({"alergias": ""})  # apagar e mandar vazio
        self.assertEqual(self.pessoa.dados()["alergias"], "")

    def test_campos_sao_cortados_no_limite(self):
        self.pessoa.salvar({"nome": "x" * 500})
        self.assertEqual(len(self.pessoa.dados()["nome"]), 80)

    def test_foto_e_reconhecida_pelo_conteudo(self):
        self.assertIsNone(self.pessoa.salvar_foto(JPEG))
        self.assertEqual(self.pessoa.foto()[1], "image/jpeg")
        self.assertIsNone(self.pessoa.salvar_foto(PNG))  # troca, sem sobrar a antiga
        self.assertEqual(self.pessoa.foto()[1], "image/png")
        self.assertEqual(len(list((self.caminho / "dados").glob("foto.*"))), 1)

    def test_foto_invalida_ou_grande_e_recusada(self):
        self.assertIn("JPEG", self.pessoa.salvar_foto(b"<script>alert(1)</script>"))
        self.assertIn("5 MB", self.pessoa.salvar_foto(JPEG + b"0" * (5 * 1024 * 1024)))
        self.assertIsNone(self.pessoa.foto())


class TesteAlertaComPessoa(Base):
    def test_alerta_leva_nome_contato_e_foto(self):
        self.pessoa.salvar({"nome": "Maria", "contato": "Ana (14) 99999-0000"})
        self.pessoa.salvar_foto(JPEG)
        self.monitor.receber_status(ALTA)
        self.assertIn("Verifique Maria", self.avisos[0])
        self.assertIn("Contato de emergência: Ana (14) 99999-0000", self.avisos[0])
        self.assertEqual(len(self.fotos), 1)
        self.assertIn("Maria", self.fotos[0])

    def test_sem_cadastro_continua_generico_e_sem_foto(self):
        self.monitor.receber_status(POSSIVEL)
        self.assertIn("Verifique a pessoa monitorada", self.avisos[0])
        self.assertEqual(self.fotos, [])

    def test_foto_so_no_primeiro_aviso(self):
        self.pessoa.salvar_foto(JPEG)
        self.monitor.receber_status(POSSIVEL)
        self.monitor.receber_status(ALTA)
        self.assertEqual(len(self.fotos), 1)


class TesteFotoNoTelegram(unittest.TestCase):
    def setUp(self):
        self.pasta = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.pasta.cleanup)
        self.chamadas = []

    def postar(self, url, **opcoes):
        self.chamadas.append((url, opcoes))
        return SimpleNamespace(status_code=200, raise_for_status=lambda: None)

    def test_foto_vai_por_sendphoto_com_legenda(self):
        foto = Path(self.pasta.name) / "foto.jpg"
        foto.write_bytes(JPEG)
        fila = FilaTelegram(Historico(Path(self.pasta.name) / "t.db"), self.postar, lambda s: None)
        self.assertTrue(fila._enviar_para(CHAT_IDS[0], "Foto de Maria", None, foto))
        url, opcoes = self.chamadas[0]
        self.assertTrue(url.endswith("/sendPhoto"))
        self.assertEqual(opcoes["data"]["caption"], "Foto de Maria")
        self.assertEqual(opcoes["files"]["photo"][1], JPEG)

    def test_foto_que_sumiu_vira_texto(self):
        fila = FilaTelegram(Historico(Path(self.pasta.name) / "t.db"), self.postar, lambda s: None)
        self.assertTrue(fila._enviar_para(CHAT_IDS[0], "Foto de Maria", None, Path(self.pasta.name) / "nao.jpg"))
        url, opcoes = self.chamadas[0]
        self.assertTrue(url.endswith("/sendMessage"))
        self.assertEqual(opcoes["data"]["text"], "Foto de Maria")


class TesteLogin(Base):
    def setUp(self):
        super().setUp()
        self.cliente = self.painel(senha_hash=generate_password_hash(SENHA), chave_sessao="chave")

    def entrar(self, senha=SENHA):
        return self.cliente.post("/login", data={"senha": senha})

    def test_sem_login_nada_aparece(self):
        self.assertEqual(self.cliente.get("/").headers["Location"], "/login")
        self.assertEqual(self.cliente.get("/api/estado").status_code, 401)
        self.assertEqual(self.cliente.get("/api/pessoa").status_code, 401)
        self.assertEqual(self.cliente.get("/api/log").status_code, 401)

    def test_senha_errada_e_certa(self):
        self.assertIn("erro=senha", self.entrar("errada").headers["Location"])
        self.assertEqual(self.cliente.get("/api/estado").status_code, 401)
        self.assertEqual(self.entrar().headers["Location"], "/")
        self.assertEqual(self.cliente.get("/api/estado").status_code, 200)

    def test_bloqueia_depois_de_cinco_erros(self):
        for _ in range(5):
            self.entrar("errada")
        self.assertIn("erro=bloqueado", self.entrar().headers["Location"])  # nem a certa entra
        self.assertEqual(self.cliente.get("/api/estado").status_code, 401)

    def test_sair_encerra_a_sessao(self):
        self.entrar()
        self.cliente.post("/sair", headers=PAINEL)
        self.assertEqual(self.cliente.get("/api/estado").status_code, 401)

    def test_alteracao_sem_o_cabecalho_do_painel_e_recusada(self):
        self.entrar()
        self.assertEqual(self.cliente.post("/api/limpar-historico").status_code, 403)
        self.assertEqual(self.cliente.post("/api/limpar-historico", headers=PAINEL).status_code, 200)


class TesteCadastroPeloPainel(Base):
    def test_salvar_dados_e_foto(self):
        cliente = self.painel()
        resposta = cliente.post("/api/pessoa", json={"nome": "Maria", "contato": "Ana"}, headers=PAINEL)
        self.assertEqual(resposta.get_json()["nome"], "Maria")
        resposta = cliente.post("/api/pessoa/foto", data=PNG, headers=PAINEL, content_type="image/png")
        self.assertTrue(resposta.get_json()["tem_foto"])
        foto = cliente.get("/api/pessoa/foto")
        self.assertEqual(foto.mimetype, "image/png")
        self.assertEqual(foto.headers["Cache-Control"], "no-store")
        foto.close()
        self.assertFalse(cliente.delete("/api/pessoa/foto", headers=PAINEL).get_json()["tem_foto"])
        self.assertEqual(cliente.get("/api/pessoa/foto").status_code, 404)

    def test_arquivo_que_nao_e_foto_e_recusado(self):
        resposta = self.painel().post("/api/pessoa/foto", data=b"MZ\x90\x00", headers=PAINEL)
        self.assertEqual(resposta.status_code, 400)


class TesteRotaDaPonte(Base):
    def setUp(self):
        super().setUp()
        self.monitor.usar_ponte()
        self.cliente = self.painel(senha_hash=generate_password_hash(SENHA), chave_sessao="c", token_ponte=TOKEN)

    def enviar(self, eventos=(), linhas=(), token=TOKEN, agora=None):
        corpo = {"eventos": list(eventos), "linhas": list(linhas)}
        if agora is not None:
            corpo["agora"] = agora  # a hora da ponte no envio
        return self.cliente.post(
            "/api/ponte",
            json=corpo,
            headers={"Authorization": f"Bearer {token}"},
        )

    @staticmethod
    def ler_hora(texto):
        return datetime.strptime(texto, "%d/%m/%Y %H:%M:%S").timestamp()

    def test_relogio_da_casa_atrasado_nao_inventa_atraso(self):
        """Computador da casa 2 min atrasado: a queda de 5 s atras chega na hora."""
        desvio = -120
        agora_ponte = time.time() + desvio
        self.enviar([{"tipo": "status", "valor": ALTA, "em": agora_ponte - 5}], agora=agora_ponte)
        self.assertNotIn("atrasou", self.avisos[0])
        inicio = self.ler_hora(self.historico.recentes()[0]["inicio"])
        self.assertAlmostEqual(inicio, time.time() - 5, delta=2)  # na hora do servidor

    def test_relogio_da_casa_adiantado_ainda_mede_atraso_real(self):
        """Relogio da casa 3 min adiantado e internet fora por 10 min."""
        agora_ponte = time.time() + 180
        self.enviar([{"tipo": "status", "valor": ALTA, "em": agora_ponte - 600}], agora=agora_ponte)
        self.assertIn("há 10 min", self.avisos[0])
        inicio = self.ler_hora(self.historico.recentes()[0]["inicio"])
        self.assertAlmostEqual(inicio, time.time() - 600, delta=2)

    def test_evento_guardado_pela_placa_chega_pela_ponte(self):
        """A ponte manda o evento cru; o servidor guarda e, se veio atrasado, resume."""
        agora_ponte = time.time()
        bytes_evento = [7, 0, 1, 1, 0x58, 0x02, 0, 0]  # n. 7, possivel queda, 600 s de idade
        self.enviar([{"tipo": "evento", "bytes": bytes_evento, "em": agora_ponte}], agora=agora_ponte)
        self.enviar([{"tipo": "evento", "bytes": [1, 2, 3], "em": agora_ponte}], agora=agora_ponte)  # lixo
        self.enviar([{"tipo": "evento", "bytes": ["x"] * 8, "em": agora_ponte}], agora=agora_ponte)  # lixo
        self.tempo += gateway.RESUMO_ESPERA_S
        self.monitor.verificar_eventos_atrasados()
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("possível queda", self.avisos[0])

    def test_hora_do_envio_invalida_cai_na_comparacao_direta(self):
        queda_em = time.time() - 30
        for lixo in ("ontem", True, float("nan"), -5):
            instante, atraso = gateway.instante_da_ponte(queda_em, agora_ponte=lixo)
            self.assertIsNotNone(instante)
            self.assertAlmostEqual(atraso, 30, delta=2)

    def test_token_errado_e_recusado(self):
        self.assertEqual(self.enviar([{"tipo": "status", "valor": ALTA}], token="outro").status_code, 401)
        self.assertEqual(self.monitor.status, NORMAL)

    def test_ponte_nao_precisa_de_login_mas_precisa_do_token(self):
        self.assertEqual(self.enviar().status_code, 200)

    def test_eventos_em_ordem_com_a_hora_da_ponte(self):
        queda_em = time.time() - 30
        resposta = self.enviar([
            {"tipo": "conexao", "conectado": True},
            {"tipo": "status", "valor": POSSIVEL, "em": queda_em},
            {"tipo": "status", "valor": ALTA, "em": queda_em + 2},
        ])
        self.assertEqual(resposta.get_json(), {"ajuda": False})
        self.assertTrue(self.monitor.conectado)
        queda = self.historico.recentes()[0]
        esperado = datetime.fromtimestamp(queda_em).strftime("%d/%m/%Y %H:%M:%S")
        self.assertEqual(queda["inicio"], esperado)  # a hora da queda, nao a da entrega
        self.assertEqual(queda["confianca"], ALTA)
        self.assertNotIn("atrasou", self.avisos[0])  # 30 s ainda e "na hora"

    def test_hora_invalida_e_ignorada(self):
        for lixo in ("'; DROP TABLE quedas; --", True, float("nan"), time.time() + 3600, 0):
            self.assertEqual(gateway.instante_da_ponte(lixo), (None, 0.0))
        self.enviar([{"tipo": "status", "valor": ALTA, "em": "'; DROP TABLE quedas; --"}])
        self.assertRegex(self.historico.recentes()[0]["inicio"], r"^\d\d/\d\d/\d{4} \d\d:\d\d:\d\d$")

    def test_evento_atrasado_diz_quando_aconteceu(self):
        """Internet fora por 10 min: a queda e o cancelamento chegam juntos, e atrasados."""
        queda_em = time.time() - 600
        self.enviar([
            {"tipo": "status", "valor": ALTA, "em": queda_em},
            {"tipo": "status", "valor": NORMAL | CANCELADO, "em": queda_em + 20},
        ])
        quando = datetime.fromtimestamp(queda_em).strftime("%d/%m/%Y %H:%M:%S")
        self.assertIn(f"Aconteceu em {quando}, há 10 min", self.avisos[0])
        self.assertIn("Tudo bem", self.avisos[1])
        self.assertIn("atrasou", self.avisos[1])
        queda = self.historico.recentes()[0]
        fim = datetime.fromtimestamp(queda_em + 20).strftime("%d/%m/%Y %H:%M:%S")
        self.assertEqual(queda["reconhecida_em"], fim)  # a hora do botao, nao a da entrega

    def test_reenvio_do_mesmo_lote_nao_repete_a_queda(self):
        """A resposta se perdeu e a ponte mandou o lote de novo."""
        lote = [
            {"id": 1, "tipo": "status", "valor": ALTA, "em": time.time()},
            {"id": 2, "tipo": "status", "valor": NORMAL | CANCELADO, "em": time.time()},
        ]
        corpo = {"origem": "casa-da-maria", "eventos": lote, "linhas": []}
        cabecalhos = {"Authorization": f"Bearer {TOKEN}"}
        self.cliente.post("/api/ponte", json=corpo, headers=cabecalhos)
        self.cliente.post("/api/ponte", json=corpo, headers=cabecalhos)
        self.assertEqual(len(self.historico.recentes()), 1)
        self.assertEqual(len(self.avisos), 2)  # um alerta e um "Tudo bem", nao quatro
        # O numero vale por origem: outra ponte (fila recriada) recomeca do 1.
        corpo["origem"] = "fila-nova-123"
        corpo["eventos"] = lote[:1]
        self.cliente.post("/api/ponte", json=corpo, headers=cabecalhos)
        self.assertEqual(len(self.historico.recentes()), 2)

    def test_resposta_leva_o_ajuda_a_caminho(self):
        self.enviar([{"tipo": "status", "valor": ALTA}])
        self.monitor.reconhecer_cuidador(self.monitor.id_queda, "Ana")
        self.assertEqual(self.enviar().get_json(), {"ajuda": True})
        self.enviar([{"tipo": "status", "valor": NORMAL | CANCELADO}])
        self.assertEqual(self.enviar().get_json(), {"ajuda": False})

    def test_linhas_da_ponte_entram_no_log(self):
        self.enviar(linhas=["placa › >>> QUEDA DETECTADA (alta confiança)"])
        linhas, _ = gateway.linhas_desde(0)
        self.assertTrue(linhas[-1].endswith("placa › >>> QUEDA DETECTADA (alta confiança)"))

    def test_casa_muda_vira_aviso_proprio(self):
        self.enviar([{"tipo": "status", "valor": NORMAL}])
        self.tempo += LIMITE_SEM_SINAL_S + 1  # nem a placa nem a ponte deram noticia
        self.monitor.verificar_sinal()
        self.assertIn("computador da casa", self.avisos[-1])
        self.assertFalse(self.monitor.retrato()["ponte_online"])

    def test_casa_viva_e_placa_muda_e_o_aviso_de_sempre(self):
        self.enviar([{"tipo": "status", "valor": NORMAL}])
        self.tempo += LIMITE_SEM_SINAL_S + 1
        self.enviar()  # a ponte continua falando, mas sem nada da placa
        self.monitor.verificar_sinal()
        self.assertIn("sem sinal do detector", self.avisos[-1])
        self.assertTrue(self.monitor.retrato()["ponte_online"])

    def test_modo_local_nao_tem_ponte(self):
        local = Monitor(self.historico, lambda *a, **k: None)
        self.assertIsNone(local.retrato()["ponte_online"])
        self.assertGreater(LIMITE_SEM_SINAL_S, LIMITE_PONTE_S)


class TesteEventoNaPonte(unittest.TestCase):
    def test_evento_vai_cru_para_a_fila(self):
        guardados = []
        monitor = MonitorRemoto(SimpleNamespace(adicionar=guardados.append), parede=lambda: 123.0)
        monitor.receber_evento({"numero": 258, "tipo": 1, "detalhe": 2, "idade_s": 70000, "aproximada": True})
        self.assertEqual(guardados, [{"tipo": "evento", "bytes": [2, 1, 1, 2, 0x70, 0x11, 0x01, 1], "em": 123.0}])
        self.assertEqual(gateway.decodificar_evento(bytes(guardados[0]["bytes"]))["idade_s"], 70000)


class TestePonte(unittest.TestCase):
    """A ponte da casa, com o servidor simulado ou de verdade (Flask), sem rede."""

    def setUp(self):
        self.pasta = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.pasta.cleanup)
        self.fila = FilaPonte(Path(self.pasta.name) / "fila.db")
        self.remoto = MonitorRemoto(self.fila)

    def mensageiro(self, postar):
        return Mensageiro(self.fila, self.remoto, "http://servidor", TOKEN, postar, lambda s: None)

    def test_fila_guarda_em_ordem_e_sobrevive_a_reabrir(self):
        self.remoto.receber_status(POSSIVEL)
        self.remoto.receber_status(ALTA)
        reaberta = FilaPonte(Path(self.pasta.name) / "fila.db")
        valores = [dados["valor"] for _, dados in reaberta.pendentes()]
        self.assertEqual(valores, [POSSIVEL, ALTA])

    def test_servidor_fora_guarda_e_depois_entrega(self):
        self.remoto.receber_status(ALTA)

        def fora(*_a, **_k):
            raise requests.ConnectionError("sem internet")

        mensageiro = self.mensageiro(fora)
        mensageiro.guardar_linha("placa › >>> QUEDA")
        self.assertFalse(mensageiro.entregar_uma_vez())
        self.assertEqual(self.fila.tamanho(), 1)
        self.assertIn("placa › >>> QUEDA", mensageiro.linhas)

        recebido = []

        def ok(url, json, headers, timeout):
            recebido.append((url, json, headers))
            return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: {"ajuda": True})

        mensageiro.postar = ok
        self.assertTrue(mensageiro.entregar_uma_vez())
        url, corpo, cabecalhos = recebido[0]
        self.assertEqual(url, "http://servidor/api/ponte")
        self.assertEqual(cabecalhos["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(corpo["eventos"][0]["valor"], ALTA)
        self.assertEqual(self.fila.tamanho(), 0)
        self.assertTrue(self.remoto.ajuda_a_caminho())

    def test_numeros_nunca_se_repetem_e_a_origem_fica(self):
        """Com a fila vazia, um numero reaproveitado seria tomado por reenvio no servidor."""
        self.remoto.receber_status(ALTA)
        (primeiro, _), = self.fila.pendentes()
        self.fila.remover([primeiro])
        self.remoto.receber_status(NORMAL)
        (segundo, _), = self.fila.pendentes()
        self.assertGreater(segundo, primeiro)
        reaberta = FilaPonte(Path(self.pasta.name) / "fila.db")
        self.assertEqual(reaberta.origem, self.fila.origem)
        self.assertRegex(self.fila.origem, gateway.ORIGEM_PONTE)

    def test_lote_leva_origem_numero_e_hora(self):
        recebido = []

        def ok(url, json, headers, timeout):
            recebido.append(json)
            return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: {"ajuda": False})

        self.remoto.receber_status(ALTA)
        self.mensageiro(ok).entregar_uma_vez()
        corpo = recebido[0]
        self.assertEqual(corpo["origem"], self.fila.origem)
        self.assertIsInstance(corpo["eventos"][0]["id"], int)
        self.assertAlmostEqual(corpo["eventos"][0]["em"], time.time(), delta=5)
        self.assertAlmostEqual(corpo["agora"], time.time(), delta=5)  # para o servidor medir o atraso

    def test_linhas_da_ponte_ganham_prefixo(self):
        mensageiro = self.mensageiro(None)
        mensageiro.guardar_linha("Placa conectada")
        mensageiro.guardar_linha("placa › Tela atualizada (1256 ms)")
        self.assertEqual(list(mensageiro.linhas)[-2:], ["ponte › Placa conectada", "placa › Tela atualizada (1256 ms)"])

    def test_de_ponta_a_ponta_com_o_servidor(self):
        """Ponte -> rota /api/ponte do servidor de verdade -> Monitor -> historico."""
        pasta = Path(self.pasta.name)
        historico = Historico(pasta / "servidor.db")
        avisos = []
        monitor = Monitor(historico, lambda texto, *a, **k: avisos.append(texto), pessoa=Pessoa(pasta / "dados"))
        monitor.usar_ponte()
        servidor = criar_painel(
            monitor, historico, SimpleNamespace(ultimo_envio_falhou=False), token_ponte=TOKEN
        ).test_client()

        def postar(url, json, headers, timeout):
            resposta = servidor.post("/api/ponte", json=json, headers=headers)
            return SimpleNamespace(
                status_code=resposta.status_code,
                raise_for_status=lambda: None,
                json=resposta.get_json,
            )

        mensageiro = self.mensageiro(postar)
        self.remoto.marcar_conexao(True)
        self.remoto.receber_status(POSSIVEL)
        self.remoto.receber_status(ALTA)
        self.assertTrue(mensageiro.entregar_uma_vez())
        self.assertEqual(monitor.status, ALTA)
        self.assertIn("possível queda", avisos[0])
        self.assertIn("confirmada", avisos[1])

        monitor.reconhecer_cuidador(monitor.id_queda, "Ana")
        mensageiro.entregar_uma_vez()
        self.assertTrue(self.remoto.ajuda_a_caminho())  # o LED8 acenderia

        self.remoto.receber_status(NORMAL | CANCELADO)
        mensageiro.entregar_uma_vez()
        self.assertIsNotNone(historico.recentes()[0]["reconhecida_em"])
        self.assertFalse(self.remoto.ajuda_a_caminho())
        self.assertEqual(self.fila.tamanho(), 0)


class TesteRobustez(Base):
    """O que nao pode parar o gateway: erros no banco, no log e no Telegram."""

    def test_falha_ao_gravar_a_queda_nao_engole_o_alerta(self):
        with mock.patch.object(self.historico, "abrir", side_effect=gateway.sqlite3.OperationalError("locked")):
            with self.assertRaises(gateway.sqlite3.OperationalError):
                self.monitor.receber_status(ALTA)
        self.assertEqual(self.monitor.status, NORMAL)  # nada mudou: a repeticao ainda avisa
        self.monitor.receber_status(ALTA)  # o heartbeat seguinte, ou o reenvio da ponte
        self.assertIn("queda detectada", self.avisos[0])

    def test_fila_do_telegram_sobrevive_a_um_erro(self):
        enviados = []

        def postar(url, **opcoes):
            enviados.append(opcoes["data"]["text"])
            return SimpleNamespace(status_code=200, raise_for_status=lambda: None)

        historico = mock.Mock()
        historico.registrar_envio.side_effect = gateway.sqlite3.OperationalError("locked")
        fila = FilaTelegram(historico, postar, lambda s: None)
        fila.enviar("primeiro", id_botao=1, medir_envio=True)  # o banco falha depois de enviar
        fila.enviar("segundo")
        prazo = time.monotonic() + 5
        while len(enviados) < 2 and time.monotonic() < prazo:
            time.sleep(0.01)
        self.assertEqual(enviados, ["primeiro", "segundo"])

    def test_log_sobrevive_a_console_sem_acento_e_a_ouvinte_com_defeito(self):
        def quebrado(_texto):
            raise RuntimeError("ouvinte com defeito")

        gateway.ouvintes_do_log.append(quebrado)
        self.addCleanup(gateway.ouvintes_do_log.remove, quebrado)
        erro = UnicodeEncodeError("cp1252", "\U0001f475", 0, 1, "sem o caractere")
        with mock.patch("builtins.print", side_effect=[erro, None]) as impressao:
            gateway.log("Maria \U0001f475")
        self.assertEqual(impressao.call_count, 2)
        self.assertTrue(gateway.linhas_desde(0)[0][-1].endswith("Maria \U0001f475"))

    def test_botao_do_telegram_so_aceita_o_formato_certo(self):
        self.monitor.receber_status(ALTA)
        consulta = {"message": {"chat": {"id": CHAT_IDS[0]}}, "from": {"first_name": "Ana"}}
        for dado in ("ciente:²", "ciente:", "ciente:1 ", None, "outro:1"):
            self.assertEqual(gateway.tratar_toque(self.monitor, {**consulta, "data": dado}), "Botão desconhecido.")
        resposta = gateway.tratar_toque(self.monitor, {**consulta, "data": f"ciente:{self.monitor.id_queda}"})
        self.assertEqual(resposta, "Confirmado. Obrigado.")

    def test_painel_local_recusa_outro_endereco(self):
        """DNS rebinding: um site que passa a apontar para 127.0.0.1 chega com o Host dele."""
        cliente = self.painel(hosts_permitidos={"127.0.0.1:5000"})
        self.assertEqual(cliente.get("/api/estado", headers={"Host": "site-malicioso.com:5000"}).status_code, 400)
        self.assertEqual(cliente.get("/api/estado", headers={"Host": "127.0.0.1:5000"}).status_code, 200)

    def test_cabecalhos_de_seguranca(self):
        resposta = self.painel().get("/api/estado")
        self.assertEqual(resposta.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("frame-ancestors 'none'", resposta.headers["Content-Security-Policy"])


class TesteNaVps(Base):
    """O que muda com o servidor atras do Caddy, numa VPS."""

    def servidor_web(self, atras_de_proxy):
        """Sobe o painel no waitress de verdade, numa porta livre, e devolve o endereco."""
        from waitress.server import create_server

        app = criar_painel(
            self.monitor,
            self.historico,
            SimpleNamespace(ultimo_envio_falhou=False),
            self.pessoa,
            senha_hash=generate_password_hash(SENHA),
            chave_sessao="chave",
        )
        opcoes = opcoes_do_servidor_web("127.0.0.1", 0, atras_de_proxy)
        servidor = create_server(app, **opcoes)
        threading.Thread(target=servidor.run, daemon=True).start()
        self.addCleanup(servidor.close)
        return f"http://127.0.0.1:{servidor.effective_port}"

    def errar_senha(self, endereco, visitante):
        linhas = []
        gateway.ouvintes_do_log.append(linhas.append)
        self.addCleanup(gateway.ouvintes_do_log.remove, linhas.append)
        requests.post(
            endereco + "/login",
            data={"senha": "errada"},
            headers={"X-Forwarded-For": visitante},
            allow_redirects=False,
            timeout=5,
        )
        return [linha for linha in linhas if "Senha errada" in linha]

    def test_atras_do_proxy_o_bloqueio_conta_o_visitante_e_nao_o_proxy(self):
        endereco = self.servidor_web(atras_de_proxy=True)
        self.assertIn("203.0.113.9", self.errar_senha(endereco, "203.0.113.9")[0])
        for _ in range(4):
            self.errar_senha(endereco, "203.0.113.9")
        # O estranho ficou bloqueado; outra pessoa, de outro endereco, ainda entra.
        bloqueado = requests.post(
            endereco + "/login",
            data={"senha": SENHA},
            headers={"X-Forwarded-For": "203.0.113.9"},
            allow_redirects=False,
            timeout=5,
        )
        self.assertIn("erro=bloqueado", bloqueado.headers["Location"])
        dono = requests.post(
            endereco + "/login",
            data={"senha": SENHA},
            headers={"X-Forwarded-For": "198.51.100.7"},
            allow_redirects=False,
            timeout=5,
        )
        self.assertEqual(dono.headers["Location"], "/")

    def test_sem_proxy_o_cabecalho_de_um_estranho_nao_vale(self):
        """Exposto direto, quem acessa poderia inventar um endereco para fugir do bloqueio."""
        endereco = self.servidor_web(atras_de_proxy=False)
        linha = self.errar_senha(endereco, "203.0.113.9")[0]
        self.assertIn("127.0.0.1", linha)
        self.assertNotIn("203.0.113.9", linha)

    def test_configurar_funciona_sem_o_segredos_py(self):
        """
        Numa VPS nova nao ha segredos.py: e o --configurar que o cria. O servidor.py
        nao pode, ao ser carregado, depender de nada que leia esse arquivo.
        """
        origem = Path(__file__).resolve().parent
        for nome in ("servidor.py", "gateway.py", "pessoa.py", "settings.py", "terminal_placa.py"):
            shutil.copy(origem / nome, self.caminho / nome)
        programa = (
            "import getpass, servidor;"
            "getpass.getpass = lambda texto: 'senha-de-teste';"
            "servidor.configurar()"
        )
        feito = subprocess.run(
            [sys.executable, "-c", programa], cwd=self.caminho, capture_output=True, text=True, timeout=60
        )
        self.assertEqual(feito.returncode, 0, feito.stderr)
        gravado = (self.caminho / "segredos.py").read_text(encoding="utf-8")
        for nome in ("SENHA_PAINEL_HASH", "CHAVE_SESSAO", "TOKEN_PONTE"):
            self.assertIn(nome, gravado)
        self.assertNotIn("senha-de-teste", gravado)  # so o hash fica gravado

    def test_ponte_recusa_servidor_de_fora_sem_https(self):
        self.assertIsNone(endereco_inseguro("http://127.0.0.1:8000"))
        self.assertIsNone(endereco_inseguro("http://localhost:8000"))
        self.assertIsNone(endereco_inseguro("https://detector.exemplo.com.br"))
        self.assertIn("https", endereco_inseguro("http://detector.exemplo.com.br"))
        self.assertIn("http", endereco_inseguro("detector.exemplo.com.br"))


if __name__ == "__main__":
    unittest.main()
