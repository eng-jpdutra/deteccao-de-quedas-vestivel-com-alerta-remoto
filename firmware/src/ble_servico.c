/*******************************************************************************
 * Arquivo    : ble_servico.c
 * -----------------------------------------------------------------------------
 * Descricao  : Camada de comunicacao BLE (GATT). Reune a "plumbing" herdada do
 *              exemplo LE Find Me (pilha AIROC): registro da pilha, callbacks de
 *              gerenciamento e de eventos GATT, handlers de leitura/escrita, e
 *              a criacao das tarefas da aplicacao apos a pilha ficar pronta.
 *              Inclui as nossas caracteristicas FallStatus e Eventos e o envio
 *              delas (ble_notificar_fallstatus e ble_bombear), por indicacao
 *              confirmada quando o gateway assina assim.
 *
 * Convencao  : os simbolos herdados do Find Me/AIROC mantem os nomes ORIGINAIS
 *              em ingles (le_app_*, app_bt_*, ias/adv_led_update) - a pilha
 *              espera esses nomes. Apenas o que NOS criamos usa portugues.
 *
 * Nota       : os LEDs mono do exemplo Find Me usavam PWM, que impede o Deep
 *              Sleep, e sairam: o LED RGB (na camada de UI) ja mostra o estado da
 *              conexao. O Alert Level do IAS virou o caminho de volta do gateway:
 *              ele grava 1 quando um cuidador confirma o alerta, e a UI acende o
 *              LED8 ("ajuda a caminho").
 ******************************************************************************/

#include "ble_servico.h"

#include "GeneratedSource/cycfg_bt_settings.h"
#include "GeneratedSource/cycfg_gap.h"
#include "GeneratedSource/cycfg_gatt_db.h"
#include "app_bt_utils.h"
#include "comum.h"
#include "cybsp.h"
#include "cybsp_bt_config.h"
#include "cyhal.h"
#include "deteccao_queda.h"
#include "registro_eventos.h"
#ifdef TELA
#include "tela.h"
#endif
#include "stdio.h"
#include "ui_saude.h"
#include "wiced_bt_stack.h"
#include "wiced_memory.h"
#include <FreeRTOS.h>
#include <string.h>
#include <task.h>

/*******************************************************************************
 * Macros e tipos internos (plumbing do Find Me)
 ******************************************************************************/
#define IAS_ALERT_LEVEL_LOW (0u)

/* Prioridades das tarefas: queda (alta) > ui/saude e tela (baixa). */
#define FALL_TASK_PRIORITY (3)
#define HEALTH_UI_TASK_PRIORITY (1)
#define TELA_TASK_PRIORITY (1) /* a mesma da UI: a tela nunca atrasa a queda */

typedef enum {
	APP_BT_ADV_OFF_CONN_OFF,
	APP_BT_ADV_ON_CONN_OFF,
	APP_BT_ADV_OFF_CONN_ON
} app_bt_adv_conn_mode_t;

/*******************************************************************************
 * Variaveis internas (plumbing)
 ******************************************************************************/
static app_bt_adv_conn_mode_t app_bt_adv_conn_state = APP_BT_ADV_OFF_CONN_OFF;
static volatile bool anuncio_parado = false; /* expirou e ninguem conectou */

/*******************************************************************************
 * Indicacoes. O Bluetooth so permite uma por vez em cada conexao, somando todas
 * as caracteristicas: a proxima so sai depois da confirmacao da anterior. A
 * pilha marca a confirmacao (callback); quem envia e sempre a tarefa de queda.
 * indicacao_em_voo: a tarefa de queda poe, a pilha tira (na confirmacao).
 * indicacao_confirmada: a pilha poe, a tarefa de queda tira (em ble_bombear).
 ******************************************************************************/
#define INDICACAO_PRAZO_MS (35000u) /* o Bluetooth desiste em 30 s            */
enum { INDICACAO_NENHUMA = 0, INDICACAO_FALLSTATUS, INDICACAO_EVENTO };
static volatile uint8_t indicacao_em_voo = INDICACAO_NENHUMA;
static volatile uint8_t indicacao_confirmada = INDICACAO_NENHUMA;
static TickType_t indicacao_desde = 0;
static bool fallstatus_pendente = false;	 /* valor novo esperando a vez    */
static uint8_t fallstatus_enviado = 0;		 /* o que foi em voo por ultimo   */
static uint8_t fallstatus_confirmado = 0xFF; /* o ultimo confirmado (log)     */
static TickType_t fallstatus_desde = 0;		 /* quando ele saiu               */
/* Quando a confirmacao chegou, marcado na propria callback: a tarefa de queda so
 * passa por ble_bombear depois da janela de analise (4 s depois de um impacto), e
 * medir ali somava a janela ao tempo de entrega. */
static volatile TickType_t confirmada_em = 0;
#ifdef HDLC_FALLSERVICE_EVENTOS_VALUE
_Static_assert(MAX_LEN_FALLSERVICE_EVENTOS >= EVENTO_BYTES,
			   "No Bluetooth Configurator, a caracteristica Eventos precisa de 8 bytes");
static uint16_t evento_em_voo = 0;
static uint8_t buffer_evento[EVENTO_BYTES]; /* persiste ate a confirmacao     */
#endif

/*******************************************************************************
 * Prototipos internos (plumbing - nomes originais do Find Me)
 ******************************************************************************/
static void le_app_init(void);
static void *app_alloc_buffer(int len);
static void app_free_buffer(uint8_t *p_event_data);
typedef void (*pfn_free_buffer_t)(uint8_t *);
static gatt_db_lookup_table_t *le_app_find_by_handle(uint16_t handle);

static wiced_bt_gatt_status_t
le_app_write_handler(uint16_t conn_id, wiced_bt_gatt_opcode_t opcode,
					 wiced_bt_gatt_write_req_t *p_write_req, uint16_t len_req,
					 uint16_t *p_error_handle);
static wiced_bt_gatt_status_t
le_app_read_handler(uint16_t conn_id, wiced_bt_gatt_opcode_t opcode,
					wiced_bt_gatt_read_t *p_read_req, uint16_t len_req,
					uint16_t *p_error_handle);
static wiced_bt_gatt_status_t
le_app_connect_handler(wiced_bt_gatt_connection_status_t *p_conn_status);
static wiced_bt_gatt_status_t
le_app_server_handler(wiced_bt_gatt_attribute_request_t *p_attr_req,
					  uint16_t *p_error_handle);
static wiced_bt_gatt_status_t
le_app_gatt_event_callback(wiced_bt_gatt_evt_t event,
						   wiced_bt_gatt_event_data_t *p_event_data);
static wiced_bt_dev_status_t
app_bt_management_callback(wiced_bt_management_evt_t event,
						   wiced_bt_management_evt_data_t *p_event_data);
static wiced_bt_gatt_status_t app_bt_gatt_req_read_by_type_handler(
	uint16_t conn_id, wiced_bt_gatt_opcode_t opcode,
	wiced_bt_gatt_read_by_type_t *p_read_req, uint16_t len_requested,
	uint16_t *p_error_handle);

/*******************************************************************************
 * Funcao: ble_inicializar_pilha  (PUBLICA)
 * ----------------------------------------------------------------------------
 * Descricao : Registra o callback de gerenciamento e inicializa a pilha BLE.
 * Parametros: nenhum.
 * Retorno   : wiced_result_t da inicializacao da pilha.
 ******************************************************************************/
wiced_result_t ble_inicializar_pilha(void) {
	cybt_platform_config_init(&cybsp_bt_platform_cfg);
	return wiced_bt_stack_init(app_bt_management_callback,
							   &wiced_bt_cfg_settings);
}

/*******************************************************************************
 * Funcao: ble_notificar_fallstatus  (PUBLICA)
 * ----------------------------------------------------------------------------
 * Descricao : Atualiza o FallStatus e, se conectado e com notificacao habilitada
 *             pelo cliente, o envia. O valor e atualizado mesmo sem conexao, para
 *             uma leitura nunca devolver um status antigo.
 * Parametros: status - nivel 0, 1 ou 2, mais a marca FALLSTATUS_CANCELADO.
 * Retorno   : nenhum.
 ******************************************************************************/
static void tratar_confirmacao(void);

void ble_notificar_fallstatus(uint8_t status) {
	app_fallservice_fallstatus[0] = status;
	if (0 == g_id_conexao_ble)
		return;
	uint8_t assinatura = app_fallservice_fallstatus_client_char_config[0];

	if (assinatura & GATT_CLIENT_CONFIG_INDICATION) {
		/* Uma confirmacao ainda nao registrada e da indicacao anterior: registrada
		 * antes de enviar esta, para nao ser tomada como confirmacao desta. */
		tratar_confirmacao();
		if (INDICACAO_NENHUMA != indicacao_em_voo) {
			fallstatus_pendente = true; /* sai na confirmacao (ble_bombear) */
			return;
		}
		fallstatus_pendente = false;
		fallstatus_enviado = status;
		fallstatus_desde = xTaskGetTickCount();
		indicacao_desde = fallstatus_desde;
		indicacao_em_voo = INDICACAO_FALLSTATUS;
		if (WICED_BT_GATT_SUCCESS !=
			wiced_bt_gatt_server_send_indication(
				g_id_conexao_ble, HDLC_FALLSERVICE_FALLSTATUS_VALUE,
				app_fallservice_fallstatus_len, app_fallservice_fallstatus,
				NULL)) {
			indicacao_em_voo = INDICACAO_NENHUMA;
			fallstatus_pendente = true; /* tenta de novo no proximo despertar */
		}
	} else if (assinatura & GATT_CLIENT_CONFIG_NOTIFICATION) {
		wiced_bt_gatt_status_t resultado =
			wiced_bt_gatt_server_send_notification(
				g_id_conexao_ble, HDLC_FALLSERVICE_FALLSTATUS_VALUE,
				app_fallservice_fallstatus_len, app_fallservice_fallstatus,
				NULL);
		if (WICED_BT_GATT_SUCCESS != resultado)
			printf("Falha ao enviar o estado por Bluetooth (%d)\r\n", resultado);
	}
}

/*******************************************************************************
 * Funcao: enviar_evento
 * ----------------------------------------------------------------------------
 * Descricao : Envia, por indicacao, o evento mais antigo que o gateway ainda nao
 *             confirmou. So existe com a caracteristica Eventos no Bluetooth
 *             Configurator; sem ela, os eventos ficam guardados e nao saem.
 * Parametros: nenhum.
 * Retorno   : nenhum.
 ******************************************************************************/
static void enviar_evento(void) {
#ifdef HDLC_FALLSERVICE_EVENTOS_VALUE
	if (!(app_fallservice_eventos_client_char_config[0] &
		  GATT_CLIENT_CONFIG_INDICATION))
		return;
	if (!registro_eventos_proximo(buffer_evento, &evento_em_voo))
		return;
	memcpy(app_fallservice_eventos, buffer_evento, EVENTO_BYTES); /* leitura */
	indicacao_desde = xTaskGetTickCount();
	indicacao_em_voo = INDICACAO_EVENTO;
	if (WICED_BT_GATT_SUCCESS !=
		wiced_bt_gatt_server_send_indication(
			g_id_conexao_ble, HDLC_FALLSERVICE_EVENTOS_VALUE, EVENTO_BYTES,
			buffer_evento, NULL))
		indicacao_em_voo = INDICACAO_NENHUMA;
#endif
}

/*******************************************************************************
 * Funcao: tratar_confirmacao
 * ----------------------------------------------------------------------------
 * Descricao : Registra a confirmacao que a pilha marcou: um evento entregue sai
 *             do registro; um FallStatus novo vai ao log, com o tempo ate a
 *             confirmacao. Chamada por ble_bombear e tambem antes de enviar um
 *             FallStatus: depois de um impacto, a tarefa de queda so volta a
 *             ble_bombear ao fim da janela de analise, e o nivel novo sairia antes
 *             de a confirmacao do anterior ser registrada (o log atribuia a
 *             confirmacao do nivel 1 ao nivel 2, com o tempo negativo).
 * Parametros: nenhum. Roda na tarefa de queda.
 * Retorno   : nenhum.
 ******************************************************************************/
static void tratar_confirmacao(void) {
	uint8_t confirmada = indicacao_confirmada;
	if (INDICACAO_NENHUMA == confirmada)
		return;
	indicacao_confirmada = INDICACAO_NENHUMA;
	if (INDICACAO_EVENTO == confirmada) {
#ifdef HDLC_FALLSERVICE_EVENTOS_VALUE
		registro_eventos_entregue(evento_em_voo);
#endif
	} else if (fallstatus_enviado != fallstatus_confirmado) {
		/* So as mudancas vao ao log: o heartbeat repete o mesmo valor. */
		fallstatus_confirmado = fallstatus_enviado;
		printf("Estado %u recebido pelo gateway (%lu ms)\r\n",
			   (unsigned)fallstatus_enviado,
			   (unsigned long)((confirmada_em - fallstatus_desde) *
							   portTICK_PERIOD_MS));
	}
}

void ble_bombear(void) {
	tratar_confirmacao();

	if (0 == g_id_conexao_ble)
		return;
	uint8_t em_voo = indicacao_em_voo;
	if (INDICACAO_NENHUMA != em_voo) {
		if ((xTaskGetTickCount() - indicacao_desde) <
			pdMS_TO_TICKS(INDICACAO_PRAZO_MS))
			return; /* ainda esperando a confirmacao */
		printf("O gateway não confirmou em %u s; enviando de novo\r\n",
			   (unsigned)(INDICACAO_PRAZO_MS / 1000u));
		indicacao_em_voo = INDICACAO_NENHUMA;
		if (INDICACAO_FALLSTATUS == em_voo)
			fallstatus_pendente = true;
	}
	if (fallstatus_pendente)
		ble_notificar_fallstatus(app_fallservice_fallstatus[0]);
	else
		enviar_evento();
}

/*******************************************************************************
 * Funcao: ble_anuncio_parado  (PUBLICA)
 * ----------------------------------------------------------------------------
 * Descricao : Informa se o anuncio BLE expirou sem nenhuma conexao. Sem isso, a
 *             placa ficaria invisivel e o gateway nunca mais a encontraria.
 * Parametros: nenhum.
 * Retorno   : true se e preciso voltar a anunciar.
 ******************************************************************************/
bool ble_anuncio_parado(void) {
	return anuncio_parado && (0 == g_id_conexao_ble);
}

/*******************************************************************************
 * Funcao: ble_reiniciar_anuncio  (PUBLICA)
 * ----------------------------------------------------------------------------
 * Descricao : Volta a anunciar em baixa frequencia, que gasta menos energia que
 *             a alta e ainda permite ao gateway reconectar em poucos segundos.
 * Parametros: nenhum.
 * Retorno   : nenhum.
 ******************************************************************************/
void ble_reiniciar_anuncio(void) {
	if (ble_anuncio_parado()) {
		anuncio_parado = false;
		if (WICED_BT_SUCCESS !=
			wiced_bt_start_advertisements(BTM_BLE_ADVERT_UNDIRECTED_LOW, 0, NULL))
			anuncio_parado = true; /* a tarefa de UI pede de novo em 1 s */
	}
}

/*******************************************************************************
 * Funcao: app_bt_management_callback  (plumbing Find Me)
 * ----------------------------------------------------------------------------
 * Descricao : Handler dos eventos de gerenciamento da pilha BLE (habilitada,
 *             mudanca de estado de advertising, atualizacao de parametros de
 *             conexao). Ao habilitar, chama le_app_init().
 ******************************************************************************/
wiced_result_t
app_bt_management_callback(wiced_bt_management_evt_t event,
						   wiced_bt_management_evt_data_t *p_event_data) {
	wiced_result_t wiced_result = WICED_BT_SUCCESS;
	wiced_bt_device_address_t bda = {0};
	wiced_bt_ble_advert_mode_t *p_adv_mode = NULL;

	switch (event) {
	case BTM_ENABLED_EVT:
		if (WICED_BT_SUCCESS == p_event_data->enabled.status) {
			wiced_bt_set_local_bdaddr((uint8_t *)cy_bt_device_address,
									  BLE_ADDR_PUBLIC);
			wiced_bt_dev_read_local_addr(bda);
			printf("Endereço Bluetooth: ");
			print_bd_address(bda);
			le_app_init();
		} else {
			printf("Bluetooth desligado\n");
		}
		break;

	case BTM_BLE_ADVERT_STATE_CHANGED_EVT:
		p_adv_mode = &p_event_data->ble_advert_state_changed;
		if (BTM_BLE_ADVERT_OFF == *p_adv_mode) {
			if (0 == g_id_conexao_ble) {
				app_bt_adv_conn_state = APP_BT_ADV_OFF_CONN_OFF;
				anuncio_parado = true; /* a tarefa de UI pede o reinicio */
			} else {
				app_bt_adv_conn_state = APP_BT_ADV_OFF_CONN_ON;
			}
		} else {
			app_bt_adv_conn_state = APP_BT_ADV_ON_CONN_OFF;
			anuncio_parado = false;
		}
		break;

	case BTM_BLE_CONNECTION_PARAM_UPDATE:
		break;

	default:
		break;
	}
	return wiced_result;
}

/*******************************************************************************
 * Funcao: le_app_init  (plumbing Find Me)
 * ----------------------------------------------------------------------------
 * Descricao : Inicializacao da aplicacao apos a pilha ficar pronta. Configura
 *             os dados de advertising, registra o GATT, inicia o I2C e o mutex,
 *             e CRIA as tarefas (queda, ui/saude e, com TELA, a da tela).
 ******************************************************************************/
static void le_app_init(void) {
	wiced_result_t wiced_result = WICED_BT_SUCCESS;
	wiced_bt_gatt_status_t gatt_status = WICED_BT_GATT_SUCCESS;

	wiced_bt_set_pairable_mode(FALSE, FALSE);
	wiced_bt_ble_set_raw_advertisement_data(CY_BT_ADV_PACKET_DATA_SIZE,
											cy_bt_adv_packet_data);
	gatt_status = wiced_bt_gatt_register(le_app_gatt_event_callback);
	gatt_status = wiced_bt_gatt_db_init(gatt_database, gatt_database_len, NULL);
	(void)gatt_status;

	wiced_result =
		wiced_bt_start_advertisements(BTM_BLE_ADVERT_UNDIRECTED_HIGH, 0, NULL);
	g_estado_sistema = EST_ATENCAO; /* anunciando, sem gateway -> amarelo */

	/* --- Barramento I2C (partilhado; hoje so o BMI160 usa) --- */
	if (CY_RSLT_SUCCESS !=
		cyhal_i2c_init(&g_i2c, CYBSP_I2C_SDA, CYBSP_I2C_SCL, NULL)) {
		printf("Falha ao iniciar o I2C\n");
		CY_ASSERT(0);
	}
	cyhal_i2c_cfg_t i2c_cfg = {
		.is_slave = false, .address = 0, .frequencyhal_hz = 400000};
	cyhal_i2c_configure(&g_i2c, &i2c_cfg);

	/* --- Mutex do I2C --- */
	g_mutex_i2c = xSemaphoreCreateMutex();
	if (NULL == g_mutex_i2c)
		CY_ASSERT(0);

	if (WICED_BT_SUCCESS != wiced_result) {
		printf("Falha ao começar o anúncio Bluetooth\n");
		CY_ASSERT(0);
	}

	/* --- Criacao das tarefas da aplicacao --- */
	if (pdPASS != xTaskCreate(tarefa_queda, "Tarefa Queda", 2048, NULL,
							  FALL_TASK_PRIORITY, &g_handle_tarefa_queda)) {
		printf("Falha ao criar a tarefa de queda\n");
		CY_ASSERT(0);
	}
	if (pdPASS != xTaskCreate(tarefa_ui_saude, "Tarefa UI/Saude", 1024, NULL,
							  HEALTH_UI_TASK_PRIORITY, NULL)) {
		printf("Falha ao criar a tarefa da interface\n");
		CY_ASSERT(0);
	}
#ifdef TELA
	/* Pilha folgada: o emWin desenha texto com recursao. A linha [PILHA] do
	 * build de medicao mostra o quanto sobra. */
	if (pdPASS != xTaskCreate(tarefa_tela, "Tarefa Tela", 4096, NULL,
							  TELA_TASK_PRIORITY, NULL)) {
		printf("Falha ao criar a tarefa da tela\n");
		CY_ASSERT(0);
	}
#endif
}

/*******************************************************************************
 * Funcao: le_app_gatt_event_callback  (plumbing Find Me)
 * ----------------------------------------------------------------------------
 * Descricao : Roteia os eventos GATT para os handlers apropriados (conexao,
 *             requisicao de atributo, alocacao/liberacao de buffer).
 ******************************************************************************/
static wiced_bt_gatt_status_t
le_app_gatt_event_callback(wiced_bt_gatt_evt_t event,
						   wiced_bt_gatt_event_data_t *p_event_data) {
	wiced_bt_gatt_status_t gatt_status = WICED_BT_GATT_SUCCESS;
	wiced_bt_gatt_attribute_request_t *p_attr_req =
		&p_event_data->attribute_request;
	uint16_t error_handle = 0;

	switch (event) {
	case GATT_CONNECTION_STATUS_EVT:
		gatt_status = le_app_connect_handler(&p_event_data->connection_status);
		break;
	case GATT_ATTRIBUTE_REQUEST_EVT:
		gatt_status = le_app_server_handler(p_attr_req, &error_handle);
		if (gatt_status != WICED_BT_GATT_SUCCESS)
			wiced_bt_gatt_server_send_error_rsp(p_attr_req->conn_id,
												p_attr_req->opcode,
												error_handle, gatt_status);
		break;
	case GATT_GET_RESPONSE_BUFFER_EVT:
		p_event_data->buffer_request.buffer.p_app_rsp_buffer =
			app_alloc_buffer(p_event_data->buffer_request.len_requested);
		p_event_data->buffer_request.buffer.p_app_ctxt =
			(void *)app_free_buffer;
		gatt_status = WICED_BT_GATT_SUCCESS;
		break;
	case GATT_APP_BUFFER_TRANSMITTED_EVT: {
		pfn_free_buffer_t pfn_free =
			(pfn_free_buffer_t)p_event_data->buffer_xmitted.p_app_ctxt;
		if (pfn_free)
			pfn_free(p_event_data->buffer_xmitted.p_app_data);
		gatt_status = WICED_BT_GATT_SUCCESS;
	} break;
	default:
		gatt_status = WICED_BT_GATT_ERROR;
		break;
	}
	return gatt_status;
}

/*******************************************************************************
 * Funcao: le_app_set_value  (plumbing Find Me)
 * ----------------------------------------------------------------------------
 * Descricao : Escreve um valor num atributo do GATT DB (via tabela de lookup)
 *             e executa a acao associada (ex.: atualizar o LED IAS).
 ******************************************************************************/
static wiced_bt_gatt_status_t le_app_set_value(uint16_t attr_handle,
											   uint8_t *p_val, uint16_t len) {
	wiced_bool_t isHandleInTable = WICED_FALSE;
	wiced_bool_t validLen = WICED_FALSE;
	wiced_bt_gatt_status_t gatt_status = WICED_BT_GATT_INVALID_HANDLE;

	for (int i = 0; i < app_gatt_db_ext_attr_tbl_size; i++) {
		if (app_gatt_db_ext_attr_tbl[i].handle == attr_handle) {
			isHandleInTable = WICED_TRUE;
			validLen = (app_gatt_db_ext_attr_tbl[i].max_len >= len);
			if (validLen) {
				app_gatt_db_ext_attr_tbl[i].cur_len = len;
				memcpy(app_gatt_db_ext_attr_tbl[i].p_data, p_val, len);
				gatt_status = WICED_BT_GATT_SUCCESS;
				switch (attr_handle) {
				case HDLC_IAS_ALERT_LEVEL_VALUE:
					/* Callback da pilha: so marca. Quem acende o LED8 e a UI, e
					 * quem zera a marca a cada alerta novo e a tarefa de queda. */
					g_ajuda_a_caminho =
						(IAS_ALERT_LEVEL_LOW != app_ias_alert_level[0]);
					break;
				case HDLD_FALLSERVICE_FALLSTATUS_CLIENT_CHAR_CONFIG:
					/* Gateway acabou de assinar: envia ja o status atual, para
					 * um alerta pendente nao esperar o proximo heartbeat. */
					if (g_handle_tarefa_queda != NULL)
						xTaskNotify(g_handle_tarefa_queda, EVT_HEARTBEAT, eSetBits);
					break;
#ifdef HDLD_FALLSERVICE_EVENTOS_CLIENT_CHAR_CONFIG
				case HDLD_FALLSERVICE_EVENTOS_CLIENT_CHAR_CONFIG:
					/* Gateway assinou os eventos: a tarefa de queda manda os que
					 * estao guardados. */
					if (g_handle_tarefa_queda != NULL)
						xTaskNotify(g_handle_tarefa_queda, EVT_BLE, eSetBits);
					break;
#endif
				case HDLD_GATT_SERVICE_CHANGED_CLIENT_CHAR_CONFIG:
					gatt_status = WICED_BT_GATT_SUCCESS;
					break;
				}
			} else {
				gatt_status = WICED_BT_GATT_INVALID_ATTR_LEN;
			}
			break;
		}
	}

	if (!isHandleInTable) {
		printf("Escrita em atributo desconhecido (0x%x)\n", attr_handle);
		gatt_status = WICED_BT_GATT_WRITE_NOT_PERMIT;
	}
	return gatt_status;
}

/*******************************************************************************
 * Funcao: le_app_write_handler  (plumbing Find Me)
 * ----------------------------------------------------------------------------
 * Descricao : Trata requisicoes de escrita GATT vindas do cliente.
 ******************************************************************************/
static wiced_bt_gatt_status_t
le_app_write_handler(uint16_t conn_id, wiced_bt_gatt_opcode_t opcode,
					 wiced_bt_gatt_write_req_t *p_write_req, uint16_t len_req,
					 uint16_t *p_error_handle) {
	wiced_bt_gatt_status_t gatt_status;
	(void)len_req;
	*p_error_handle = p_write_req->handle;
	gatt_status = le_app_set_value(p_write_req->handle, p_write_req->p_val,
								   p_write_req->val_len);
	if (WICED_BT_GATT_SUCCESS == gatt_status && GATT_REQ_WRITE == opcode)
		wiced_bt_gatt_server_send_write_rsp(conn_id, opcode,
											p_write_req->handle);
	return gatt_status;
}

/*******************************************************************************
 * Funcao: le_app_read_handler  (plumbing Find Me)
 * ----------------------------------------------------------------------------
 * Descricao : Trata requisicoes de leitura GATT vindas do cliente.
 ******************************************************************************/
static wiced_bt_gatt_status_t
le_app_read_handler(uint16_t conn_id, wiced_bt_gatt_opcode_t opcode,
					wiced_bt_gatt_read_t *p_read_req, uint16_t len_req,
					uint16_t *p_error_handle) {
	gatt_db_lookup_table_t *puAttribute;
	int attr_len_to_copy, to_send;
	uint8_t *from;

	*p_error_handle = p_read_req->handle;
	puAttribute = le_app_find_by_handle(p_read_req->handle);
	if (NULL == puAttribute)
		return WICED_BT_GATT_INVALID_HANDLE;

	attr_len_to_copy = puAttribute->cur_len;
	if (p_read_req->offset >= puAttribute->cur_len)
		return WICED_BT_GATT_INVALID_OFFSET;

	to_send = MIN(len_req, attr_len_to_copy - p_read_req->offset);
	from = ((uint8_t *)puAttribute->p_data) + p_read_req->offset;
	return wiced_bt_gatt_server_send_read_handle_rsp(conn_id, opcode, to_send,
													 from, NULL);
}

/*******************************************************************************
 * Funcao: le_app_connect_handler  (plumbing Find Me)
 * ----------------------------------------------------------------------------
 * Descricao : Trata conexao/desconexao. Atualiza g_id_conexao_ble e o estado
 *             do sistema (sem sobrescrever um alerta de queda pendente).
 ******************************************************************************/
static wiced_bt_gatt_status_t
le_app_connect_handler(wiced_bt_gatt_connection_status_t *p_conn_status) {
	wiced_bt_gatt_status_t gatt_status = WICED_BT_GATT_SUCCESS;

	if (NULL != p_conn_status) {
		if (p_conn_status->connected) {
			printf("Conectada (conexão %d)\n", p_conn_status->conn_id);
			g_id_conexao_ble = p_conn_status->conn_id;
			anuncio_parado = false;
			/* O alerta e a falha do sensor valem mais que o estado da conexao. */
			if (g_estado_sistema != EST_PROBLEMA && g_estado_sistema != EST_FALHA)
				g_estado_sistema = EST_OK;
			app_bt_adv_conn_state = APP_BT_ADV_OFF_CONN_ON;
		} else {
			printf("Desconectada (%s)\n",
				   get_bt_gatt_disconn_reason_name(p_conn_status->reason));
			g_id_conexao_ble = 0;
			/* Sem vinculo, a assinatura nao sobrevive a conexao (Core Spec). */
			memset(app_fallservice_fallstatus_client_char_config, 0,
				   app_fallservice_fallstatus_client_char_config_len);
#ifdef HDLD_FALLSERVICE_EVENTOS_CLIENT_CHAR_CONFIG
			memset(app_fallservice_eventos_client_char_config, 0,
				   app_fallservice_eventos_client_char_config_len);
#endif
			/* A indicacao em voo morreu com a conexao. Um evento nao confirmado
			 * continua no registro e sai de novo na proxima. */
			indicacao_em_voo = INDICACAO_NENHUMA;
			if (g_estado_sistema != EST_PROBLEMA && g_estado_sistema != EST_FALHA)
				g_estado_sistema = EST_ATENCAO;
			wiced_bt_start_advertisements(BTM_BLE_ADVERT_UNDIRECTED_HIGH, 0,
										  NULL);
			app_bt_adv_conn_state = APP_BT_ADV_ON_CONN_OFF;
		}
		gatt_status = WICED_BT_GATT_ERROR;
	}
	return gatt_status;
}

/*******************************************************************************
 * Funcao: le_app_server_handler  (plumbing Find Me)
 * ----------------------------------------------------------------------------
 * Descricao : Roteia as requisicoes de servidor GATT (read, write, MTU,
 *             read-by-type) para os handlers especificos.
 ******************************************************************************/
static wiced_bt_gatt_status_t
le_app_server_handler(wiced_bt_gatt_attribute_request_t *p_attr_req,
					  uint16_t *p_error_handle) {
	wiced_bt_gatt_status_t gatt_status = WICED_BT_GATT_SUCCESS;
	switch (p_attr_req->opcode) {
	case GATT_REQ_READ:
	case GATT_REQ_READ_BLOB:
		gatt_status = le_app_read_handler(
			p_attr_req->conn_id, p_attr_req->opcode, &p_attr_req->data.read_req,
			p_attr_req->len_requested, p_error_handle);
		break;
	case GATT_REQ_WRITE:
	case GATT_CMD_WRITE:
		gatt_status =
			le_app_write_handler(p_attr_req->conn_id, p_attr_req->opcode,
								 &p_attr_req->data.write_req,
								 p_attr_req->len_requested, p_error_handle);
		break;
	case GATT_REQ_MTU:
		gatt_status = wiced_bt_gatt_server_send_mtu_rsp(
			p_attr_req->conn_id, p_attr_req->data.remote_mtu, CY_BT_MTU_SIZE);
		break;
	case GATT_HANDLE_VALUE_NOTIF:
		break;
	case GATT_HANDLE_VALUE_CONF:
	case GATT_HANDLE_VALUE_IND:
		/* O gateway confirmou a indicacao em voo: so marca e acorda a tarefa de
		 * queda, que e quem envia a proxima. */
		if (INDICACAO_NENHUMA != indicacao_em_voo) {
			confirmada_em = xTaskGetTickCount(); /* antes de marcar: a tarefa le depois */
			indicacao_confirmada = indicacao_em_voo;
			indicacao_em_voo = INDICACAO_NENHUMA;
			if (g_handle_tarefa_queda != NULL)
				xTaskNotify(g_handle_tarefa_queda, EVT_BLE, eSetBits);
		}
		break;
	case GATT_REQ_READ_BY_TYPE:
		gatt_status = app_bt_gatt_req_read_by_type_handler(
			p_attr_req->conn_id, p_attr_req->opcode,
			&p_attr_req->data.read_by_type, p_attr_req->len_requested,
			p_error_handle);
		break;
	default:
		gatt_status = WICED_BT_GATT_ERROR;
		break;
	}
	return gatt_status;
}

/*******************************************************************************
 * Funcoes utilitarias de buffer e lookup (plumbing Find Me)
 ******************************************************************************/
static void app_free_buffer(uint8_t *p_buf) { vPortFree(p_buf); }
static void *app_alloc_buffer(int len) { return pvPortMalloc(len); }

static gatt_db_lookup_table_t *le_app_find_by_handle(uint16_t handle) {
	for (int i = 0; i < app_gatt_db_ext_attr_tbl_size; i++)
		if (handle == app_gatt_db_ext_attr_tbl[i].handle)
			return &app_gatt_db_ext_attr_tbl[i];
	return NULL;
}

/*******************************************************************************
 * Funcao: app_bt_gatt_req_read_by_type_handler  (plumbing Find Me)
 * ----------------------------------------------------------------------------
 * Descricao : Trata a requisicao "read by type", retornando os atributos do
 *             tipo solicitado no intervalo de handles pedido.
 ******************************************************************************/
static wiced_bt_gatt_status_t app_bt_gatt_req_read_by_type_handler(
	uint16_t conn_id, wiced_bt_gatt_opcode_t opcode,
	wiced_bt_gatt_read_by_type_t *p_read_req, uint16_t len_requested,
	uint16_t *p_error_handle) {
	gatt_db_lookup_table_t *puAttribute;
	uint16_t attr_handle = p_read_req->s_handle;
	uint8_t *p_rsp = app_alloc_buffer(len_requested);
	uint8_t pair_len = 0;
	int used_len = 0;

	if (NULL == p_rsp)
		return WICED_BT_GATT_INSUF_RESOURCE;

	while (WICED_TRUE) {
		*p_error_handle = attr_handle;
		attr_handle = wiced_bt_gatt_find_handle_by_type(
			attr_handle, p_read_req->e_handle, &p_read_req->uuid);
		if (0 == attr_handle)
			break;
		if (NULL == (puAttribute = le_app_find_by_handle(attr_handle))) {
			app_free_buffer(p_rsp);
			return WICED_BT_GATT_INVALID_HANDLE;
		}
		int filled = wiced_bt_gatt_put_read_by_type_rsp_in_stream(
			p_rsp + used_len, len_requested - used_len, &pair_len, attr_handle,
			puAttribute->cur_len, puAttribute->p_data);
		if (0 == filled)
			break;
		used_len += filled;
		attr_handle++;
	}

	if (0 == used_len) {
		app_free_buffer(p_rsp);
		return WICED_BT_GATT_INVALID_HANDLE;
	}
	return wiced_bt_gatt_server_send_read_by_type_rsp(
		conn_id, opcode, pair_len, used_len, p_rsp, (void *)app_free_buffer);
}
