"""
Arquivo   : pessoa.py
Descricao : Cadastro da pessoa monitorada: nome, contato de emergencia, uma
            ficha (endereco, saude, remedios, alergias, como entrar na casa),
            observacoes e uma foto. Aparece no painel, cada item da ficha com o seu
            icone, e o nome, o contato e a foto vao junto do alerta no Telegram,
            para o cuidador saber de quem e a queda e a quem ligar. A ficha e o que
            quem for socorrer precisa saber ao chegar.

LGPD      : sao dados pessoais (e a queda e um dado de saude). Ficam so na pasta
            gateway/dados, fora do git, e o painel exige login quando roda fora do
            notebook. Use com o consentimento da pessoa.
"""

import json
import threading
from pathlib import Path

TAMANHO_MAXIMO_FOTO = 5 * 1024 * 1024  # 5 MB
LIMITES = {
    "nome": 80,
    "contato": 120,
    "endereco": 200,
    "saude": 300,  # condicoes de saude
    "remedios": 300,
    "alergias": 200,
    "acesso": 200,  # como entrar na casa (chave, portao)
    "observacoes": 500,
}

# A foto e reconhecida pelo conteudo, e nao pela extensao que veio no upload.
ASSINATURAS = (
    (b"\xff\xd8\xff", "jpg", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "png", "image/png"),
)


def tipo_da_imagem(conteudo):
    """Devolve (extensao, mimetype) de um JPEG, PNG ou WebP, ou None."""
    for assinatura, extensao, mimetype in ASSINATURAS:
        if conteudo.startswith(assinatura):
            return extensao, mimetype
    if conteudo[:4] == b"RIFF" and conteudo[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


class Pessoa:
    """Guarda o cadastro em gateway/dados: pessoa.json e foto.<ext>."""

    def __init__(self, pasta):
        self.pasta = Path(pasta)
        self.pasta.mkdir(parents=True, exist_ok=True)
        self.trava = threading.Lock()

    @property
    def _arquivo(self):
        return self.pasta / "pessoa.json"

    def _ler(self):
        """Os campos de texto salvos, vazios se ainda nao houver; chamado com a trava."""
        try:
            salvos = json.loads(self._arquivo.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            salvos = {}
        if not isinstance(salvos, dict):
            salvos = {}
        return {campo: str(salvos.get(campo, "")) for campo in LIMITES}

    def dados(self):
        """Devolve o cadastro, com campos vazios se ainda nao houver."""
        with self.trava:
            dados = self._ler()
        dados["tem_foto"] = self.foto() is not None
        return dados

    def nome(self):
        """O nome, ou None se nao foi cadastrado."""
        return self.dados()["nome"] or None

    def salvar(self, campos):
        """
        Grava os campos de texto que vieram, cortados no limite de cada um. Os que
        nao vieram ficam como estavam: um painel mais antigo, que nao conhece os
        campos novos, nao os apaga ao salvar.
        """
        with self.trava:
            dados = self._ler()
            for campo, limite in LIMITES.items():
                if campo in campos:
                    dados[campo] = str(campos.get(campo) or "").strip()[:limite]
            self._arquivo.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")
        return self.dados()

    def foto(self):
        """Devolve (caminho, mimetype) da foto atual, ou None."""
        for _, extensao, mimetype in (*ASSINATURAS, (None, "webp", "image/webp")):
            caminho = self.pasta / f"foto.{extensao}"
            if caminho.exists():
                return caminho, mimetype
        return None

    def salvar_foto(self, conteudo):
        """
        Troca a foto. Recusa o que nao for JPEG, PNG ou WebP e o que passar de 5 MB.
        Devolve None se deu certo, ou o motivo da recusa.
        """
        if len(conteudo) > TAMANHO_MAXIMO_FOTO:
            return "A foto passa de 5 MB."
        tipo = tipo_da_imagem(conteudo)
        if tipo is None:
            return "Envie uma foto JPEG, PNG ou WebP."
        with self.trava:
            for antiga in self.pasta.glob("foto.*"):
                antiga.unlink()
            (self.pasta / f"foto.{tipo[0]}").write_bytes(conteudo)
        return None

    def apagar_foto(self):
        with self.trava:
            for antiga in self.pasta.glob("foto.*"):
                antiga.unlink()
