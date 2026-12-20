"""
Arquivo   : segredos.exemplo.py
Descricao : Modelo do gateway/segredos.py, o arquivo dos segredos do sistema.
            Copie para segredos.py e preencha. O segredos.py fica fora do git
            (.gitignore), porque guarda o token do bot e a senha do painel.
"""

# Token do bot do Telegram, dado pelo @BotFather ao criar o bot.
TOKEN = ""

# Os tres abaixo so sao usados no modo servidor e ponte. Nao precisa escreve-los:
# o comando "python gateway/servidor.py --configurar" pede a senha do painel e
# acrescenta as linhas a este arquivo. A ponte usa o mesmo TOKEN_PONTE do servidor.
# SENHA_PAINEL_HASH = "..."
# CHAVE_SESSAO = "..."
# TOKEN_PONTE = "..."
