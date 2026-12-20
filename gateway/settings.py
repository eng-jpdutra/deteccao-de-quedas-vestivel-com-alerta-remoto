# Caracteristicas BLE
FALL_UUID   = "4453fa71-7951-439b-a7e2-4593e9d3cd53"
# Alert Level (0x2A06), herdado do Find Me: o gateway grava 1 quando um cuidador
# confirma o alerta, e a placa acende o LED8, "ajuda a caminho".
ALERT_LEVEL_UUID = "00002a06-0000-1000-8000-00805f9b34fb"
# Eventos guardados pela placa ate o gateway confirmar (firmware/src/registro_eventos.h).
# E o UUID da antiga caracteristica "Vitals", renomeada no Bluetooth Configurator.
EVENTOS_UUID = "1300a48a-676d-4dc2-9ad8-86315826fca0"
# Nomes Bluetooth aceitos. "Detector de Quedas" e o nome do projeto, definido no
# Bluetooth Configurator; "Find Me Target" e o do exemplo da Infineon, que o
# firmware anterior (medicao/baseline) e a placa ainda nao renomeada anunciam.
NOMES_DA_PLACA = ("Detector de Quedas", "Find Me Target")

# Telegram (parte nao-secreta)
# Cuidadores fixos, que so saem editando este arquivo. Vazio: todos entram pedindo
# ao bot e sendo aceitos no painel (cuidadores.py), cada gateway com o seu cadastro.
CHAT_IDS = []

# Gateway
LIMITE_SEM_SINAL_S = 150  # 2,5 heartbeats (60 s) sem noticia da placa = alerta
PORTA_PAINEL = 5000

# Ponte (ponte.py): onde esta o servidor.py. No proprio computador, para testar,
# http://127.0.0.1:8000. Com o servidor na VPS, o endereco com https://, como
# https://detector.exemplo.com.br (ver implantacao/README.md).
URL_SERVIDOR = "https://detector.exemplo.com.br"

# Alerta sem resposta: lembra os cuidadores a cada intervalo. Sao parametros do
# prototipo, nao recomendacao clinica.
ESCALONAMENTO_S = 120
MAX_LEMBRETES = 3

# Nao ha filtro por endereco: a placa usa endereco privado (RPA), que muda a cada
# boot. O gateway procura pelo nome, entao outro aparelho com o mesmo nome poderia
# se passar pela placa. Fechar isso exige vinculo (bond) com LESC, fora do escopo.
