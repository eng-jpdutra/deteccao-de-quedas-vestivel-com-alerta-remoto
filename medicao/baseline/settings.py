# Caracteristicas BLE
FALL_UUID   = "4453fa71-7951-439b-a7e2-4593e9d3cd53"
TARGET_NAME = "Find Me Target"

# Telegram (parte nao-secreta)
CHAT_ID = "000000000"  # o id do seu chat no Telegram
CHAT_IDS = [CHAT_ID]  # cuidadores que recebem os alertas

# Gateway
LIMITE_SEM_SINAL_S = 150  # 2,5 heartbeats (60 s) sem noticia da placa = alerta
PORTA_PAINEL = 5000
