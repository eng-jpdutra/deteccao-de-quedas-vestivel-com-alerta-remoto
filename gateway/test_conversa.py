"""
Arquivo   : test_conversa.py
Descricao : Testa o que o painel mostra da conversa com os cuidadores, sem Telegram
            de verdade: a entrega de cada aviso a cada cuidador (inclusive quando
            chega a um e falha para outro), o que os cuidadores escrevem, o toque no
            "Estou ciente", o cadastro com nome e foto e a escuta do Telegram que so
            vai ao log quando a falha dura.

Execucao  : cd gateway; python -m unittest test_conversa -v
"""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import gateway
from cuidadores import Cuidadores
from gateway import POSSIVEL, FalhasSeguidas, FilaTelegram, Historico, Monitor, criar_painel, motivo_legivel

ANA, CARLOS = "111", "222"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
PAINEL = {"X-Painel": "1"}


def resposta(codigo, corpo=None):
    """Resposta HTTP falsa, como a do requests."""
    return SimpleNamespace(status_code=codigo, json=lambda: corpo or {}, raise_for_status=lambda: None)


class Base(unittest.TestCase):
    """Dois cuidadores cadastrados (Ana e Carlos) e um banco novo em pasta temporaria."""

    def setUp(self):
        self.pasta = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.pasta.cleanup)
        self.caminho = Path(self.pasta.name)
        patcher = mock.patch.object(gateway, "CHAT_IDS", [ANA, CARLOS])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.historico = Historico(self.caminho / "teste.db")
        self.cuidadores = Cuidadores(self.caminho / "dados", [ANA, CARLOS])
        self.avisos = []
        self.monitor = Monitor(
            self.historico,
            lambda texto, id_botao=None, medir_envio=False: self.avisos.append(texto),
            cuidadores=self.cuidadores,
        )


class TesteEntregaPorCuidador(Base):
    def fila(self, respostas_por_chat):
        """Fila com o Telegram simulado: cada chat recebe a resposta do dicionario."""

        def postar(_url, data=None, **_kwargs):
            return respostas_por_chat[data["chat_id"]]

        return FilaTelegram(self.historico, postar, lambda s: None)

    def test_chega_para_um_e_falha_para_outro(self):
        bloqueado = resposta(403, {"description": "Forbidden: bot was blocked by the user"})
        fila = self.fila({ANA: resposta(200), CARLOS: bloqueado})
        id_queda = self.historico.abrir(POSSIVEL)
        fila._tratar("AVISO: possível queda", id_queda, False, 0.0, None)

        self.assertTrue(fila.ultimo_envio_falhou)
        entregas = self.historico.recentes()[0]["entregas"]
        self.assertEqual(entregas[ANA]["estado"], "enviado")
        self.assertEqual(entregas[CARLOS], {"estado": "falhou", "motivo": "bloqueou o bot"})
        mensagem = self.historico.conversa()[-1]
        self.assertEqual((mensagem["tipo"], mensagem["texto"]), ("bot", "AVISO: possível queda"))
        self.assertEqual(len(mensagem["entregas"]), 2)

    def test_situacao_separa_o_cuidador_que_recusou_da_falta_de_internet(self):
        bloqueado = resposta(403, {"description": "Forbidden: bot was blocked by the user"})
        fila = self.fila({ANA: resposta(200), CARLOS: bloqueado})
        fila._tratar("aviso", None, False, 0.0, None)
        self.assertEqual(fila.situacao(), {"insistindo": False, "recusas": [{"chat_id": CARLOS, "motivo": "bloqueou o bot"}]})
        # Carlos desbloqueou: a proxima mensagem chega aos dois e a recusa some.
        fila.postar = lambda _url, data=None, **_k: resposta(200)
        fila._tratar("outro", None, False, 0.0, None)
        self.assertEqual(fila.situacao()["recusas"], [])

    def test_insiste_sem_internet_e_o_painel_sabe(self):
        vistos = []
        tentativas = iter([gateway.requests.ConnectionError(), gateway.requests.ConnectionError()])

        def postar(_url, data=None, **_kwargs):
            erro = next(tentativas, None)
            if erro is not None:
                raise erro
            return resposta(200)

        fila = FilaTelegram(self.historico, postar, lambda s: vistos.append(fila.situacao()["insistindo"]))
        fila._tratar("aviso", None, False, 0.0, None)
        self.assertEqual(vistos, [True, True])  # insistindo enquanto esperava para tentar de novo
        self.assertFalse(fila.situacao()["insistindo"])

    def test_um_aviso_que_chegou_vale_mais_que_um_lembrete_que_falhou(self):
        id_queda = self.historico.abrir(POSSIVEL)
        self.fila({ANA: resposta(200), CARLOS: resposta(200)})._tratar("aviso", id_queda, False, 0.0, None)
        recusa = resposta(400, {"description": "Bad Request: chat not found"})
        self.fila({ANA: recusa, CARLOS: resposta(200)})._tratar("lembrete", id_queda, False, 0.0, None)
        self.assertEqual(self.historico.recentes()[0]["entregas"][ANA]["estado"], "enviado")

    def test_falha_ao_anotar_a_conversa_nao_impede_o_alerta(self):
        enviados = []

        def postar(_url, data=None, **_kwargs):
            enviados.append(data["chat_id"])
            return resposta(200)

        fila = FilaTelegram(self.historico, postar, lambda s: None)
        with mock.patch.object(self.historico, "registrar_mensagem", side_effect=OSError("disco cheio")):
            fila._tratar("ALERTA", None, False, 0.0, None)
        self.assertEqual(enviados, [ANA, CARLOS])
        self.assertFalse(fila.ultimo_envio_falhou)

    def test_motivos_conhecidos_ficam_em_portugues(self):
        self.assertEqual(motivo_legivel(403, "Forbidden: user is deactivated"), "conta do Telegram desativada")
        self.assertEqual(motivo_legivel(401, "Unauthorized"), "token do bot recusado")
        self.assertIn("HTTP 400", motivo_legivel(400, "Bad Request: message is too long"))


class TesteMensagensDosCuidadores(Base):
    def test_texto_de_cuidador_cadastrado_vai_para_a_conversa(self):
        mensagem = {"chat": {"id": int(ANA)}, "from": {"first_name": "Ana"}, "text": "Estou indo!"}
        self.assertTrue(gateway.tratar_mensagem(self.monitor, mensagem))
        guardada = self.historico.conversa()[-1]
        self.assertEqual((guardada["tipo"], guardada["texto"], guardada["chat_id"]), ("cuidador", "Estou indo!", ANA))
        self.assertEqual(self.cuidadores.nome(ANA), "Ana")  # o nome do Telegram fica aprendido

    def test_texto_de_estranho_nao_e_guardado(self):
        mensagem = {"chat": {"id": 999}, "from": {"first_name": "Estranho"}, "text": "oi"}
        self.assertFalse(gateway.tratar_mensagem(self.monitor, mensagem))
        self.assertEqual(self.historico.conversa(), [])

    def test_foto_sem_legenda_aparece_como_mensagem_sem_texto(self):
        gateway.tratar_mensagem(self.monitor, {"chat": {"id": int(CARLOS)}, "from": {}, "photo": [{}]})
        self.assertIn("sem texto", self.historico.conversa()[-1]["texto"])

    def test_toque_marca_o_cuidador_certo_e_usa_o_nome_cadastrado(self):
        self.cuidadores.salvar(CARLOS, "Carlos (filho)")
        self.monitor.receber_status(POSSIVEL)
        consulta = {
            "message": {"chat": {"id": int(CARLOS)}},
            "from": {"first_name": "Cadu"},
            "data": f"ciente:{self.monitor.id_queda}",
        }
        self.assertEqual(gateway.tratar_toque(self.monitor, consulta), "Confirmado. Obrigado.")
        queda = self.historico.recentes()[0]
        self.assertEqual((queda["ciente_por"], queda["ciente_chat"]), ("Carlos (filho)", CARLOS))
        toque = self.historico.conversa()[-1]
        self.assertEqual((toque["tipo"], toque["chat_id"]), ("toque", CARLOS))

    def test_toque_recusado_fica_com_o_motivo(self):
        consulta = {"message": {"chat": {"id": int(ANA)}}, "from": {"first_name": "Ana"}, "data": "ciente:42"}
        gateway.tratar_toque(self.monitor, consulta)
        self.assertIn("já foi encerrado", self.historico.conversa()[-1]["texto"])

    def test_versao_muda_a_cada_novidade(self):
        antes = self.historico.versao_conversa
        self.historico.registrar_mensagem("bot", "oi")
        self.assertGreater(self.historico.versao_conversa, antes)


class TesteCadastroDosCuidadores(Base):
    def painel(self):
        fila = SimpleNamespace(ultimo_envio_falhou=False)
        return criar_painel(self.monitor, self.historico, fila, cuidadores=self.cuidadores).test_client()

    def test_lista_segue_os_chats_do_settings(self):
        self.assertEqual([c["chat_id"] for c in self.cuidadores.lista()], [ANA, CARLOS])
        self.assertIsNone(self.cuidadores.salvar("333", "Intruso"))

    def test_nome_e_foto_pelo_painel(self):
        cliente = self.painel()
        resposta_nome = cliente.post(f"/api/cuidadores/{ANA}", json={"nome": "Ana (mãe)"}, headers=PAINEL)
        self.assertEqual(resposta_nome.get_json()["cuidadores"][0]["nome"], "Ana (mãe)")
        foto = cliente.post(f"/api/cuidadores/{ANA}/foto", data=PNG, headers=PAINEL, content_type="image/png")
        self.assertIsNotNone(foto.get_json()["cuidadores"][0]["foto_versao"])
        lida = cliente.get(f"/api/cuidadores/{ANA}/foto")
        self.assertEqual((lida.status_code, lida.data), (200, PNG))
        self.assertEqual(lida.headers["Cache-Control"], "no-store")
        lida.close()  # no Windows, o arquivo aberto nao pode ser apagado
        cliente.delete(f"/api/cuidadores/{ANA}/foto", headers=PAINEL)
        self.assertEqual(cliente.get(f"/api/cuidadores/{ANA}/foto").status_code, 404)

    def test_telefone_pelo_painel(self):
        """O numero do botao de ligar para cada cuidador; sem o campo, o salvo fica."""
        cliente = self.painel()
        resposta = cliente.post(
            f"/api/cuidadores/{ANA}", json={"nome": "Ana", "telefone": " +55 (14) 99999-0000<b>"}, headers=PAINEL
        )
        self.assertEqual(resposta.get_json()["cuidadores"][0]["telefone"], "+55 (14) 99999-0000")
        so_nome = cliente.post(f"/api/cuidadores/{ANA}", json={"nome": "Ana (mãe)"}, headers=PAINEL)
        self.assertEqual(so_nome.get_json()["cuidadores"][0]["telefone"], "+55 (14) 99999-0000")
        self.assertEqual(self.cuidadores.lista()[1]["telefone"], "")

    def test_chat_desconhecido_e_arquivo_que_nao_e_foto_sao_recusados(self):
        cliente = self.painel()
        self.assertEqual(cliente.post("/api/cuidadores/333", json={"nome": "x"}, headers=PAINEL).status_code, 404)
        self.assertEqual(cliente.post("/api/cuidadores/333/foto", data=PNG, headers=PAINEL).status_code, 404)
        self.assertEqual(cliente.post("/api/cuidadores/../foto", data=PNG, headers=PAINEL).status_code, 404)
        self.assertEqual(cliente.post(f"/api/cuidadores/{ANA}/foto", data=b"MZ\x90", headers=PAINEL).status_code, 400)

    def test_alteracao_sem_o_cabecalho_do_painel_e_recusada(self):
        self.assertEqual(self.painel().post(f"/api/cuidadores/{ANA}", json={"nome": "x"}).status_code, 403)

    def test_estado_e_conversa_trazem_o_que_a_tela_usa(self):
        self.historico.registrar_mensagem("bot", "olá")
        cliente = self.painel()
        estado = cliente.get("/api/estado").get_json()
        self.assertEqual(len(estado["cuidadores"]), 2)
        self.assertEqual(estado["conversa_versao"], self.historico.versao_conversa)
        conversa = cliente.get("/api/conversa").get_json()
        self.assertEqual(conversa["mensagens"][-1]["texto"], "olá")


class TestePedidosPeloBot(Base):
    """Quem manda /start ao bot vira um pedido; aceito no painel, recebe os alertas."""

    BIA = "333"

    def start(self, chat=BIA, nome="Bia", tipo="private"):
        mensagem = {"chat": {"id": int(chat), "type": tipo}, "from": {"first_name": nome, "username": "bia_t"},
                    "text": "/start"}
        if gateway.tratar_mensagem(self.monitor, mensagem):
            return "guardada"
        return gateway.tratar_pedido(self.monitor, mensagem)

    def painel(self, fila=None):
        fila = fila or SimpleNamespace(ultimo_envio_falhou=False, enviar=lambda *a, **k: self.enviados.append((a, k)))
        self.enviados = []
        return criar_painel(self.monitor, self.historico, fila, cuidadores=self.cuidadores).test_client()

    def test_start_vira_pedido_e_o_bot_responde_uma_vez(self):
        self.assertIn("Recebi seu pedido", self.start())
        self.assertIsNone(self.start())  # insistir nao gera outra resposta
        pedido = self.cuidadores.pedidos()
        self.assertEqual([(p["chat_id"], p["nome_telegram"], p["usuario"]) for p in pedido], [(self.BIA, "Bia", "bia_t")])
        self.assertFalse(self.cuidadores.conhece(self.BIA))  # pedido nao recebe alerta
        self.assertEqual(self.historico.conversa(), [])

    def test_pedido_guarda_o_nome_completo_e_o_bot_chama_pelo_primeiro(self):
        mensagem = {"chat": {"id": int(self.BIA), "type": "private"},
                    "from": {"first_name": "Beatriz", "last_name": "Souza"}, "text": "/start"}
        self.assertIn("Olá, Beatriz!", gateway.tratar_pedido(self.monitor, mensagem))
        self.assertEqual(self.cuidadores.pedidos()[0]["nome_telegram"], "Beatriz Souza")

    def test_grupo_e_cuidador_ja_cadastrado_nao_pedem(self):
        self.assertIsNone(self.start(chat="-100", tipo="group"))
        self.assertEqual(self.start(chat=ANA), "guardada")
        self.assertEqual(self.cuidadores.pedidos(), [])

    def test_pedidos_em_aberto_tem_limite(self):
        for chat in range(400, 400 + gateway_limite()):
            self.assertIsNotNone(self.start(chat=str(chat)))
        self.assertIsNone(self.start(chat="999"))
        self.assertEqual(len(self.cuidadores.pedidos()), gateway_limite())

    def test_aceito_no_painel_recebe_o_proximo_alerta_e_pode_tocar_ciente(self):
        self.start()
        cliente = self.painel()
        self.assertEqual(len(cliente.get("/api/estado").get_json()["pedidos"]), 1)
        resposta_aceite = cliente.post(f"/api/cuidadores/pedidos/{self.BIA}/aceitar", headers=PAINEL).get_json()
        self.assertEqual(resposta_aceite["pedidos"], [])
        novo = resposta_aceite["cuidadores"][-1]
        self.assertEqual((novo["chat_id"], novo["nome_telegram"], novo["removivel"]), (self.BIA, "Bia", True))
        (texto,), opcoes = self.enviados[0]
        self.assertIn("Pronto, Bia!", texto)
        # Sem telefone ainda: as boas-vindas mantem o botao de compartilhar.
        self.assertEqual(opcoes, {"para": self.BIA, "teclado": gateway.TECLADO_TELEFONE})

        enviados = []
        fila = FilaTelegram(self.historico, lambda _u, data=None, **_k: enviados.append(data["chat_id"]) or resposta(200),
                            lambda s: None, destinos=self.cuidadores.chat_ids)
        fila._tratar("ALERTA", None, False, 0.0, None)
        self.assertEqual(enviados, [ANA, CARLOS, self.BIA])

        self.monitor.receber_status(POSSIVEL)
        consulta = {"message": {"chat": {"id": int(self.BIA)}}, "from": {"first_name": "Bia"},
                    "data": f"ciente:{self.monitor.id_queda}"}
        self.assertEqual(gateway.tratar_toque(self.monitor, consulta), "Confirmado. Obrigado.")

    def test_sem_a_biblioteca_ou_sem_o_bot_nao_ha_qr_code(self):
        cliente = self.painel()
        self.monitor.usuario_bot = "detector_bot"
        with mock.patch.object(gateway, "segno", None):
            self.assertFalse(cliente.get("/api/estado").get_json()["qr"])
            self.assertEqual(cliente.get("/api/bot/qr.svg").status_code, 404)
        self.monitor.usuario_bot = None
        self.assertEqual(cliente.get("/api/bot/qr.svg").status_code, 404)

    @unittest.skipIf(gateway.segno is None, "segno nao instalada (pip install -r requirements.txt)")
    def test_qr_code_do_bot_em_svg(self):
        cliente = self.painel()
        self.monitor.usuario_bot = "detector_bot"
        self.assertTrue(cliente.get("/api/estado").get_json()["qr"])
        resposta_qr = cliente.get("/api/bot/qr.svg")
        self.assertEqual(resposta_qr.mimetype, "image/svg+xml")
        self.assertIn(b"<svg", resposta_qr.data)

    def test_recusado_some_sem_resposta(self):
        self.start()
        cliente = self.painel()
        self.assertEqual(cliente.post(f"/api/cuidadores/pedidos/{self.BIA}/recusar", headers=PAINEL).status_code, 200)
        self.assertEqual(self.cuidadores.pedidos(), [])
        self.assertFalse(self.cuidadores.conhece(self.BIA))
        self.assertEqual(self.enviados, [])
        self.assertEqual(cliente.post(f"/api/cuidadores/pedidos/{self.BIA}/aceitar", headers=PAINEL).status_code, 404)

    def test_remover_apaga_o_cadastro_e_os_fixos_ficam(self):
        self.start()
        self.cuidadores.aceitar(self.BIA)
        self.cuidadores.salvar(self.BIA, "Bia (vizinha)", "(14) 98888-0000")
        self.assertIsNone(self.cuidadores.salvar_foto(self.BIA, PNG))
        cliente = self.painel()
        self.assertEqual(cliente.delete(f"/api/cuidadores/{ANA}", headers=PAINEL).status_code, 404)
        resposta_remocao = cliente.delete(f"/api/cuidadores/{self.BIA}", headers=PAINEL)
        self.assertEqual([c["chat_id"] for c in resposta_remocao.get_json()["cuidadores"]], [ANA, CARLOS])
        self.assertEqual(list(self.caminho.joinpath("dados").glob(f"cuidador_{self.BIA}.*")), [])
        self.assertIn("não recebe mais", self.enviados[0][0][0])
        # Pedindo de novo, comeca do zero, sem o nome e o telefone de antes.
        self.assertIsNotNone(self.start())
        self.cuidadores.aceitar(self.BIA)
        self.assertEqual((self.cuidadores.lista()[-1]["nome"], self.cuidadores.lista()[-1]["telefone"]), ("", ""))

    def test_mensagem_para_um_chat_nao_mexe_no_estado_do_telegram(self):
        bloqueado = resposta(403, {"description": "Forbidden: bot was blocked by the user"})
        enviados = []

        def postar(_url, data=None, **_kwargs):
            enviados.append(data["chat_id"])
            return bloqueado

        fila = FilaTelegram(self.historico, postar, lambda s: None)
        fila._tratar("Você não recebe mais os alertas.", None, False, 0.0, None, self.BIA)
        self.assertEqual(enviados, [self.BIA])
        self.assertEqual(fila.situacao()["recusas"], [])
        self.assertFalse(fila.ultimo_envio_falhou)


class TesteFotoETelefoneDoTelegram(Base):
    """O telefone chega pelo botao de compartilhar; a foto, pela foto de perfil."""

    BIA = "333"

    def contato(self, chat, dono, numero="5514988880000"):
        return {"chat": {"id": int(chat), "type": "private"}, "from": {"id": int(chat), "first_name": "Bia"},
                "contact": {"phone_number": numero, "user_id": dono}}

    def test_telefone_do_pedido_vai_junto_no_aceite(self):
        self.cuidadores.pedir(self.BIA, "Bia")
        self.assertIn("junto do seu pedido", gateway.tratar_contato(self.monitor, self.contato(self.BIA, int(self.BIA))))
        self.assertEqual(self.cuidadores.pedidos()[0]["telefone"], "+55 (14) 98888-0000")
        self.cuidadores.aceitar(self.BIA)
        self.assertEqual(self.cuidadores.lista()[-1]["telefone"], "+55 (14) 98888-0000")

    def test_cuidador_que_compartilha_atualiza_o_telefone(self):
        resposta_bot = gateway.tratar_contato(self.monitor, self.contato(ANA, int(ANA), "+55 14 97777-0000"))
        self.assertIn("botão de ligar", resposta_bot)
        self.assertEqual(self.cuidadores.lista()[0]["telefone"], "+55 (14) 97777-0000")
        self.assertEqual(self.historico.conversa()[-1]["texto"], "(compartilhou o telefone)")

    def test_telefone_no_padrao_do_painel(self):
        from cuidadores import formatar_telefone

        casos = {"+5511912345678": "+55 (11) 91234-5678", "11912345678": "(11) 91234-5678",
                 "1433334444": "(14) 3333-4444", "+1 415 555 0100": "+1 415 555 0100", "123": "123"}
        for digitado, esperado in casos.items():
            self.assertEqual(formatar_telefone(digitado), esperado, digitado)

    def test_contato_de_outra_pessoa_e_ignorado(self):
        self.cuidadores.pedir(self.BIA, "Bia")
        resposta_bot = gateway.tratar_contato(self.monitor, self.contato(self.BIA, 999))
        self.assertIn("use o botão", resposta_bot)
        self.assertEqual(self.cuidadores.pedidos()[0]["telefone"], "")
        self.assertIsNone(gateway.tratar_contato(self.monitor, {"chat": {"id": 1}, "text": "oi"}))

    def test_boas_vindas_tiram_o_botao_de_compartilhar(self):
        enviados = []
        fila = FilaTelegram(self.historico, lambda _u, data=None, **_k: enviados.append(data) or resposta(200),
                            lambda s: None)
        fila._tratar("Pronto", None, False, 0.0, None, self.BIA)
        self.assertEqual(enviados[0]["reply_markup"], gateway.SEM_TECLADO)
        fila._tratar("ALERTA", 5, False, 0.0, None)
        self.assertIn("Estou ciente", enviados[1]["reply_markup"])

    def test_foto_de_perfil_vira_a_foto_do_cuidador(self):
        self.cuidadores.pedir(self.BIA, "Bia")
        self.cuidadores.aceitar(self.BIA)
        pedidos_http = []

        def pegar(url, params=None, **_k):
            pedidos_http.append(url.rsplit("/", 1)[-1])
            if url.endswith("getUserProfilePhotos"):
                tamanhos = [{"file_id": "p", "width": 160, "height": 160}, {"file_id": "m", "width": 640, "height": 640},
                            {"file_id": "g", "width": 1280, "height": 1280}]
                return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"result": {"photos": [tamanhos]}})
            if url.endswith("getFile"):
                self.assertEqual(params["file_id"], "m")  # o maior ate 640 px
                return SimpleNamespace(raise_for_status=lambda: None,
                                       json=lambda: {"result": {"file_path": "photos/f.jpg"}})
            return SimpleNamespace(raise_for_status=lambda: None, content=PNG)

        with mock.patch.object(gateway, "TOKEN", "token-de-teste"):
            self.assertTrue(gateway.trazer_foto_do_telegram(self.cuidadores, self.BIA, pegar))
            self.assertIsNotNone(self.cuidadores.lista()[-1]["foto_versao"])
            # Com foto (do painel ou do Telegram), nao busca de novo.
            self.assertFalse(gateway.trazer_foto_do_telegram(self.cuidadores, self.BIA, pegar))
        self.assertEqual(pedidos_http, ["getUserProfilePhotos", "getFile", "f.jpg"])

    def test_botao_do_painel_busca_a_foto_de_novo(self):
        chamadas = []

        def buscar(cuidadores, chat_id, forcar=False):
            chamadas.append((chat_id, forcar))
            return chat_id == ANA

        cliente = criar_painel(self.monitor, self.historico, SimpleNamespace(ultimo_envio_falhou=False),
                               cuidadores=self.cuidadores, foto_do_telegram=buscar).test_client()
        self.assertEqual(cliente.post(f"/api/cuidadores/{ANA}/foto-do-telegram", headers=PAINEL).status_code, 200)
        recusa = cliente.post(f"/api/cuidadores/{CARLOS}/foto-do-telegram", headers=PAINEL)
        self.assertIn("Privacidade", recusa.get_json()["erro"])
        self.assertEqual(cliente.post("/api/cuidadores/999/foto-do-telegram", headers=PAINEL).status_code, 404)
        self.assertEqual(chamadas, [(ANA, True), (CARLOS, True)])

    def test_sem_foto_visivel_ou_sem_rede_ficam_as_iniciais(self):
        self.cuidadores.pedir(self.BIA, "Bia")
        self.cuidadores.aceitar(self.BIA)
        sem_foto = lambda *_a, **_k: SimpleNamespace(raise_for_status=lambda: None,  # noqa: E731
                                                     json=lambda: {"result": {"photos": []}})

        def sem_rede(*_a, **_k):
            raise gateway.requests.ConnectionError()

        with mock.patch.object(gateway, "TOKEN", "token-de-teste"):
            self.assertFalse(gateway.trazer_foto_do_telegram(self.cuidadores, self.BIA, sem_foto))
            self.assertFalse(gateway.trazer_foto_do_telegram(self.cuidadores, self.BIA, sem_rede))
        self.assertIsNone(self.cuidadores.lista()[-1]["foto_versao"])


def gateway_limite():
    from cuidadores import LIMITE_PEDIDOS

    return LIMITE_PEDIDOS


class TesteEscutaQuieta(unittest.TestCase):
    def setUp(self):
        self.tempo = 0.0
        self.falhas = FalhasSeguidas(tolerancia_s=60, relogio=lambda: self.tempo)

    def test_tropeco_curto_nao_vai_ao_log(self):
        self.assertIsNone(self.falhas.falhou("ReadTimeout"))
        self.tempo = 5
        self.assertIsNone(self.falhas.falhou("ConnectionError"))
        self.assertIsNone(self.falhas.funcionou())

    def test_falha_longa_vai_ao_log_uma_vez_e_a_volta_tambem(self):
        self.falhas.falhou("ConnectionError")
        self.tempo = 65
        texto = self.falhas.falhou("ConnectionError")
        self.assertIn("há 1 min", texto)
        self.tempo = 70
        self.assertIsNone(self.falhas.falhou("ConnectionError"))
        self.tempo = 190
        self.assertIn("depois de 3 min", self.falhas.funcionou())
        self.assertIsNone(self.falhas.funcionou())


if __name__ == "__main__":
    unittest.main()
