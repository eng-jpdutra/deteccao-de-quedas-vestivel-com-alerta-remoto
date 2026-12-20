/*******************************************************************************
 * Arquivo    : ble_servico.c
 * -----------------------------------------------------------------------------
 * Descricao  : Camada de comunicacao BLE (GATT). Reune a "plumbing" herdada do
 *              exemplo LE Find Me (pilha AIROC): registro da pilha, callbacks de
 *              gerenciamento e de eventos GATT, handlers de leitura/escrita, e
 *              a criacao das tarefas da aplicacao apos a pilha ficar pronta.
 *              Inclui a nossa caracteristica FallStatus e a funcao de
 *              notificacao (ble_notificar_fallstatus).
 *
 * Convencao  : os simbolos herdados do Find Me/AIROC mantem os nomes ORIGINAIS
 *              em ingles (le_app_*, app_bt_*, ias/adv_led_update) - a pilha
 *              espera esses nomes. Apenas o que NOS criamos usa portugues.
 *
 * Nota       : os dois LEDs mono de usuario (IAS/advertising) do exemplo Find
 *              Me foram mantidos; o LED RGB (na camada de UI) e a fonte de
 *              status principal do projeto.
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
#include "stdio.h"
#include "ui_saude.h"
#include "vitais.h"
#include "wiced_bt_stack.h"
#include "wiced_memory.h"
#include <FreeRTOS.h>
#include <string.h>
#include <task.h>

/*******************************************************************************
 * Macros e tipos internos (plumbing do Find Me)
 ******************************************************************************/
#define IAS_LED_PWM_FREQUENCY (1)
#define ADV_LED_PWM_FREQUENCY (1)

enum {
	LED_ON_DUTY_CYCLE = 0,
	LED_BLINKING_DUTY_CYCLE = 50,
	LED_OFF_DUTY_CYCLE = 100
} led_duty_cycles;

#define IAS_ALERT_LEVEL_LOW (0u)
#define IAS_ALERT_LEVEL_MID (1u)
#define IAS_ALERT_LEVEL_HIGH (2u)

/* Prioridades das tarefas: queda (alta) > vitais (media) > ui/saude (baixa). */
#define FALL_TASK_PRIORITY (3)
#define VITALS_TASK_PRIORITY (2)
#define HEALTH_UI_TASK_PRIORITY (1)

typedef enum {
	APP_BT_ADV_OFF_CONN_OFF,
	APP_BT_ADV_ON_CONN_OFF,
	APP_BT_ADV_OFF_CONN_ON
} app_bt_adv_conn_mode_t;

/*******************************************************************************
 * Variaveis internas (plumbing)
 ******************************************************************************/
static cyhal_pwm_t ias_led_pwm;
#ifdef CYBSP_USER_LED2
static cyhal_pwm_t adv_led_pwm;
#endif

static app_bt_adv_conn_mode_t app_bt_adv_conn_state = APP_BT_ADV_OFF_CONN_OFF;

/*******************************************************************************
 * Prototipos internos (plumbing - nomes originais do Find Me)
 ******************************************************************************/
static void ias_led_update(void);
static void adv_led_update(void);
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
 * Descricao : Envia o FallStatus por notificacao BLE, se conectado e com
 *             notificacao habilitada pelo cliente.
 * Parametros: status - 0 (normal), 1 (possivel queda) ou 2 (alta confianca).
 * Retorno   : nenhum.
 ******************************************************************************/
void ble_notificar_fallstatus(uint8_t status) {
	if ((0 != g_id_conexao_ble) &&
		(app_fallservice_fallstatus_client_char_config[0] &
		 GATT_CLIENT_CONFIG_NOTIFICATION)) {
		app_fallservice_fallstatus[0] = status;
		wiced_bt_gatt_server_send_notification(
			g_id_conexao_ble, HDLC_FALLSERVICE_FALLSTATUS_VALUE,
			app_fallservice_fallstatus_len, app_fallservice_fallstatus, NULL);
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
			printf("Endereco BT local: ");
			print_bd_address(bda);
			le_app_init();
		} else {
			printf("Bluetooth desabilitado\n");
		}
		break;

	case BTM_BLE_ADVERT_STATE_CHANGED_EVT:
		p_adv_mode = &p_event_data->ble_advert_state_changed;
		if (BTM_BLE_ADVERT_OFF == *p_adv_mode) {
			if (0 == g_id_conexao_ble)
				app_bt_adv_conn_state = APP_BT_ADV_OFF_CONN_OFF;
			else
				app_bt_adv_conn_state = APP_BT_ADV_OFF_CONN_ON;
		} else {
			app_bt_adv_conn_state = APP_BT_ADV_ON_CONN_OFF;
		}
		adv_led_update();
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
 *             LEDs do Find Me, dados de advertising, registra o GATT, inicia o
 *             I2C e o mutex, e CRIA as tarefas (queda, vitais, ui/saude).
 ******************************************************************************/
static void le_app_init(void) {
	cy_rslt_t cy_result = CY_RSLT_SUCCESS;
	wiced_result_t wiced_result = WICED_BT_SUCCESS;
	wiced_bt_gatt_status_t gatt_status = WICED_BT_GATT_SUCCESS;

	/* LED de alerta IAS (Find Me) */
	cy_result =
		cyhal_pwm_init_adv(&ias_led_pwm, CYBSP_USER_LED1, NC,
						   CYHAL_PWM_RIGHT_ALIGN, true, 0u, false, NULL);
	if (CY_RSLT_SUCCESS != cy_result)
		CY_ASSERT(0);
	ias_led_update();

#ifdef CYBSP_USER_LED2
	cy_result =
		cyhal_pwm_init_adv(&adv_led_pwm, CYBSP_USER_LED2, NC,
						   CYHAL_PWM_RIGHT_ALIGN, true, 0u, false, NULL);
	if (CY_RSLT_SUCCESS != cy_result)
		CY_ASSERT(0);
#endif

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
		printf("Falha no I2C init!\n");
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
		printf("Falha ao iniciar advertisement!\n");
		CY_ASSERT(0);
	}

	/* --- Criacao das tarefas da aplicacao --- */
	if (pdPASS != xTaskCreate(tarefa_queda, "Tarefa Queda", 2048, NULL,
							  FALL_TASK_PRIORITY, &g_handle_tarefa_queda)) {
		printf("Falha ao criar a Tarefa Queda!\n");
		CY_ASSERT(0);
	}
	if (pdPASS != xTaskCreate(tarefa_vitais, "Tarefa Vitais", 2048, NULL,
							  VITALS_TASK_PRIORITY, &g_handle_tarefa_vitais)) {
		printf("Falha ao criar a Tarefa Vitais!\n");
		CY_ASSERT(0);
	}
	if (pdPASS != xTaskCreate(tarefa_ui_saude, "Tarefa UI/Saude", 1024, NULL,
							  HEALTH_UI_TASK_PRIORITY, NULL)) {
		printf("Falha ao criar a Tarefa UI/Saude!\n");
		CY_ASSERT(0);
	}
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
					ias_led_update();
					break;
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
		printf("Write em handle invalido: 0x%x\n", attr_handle);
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
			printf("Conectado. Conn ID %d\n", p_conn_status->conn_id);
			g_id_conexao_ble = p_conn_status->conn_id;
			if (g_estado_sistema != EST_PROBLEMA)
				g_estado_sistema = EST_OK;
			app_bt_adv_conn_state = APP_BT_ADV_OFF_CONN_ON;
		} else {
			printf("Desconectado. Motivo: %s\n",
				   get_bt_gatt_disconn_reason_name(p_conn_status->reason));
			g_id_conexao_ble = 0;
			if (g_estado_sistema != EST_PROBLEMA)
				g_estado_sistema = EST_ATENCAO;
			wiced_bt_start_advertisements(BTM_BLE_ADVERT_UNDIRECTED_HIGH, 0,
										  NULL);
			app_bt_adv_conn_state = APP_BT_ADV_ON_CONN_OFF;
			ias_led_update();
		}
		adv_led_update();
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
 * Funcao: adv_led_update  (plumbing Find Me)
 * ----------------------------------------------------------------------------
 * Descricao : Atualiza o LED de advertising/conexao (LED de usuario mono do
 *             Find Me), conforme o estado de advertising/conexao.
 ******************************************************************************/
void adv_led_update(void) {
#ifdef CYBSP_USER_LED2
	cy_rslt_t cy_result = CY_RSLT_SUCCESS;
	cyhal_pwm_stop(&adv_led_pwm);
	switch (app_bt_adv_conn_state) {
	case APP_BT_ADV_OFF_CONN_OFF:
		cy_result = cyhal_pwm_set_duty_cycle(&adv_led_pwm, LED_OFF_DUTY_CYCLE,
											 ADV_LED_PWM_FREQUENCY);
		break;
	case APP_BT_ADV_ON_CONN_OFF:
		cy_result = cyhal_pwm_set_duty_cycle(
			&adv_led_pwm, LED_BLINKING_DUTY_CYCLE, ADV_LED_PWM_FREQUENCY);
		break;
	case APP_BT_ADV_OFF_CONN_ON:
		cy_result = cyhal_pwm_set_duty_cycle(&adv_led_pwm, LED_ON_DUTY_CYCLE,
											 ADV_LED_PWM_FREQUENCY);
		break;
	default:
		cy_result = cyhal_pwm_set_duty_cycle(&adv_led_pwm, LED_OFF_DUTY_CYCLE,
											 ADV_LED_PWM_FREQUENCY);
		break;
	}
	(void)cy_result;
	cyhal_pwm_start(&adv_led_pwm);
#endif
}

/*******************************************************************************
 * Funcao: ias_led_update  (plumbing Find Me)
 * ----------------------------------------------------------------------------
 * Descricao : Atualiza o LED de alerta IAS conforme o nivel de alerta escrito
 *             pelo cliente (so quando conectado).
 ******************************************************************************/
static void ias_led_update(void) {
	cy_rslt_t cy_result = CY_RSLT_SUCCESS;
	cyhal_pwm_stop(&ias_led_pwm);
	if (APP_BT_ADV_OFF_CONN_ON == app_bt_adv_conn_state) {
		switch (app_ias_alert_level[0]) {
		case IAS_ALERT_LEVEL_LOW:
			cy_result = cyhal_pwm_set_duty_cycle(
				&ias_led_pwm, LED_OFF_DUTY_CYCLE, IAS_LED_PWM_FREQUENCY);
			break;
		case IAS_ALERT_LEVEL_MID:
			cy_result = cyhal_pwm_set_duty_cycle(
				&ias_led_pwm, LED_BLINKING_DUTY_CYCLE, IAS_LED_PWM_FREQUENCY);
			break;
		case IAS_ALERT_LEVEL_HIGH:
		default:
			cy_result = cyhal_pwm_set_duty_cycle(
				&ias_led_pwm, LED_ON_DUTY_CYCLE, IAS_LED_PWM_FREQUENCY);
			break;
		}
	} else {
		cy_result = cyhal_pwm_set_duty_cycle(&ias_led_pwm, LED_OFF_DUTY_CYCLE,
											 IAS_LED_PWM_FREQUENCY);
	}
	(void)cy_result;
	cyhal_pwm_start(&ias_led_pwm);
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
