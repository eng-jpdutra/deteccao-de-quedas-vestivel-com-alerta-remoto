"""
Arquivo   : cuidadores.py
Descricao : Cadastro dos cuidadores que recebem os alertas: quem recebe, e o nome,
            o telefone e a foto de cada um. Recebem os chats do Telegram listados em
            CHAT_IDS (settings.py), os "fixos", e os que pediram pelo bot e foram
            aceitos no painel.

Por que   : o Telegram identifica o cuidador por um numero (o chat_id). Com o nome
            e a foto, o painel mostra o rosto de cada cuidador e, em cada alerta,
            para quem o aviso saiu e para quem falhou. O "Estou ciente" tambem passa
            a usar o nome cadastrado. Sem cadastro, vale o primeiro nome que o
            proprio Telegram informa quando o cuidador toca no botao ou escreve.

Pedidos   : descobrir o chat_id de alguem e editar o settings.py nao e coisa que
            uma familia faca. Por isso, quem manda uma mensagem ao bot (o /start do
            Telegram) vira um pedido, que aparece no painel para ser aceito ou
            recusado. Qualquer pessoa pode achar um bot, entao ninguem passa a
            receber os alertas sem esse aceite, e os pedidos em aberto tem limite.

LGPD      : sao dados pessoais. Ficam so na pasta gateway/dados, fora do git, e o
            painel exige login quando roda fora do notebook. Remover um cuidador
            apaga o nome, o telefone e a foto dele.
"""

import json
import re
import threading
import time
from pathlib import Path

from pessoa import ASSINATURAS, TAMANHO_MAXIMO_FOTO, tipo_da_imagem

LIMITE_NOME = 60
LIMITE_TELEFONE = 30
LIMITE_PEDIDOS = 5  # pedidos em aberto; outros esperam algum ser aceito ou recusado
TELEFONE_PERMITIDO = re.compile(r"[^0-9+()\-. ]")  # o que sobra num numero digitado
USUARIO_PERMITIDO = re.compile(r"[^A-Za-z0-9_]")  # o @usuario do Telegram
CHAT_VALIDO = re.compile(r"^-?[0-9]{1,20}$")  # grupos tem chat_id negativo


def formatar_telefone(texto):
    """
    Numero brasileiro no padrao do painel: "+55 (11) 91234-5678", ou "(11)
    91234-5678" sem o codigo do pais. Outro formato (outro pais, ramal) fica como
    veio, so com os caracteres permitidos.
    """
    limpo = TELEFONE_PERMITIDO.sub("", str(texto or "")).strip()[:LIMITE_TELEFONE]
    digitos = re.sub(r"[^0-9]", "", limpo)
    pais = ""
    if re.fullmatch(r"55[0-9]{10,11}", digitos) and (limpo.startswith("+") or len(digitos) >= 12):
        pais, digitos = "+55 ", digitos[2:]
    elif limpo.startswith("+") or not re.fullmatch(r"[0-9]{10,11}", digitos):
        return limpo
    numero = digitos[2:]
    return f"{pais}({digitos[:2]}) {numero[:-4]}-{numero[-4:]}"


class Cuidadores:
    """
    Guarda o cadastro em gateway/dados: cuidadores.json (um item por chat; os
    aceitos no painel levam "adicionado"), pedidos.json e cuidador_<chat>.<ext>.
    """

    def __init__(self, pasta, chat_ids):
        self.pasta = Path(pasta)
        self.pasta.mkdir(parents=True, exist_ok=True)
        self.fixos = [str(chat) for chat in chat_ids if CHAT_VALIDO.match(str(chat))]
        self.trava = threading.RLock()

    @property
    def _arquivo(self):
        return self.pasta / "cuidadores.json"

    @property
    def _arquivo_pedidos(self):
        return self.pasta / "pedidos.json"

    def _ler(self, arquivo=None):
        """Um dos JSON inteiro; chamado com a trava."""
        try:
            salvos = json.loads((arquivo or self._arquivo).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return salvos if isinstance(salvos, dict) else {}

    def _gravar(self, salvos, arquivo=None):
        """Grava um dos JSON inteiro; chamado com a trava."""
        (arquivo or self._arquivo).write_text(json.dumps(salvos, ensure_ascii=False, indent=2), encoding="utf-8")

    def _todos(self, salvos):
        """Os fixos, na ordem do settings.py, e depois os aceitos, na ordem do aceite."""
        aceitos = [
            chat
            for chat, dados in salvos.items()
            if isinstance(dados, dict) and dados.get("adicionado") and CHAT_VALIDO.match(chat) and chat not in self.fixos
        ]
        return self.fixos + aceitos

    def chat_ids(self):
        """Quem recebe os alertas agora."""
        with self.trava:
            return self._todos(self._ler())

    def conhece(self, chat_id):
        """Diz se o chat recebe os alertas. So esses podem ter cadastro."""
        return str(chat_id) in self.chat_ids()

    def lista(self):
        """
        Um item por cuidador, na ordem de chat_ids(): nome cadastrado, nome que o
        Telegram informou, telefone, a versao da foto (muda quando a foto muda, para o
        painel so baixar de novo nesse caso, ou None sem foto) e se pode ser removido
        pelo painel (os fixos so saem pelo settings.py).
        """
        with self.trava:
            salvos = self._ler()
        itens = []
        for chat_id in self._todos(salvos):
            dados = salvos.get(chat_id) if isinstance(salvos.get(chat_id), dict) else {}
            foto = self._foto(chat_id)
            itens.append(
                {
                    "chat_id": chat_id,
                    "nome": str(dados.get("nome", "")),
                    "nome_telegram": str(dados.get("nome_telegram", "")),
                    "telefone": str(dados.get("telefone", "")),
                    "foto_versao": foto[0].stat().st_mtime_ns if foto else None,
                    "removivel": chat_id not in self.fixos,
                }
            )
        return itens

    def nome(self, chat_id):
        """O nome cadastrado, senao o do Telegram, senao None."""
        for item in self.lista():
            if item["chat_id"] == str(chat_id):
                return item["nome"] or item["nome_telegram"] or None
        return None

    def salvar(self, chat_id, nome, telefone=None):
        """
        Grava o nome e, se veio, o telefone de um cuidador (sem ele, o telefone que
        estava fica). Do telefone so ficam digitos, +, parenteses, hifen, ponto e
        espaco. Devolve a lista, ou None se o chat nao e conhecido.
        """
        chat_id = str(chat_id)
        with self.trava:
            salvos = self._ler()
            if chat_id not in self._todos(salvos):
                return None
            dados = salvos.get(chat_id) if isinstance(salvos.get(chat_id), dict) else {}
            dados["nome"] = str(nome or "").strip()[:LIMITE_NOME]
            if telefone is not None:
                dados["telefone"] = formatar_telefone(telefone)
            salvos[chat_id] = dados
            self._gravar(salvos)
        return self.lista()

    def aprender_nome(self, chat_id, nome_telegram):
        """Guarda o primeiro nome que o Telegram informou, se mudou. Nunca derruba quem chamou."""
        chat_id, nome_telegram = str(chat_id), str(nome_telegram or "").strip()[:LIMITE_NOME]
        if not nome_telegram:
            return
        try:
            with self.trava:
                salvos = self._ler()
                if chat_id not in self._todos(salvos):
                    return
                dados = salvos.get(chat_id) if isinstance(salvos.get(chat_id), dict) else {}
                if dados.get("nome_telegram") == nome_telegram:
                    return
                dados["nome_telegram"] = nome_telegram
                salvos[chat_id] = dados
                self._gravar(salvos)
        except OSError:
            pass  # e so a etiqueta do painel

    # --- Pedidos feitos pelo bot ---

    def pedidos(self):
        """Os pedidos em aberto, do mais antigo ao mais novo."""
        with self.trava:
            salvos = self._ler(self._arquivo_pedidos)
        itens = []
        for chat_id, dados in salvos.items():
            if not (CHAT_VALIDO.match(chat_id) and isinstance(dados, dict)):
                continue
            itens.append(
                {
                    "chat_id": chat_id,
                    "nome_telegram": str(dados.get("nome_telegram", "")),
                    "usuario": str(dados.get("usuario", "")),
                    "telefone": str(dados.get("telefone", "")),
                    "em": dados.get("em") if isinstance(dados.get("em"), (int, float)) else None,
                }
            )
        return itens

    def pedir(self, chat_id, nome_telegram, usuario=None, agora=None):
        """
        Anota o pedido de um chat que ainda nao recebe os alertas. Devolve True so
        quando o pedido e novo: o bot responde uma vez, e quem insiste nao gera uma
        resposta a cada mensagem. Com LIMITE_PEDIDOS em aberto, nao anota mais nada.
        """
        chat_id = str(chat_id)
        if not CHAT_VALIDO.match(chat_id):
            return False
        with self.trava:
            if chat_id in self._todos(self._ler()):
                return False
            pedidos = self._ler(self._arquivo_pedidos)
            if chat_id in pedidos or len(pedidos) >= LIMITE_PEDIDOS:
                return False
            pedidos[chat_id] = {
                "nome_telegram": str(nome_telegram or "").strip()[:LIMITE_NOME],
                "usuario": USUARIO_PERMITIDO.sub("", str(usuario or ""))[:40],
                "em": time.time() if agora is None else agora,
            }
            self._gravar(pedidos, self._arquivo_pedidos)
        return True

    def aceitar(self, chat_id):
        """
        Passa um pedido a cuidador: ele recebe os alertas a partir do proximo. O nome
        do Telegram vem junto, para o painel ja mostrar quem e. Devolve o nome, ou
        None se nao havia pedido desse chat.
        """
        chat_id = str(chat_id)
        with self.trava:
            pedidos = self._ler(self._arquivo_pedidos)
            pedido = pedidos.pop(chat_id, None)
            if not isinstance(pedido, dict):
                return None
            salvos = self._ler()
            dados = salvos.get(chat_id) if isinstance(salvos.get(chat_id), dict) else {}
            dados["adicionado"] = True
            dados["nome_telegram"] = str(pedido.get("nome_telegram", ""))
            if pedido.get("telefone") and not dados.get("telefone"):
                dados["telefone"] = str(pedido["telefone"])
            salvos.pop(chat_id, None)
            salvos[chat_id] = dados  # no fim: o aceito entra por ultimo na lista
            self._gravar(salvos)
            self._gravar(pedidos, self._arquivo_pedidos)
            return dados["nome_telegram"] or "Novo cuidador"

    def guardar_telefone(self, chat_id, telefone):
        """
        O telefone que a propria pessoa compartilhou pelo botao do bot. Vai para o
        pedido em aberto, que o leva ao ser aceito, ou direto para o cuidador, no
        lugar do que estava. Devolve "pedido", "cuidador" ou None (chat sem nenhum).
        """
        chat_id = str(chat_id)
        telefone = TELEFONE_PERMITIDO.sub("", str(telefone or "")).strip()[:LIMITE_TELEFONE]
        if not telefone:
            return None
        if telefone[0].isdigit() and len(telefone) > 11:
            telefone = "+" + telefone  # o Telegram manda o numero internacional sem o +
        telefone = formatar_telefone(telefone)
        with self.trava:
            pedidos = self._ler(self._arquivo_pedidos)
            if isinstance(pedidos.get(chat_id), dict):
                pedidos[chat_id]["telefone"] = telefone
                self._gravar(pedidos, self._arquivo_pedidos)
                return "pedido"
            salvos = self._ler()
            if chat_id not in self._todos(salvos):
                return None
            dados = salvos.get(chat_id) if isinstance(salvos.get(chat_id), dict) else {}
            dados["telefone"] = telefone
            salvos[chat_id] = dados
            self._gravar(salvos)
            return "cuidador"

    def tem_foto(self, chat_id):
        """Se o cuidador ja tem foto (a do Telegram nao substitui uma escolhida no painel)."""
        return self._foto(str(chat_id)) is not None

    def recusar(self, chat_id):
        """Descarta um pedido. Devolve se havia o pedido."""
        with self.trava:
            pedidos = self._ler(self._arquivo_pedidos)
            if pedidos.pop(str(chat_id), None) is None:
                return False
            self._gravar(pedidos, self._arquivo_pedidos)
        return True

    def remover(self, chat_id):
        """
        Tira um cuidador aceito no painel: ele para de receber os alertas, e o nome,
        o telefone e a foto dele sao apagados. Os fixos so saem pelo settings.py.
        Devolve o nome que ele tinha, ou None se nao e um cuidador removivel.
        """
        chat_id = str(chat_id)
        with self.trava:
            salvos = self._ler()
            if chat_id in self.fixos or chat_id not in self._todos(salvos):
                return None
            dados = salvos.pop(chat_id)
            self._gravar(salvos)
            self._apagar_fotos(chat_id)
        return str(dados.get("nome") or dados.get("nome_telegram") or "Cuidador")

    # --- Fotos ---

    def _foto(self, chat_id):
        """(caminho, mimetype) da foto do chat, sem conferir se ele e cuidador."""
        for _, extensao, mimetype in (*ASSINATURAS, (None, "webp", "image/webp")):
            caminho = self.pasta / f"cuidador_{chat_id}.{extensao}"
            if caminho.exists():
                return caminho, mimetype
        return None

    def foto(self, chat_id):
        """Devolve (caminho, mimetype) da foto do cuidador, ou None."""
        chat_id = str(chat_id)
        if not self.conhece(chat_id):
            return None
        return self._foto(chat_id)

    def salvar_foto(self, chat_id, conteudo):
        """
        Troca a foto de um cuidador, com as mesmas regras da foto da pessoa: JPEG,
        PNG ou WebP, ate 5 MB. Devolve None se deu certo, ou o motivo da recusa.
        """
        chat_id = str(chat_id)
        if not self.conhece(chat_id):
            return "Cuidador desconhecido."
        if len(conteudo) > TAMANHO_MAXIMO_FOTO:
            return "A foto passa de 5 MB."
        tipo = tipo_da_imagem(conteudo)
        if tipo is None:
            return "Envie uma foto JPEG, PNG ou WebP."
        with self.trava:
            self._apagar_fotos(chat_id)
            (self.pasta / f"cuidador_{chat_id}.{tipo[0]}").write_bytes(conteudo)
        return None

    def apagar_foto(self, chat_id):
        """Tira a foto de um cuidador (as iniciais voltam a aparecer)."""
        chat_id = str(chat_id)
        if not self.conhece(chat_id):
            return
        with self.trava:
            self._apagar_fotos(chat_id)

    def _apagar_fotos(self, chat_id):
        """Apaga as fotos de um chat; chamado com a trava."""
        for antiga in self.pasta.glob(f"cuidador_{chat_id}.*"):
            antiga.unlink()
