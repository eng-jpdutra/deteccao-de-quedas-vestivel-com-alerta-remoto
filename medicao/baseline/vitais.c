/*******************************************************************************
 * Arquivo    : vitais.c
 * -----------------------------------------------------------------------------
 * Descricao  : Modulo de sinais vitais (batimento + oximetria) - TRABALHO
 *              FUTURO. Mantido como demonstracao de arquitetura: a tarefa e
 *              reativa (mede sob demanda), usa o mutex de I2C e notifica por
 *              BLE. A leitura real do MAX30102 nao esta no escopo entregavel;
 *              aqui ha um "sensor falso" que devolve valores fixos.
 *
 * Como ativar (no futuro): implementar a leitura I2C real do MAX30102 dentro
 *              de medir_vitais_fake() (renomeando-a) e religar o gatilho
 *              EVT_MEDIR_VITAIS (hoje desligado na tarefa de UI).
 *
 * Nota RTOS  : a espera longa fica FORA do mutex - o mutex protege SO a
 *              transacao I2C real, nunca uma espera. (Licao aprendida: segurar
 *              o mutex durante um vTaskDelay atrasava a deteccao de queda.)
 ******************************************************************************/

#include "vitais.h"

#include "GeneratedSource/cycfg_gatt_db.h"
#include "comum.h"
#include "stdio.h"
#include "wiced_bt_gatt.h"
#include <FreeRTOS.h>
#include <semphr.h>
#include <task.h>

/*******************************************************************************
 * Funcao: notificar_vitais
 * ----------------------------------------------------------------------------
 * Descricao : Envia os 2 bytes [batimento, SpO2] pela caracteristica BLE
 *             "Vitals", se houver conexao ativa e notificacao habilitada.
 * Parametros: bpm  - batimentos por minuto; spo2 - saturacao de oxigenio (%).
 * Retorno   : nenhum.
 ******************************************************************************/
static void notificar_vitais(uint8_t bpm, uint8_t spo2) {
	if ((0 != g_id_conexao_ble) &&
		(app_fallservice_vitals_client_char_config[0] &
		 GATT_CLIENT_CONFIG_NOTIFICATION)) {
		app_fallservice_vitals[0] = bpm;
		app_fallservice_vitals[1] = spo2;
		wiced_bt_gatt_server_send_notification(
			g_id_conexao_ble, HDLC_FALLSERVICE_VITALS_VALUE,
			app_fallservice_vitals_len, app_fallservice_vitals, NULL);
	}
}

/*******************************************************************************
 * Funcao: medir_vitais_fake
 * ----------------------------------------------------------------------------
 * Descricao : SENSOR FALSO - simula uma medicao que "demora" ~3 s e devolve
 *             valores fixos. Quando o MAX30102 real entrar, so o miolo desta
 *             funcao muda; toda a arquitetura ao redor ja esta validada.
 * Parametros: bpm  [saida] - batimento simulado; spo2 [saida] - SpO2 simulado.
 * Retorno   : nenhum.
 ******************************************************************************/
static void medir_vitais_fake(uint8_t *bpm, uint8_t *spo2) {
	/* A espera longa fica FORA do mutex (nao acessa o barramento). */
	vTaskDelay(pdMS_TO_TICKS(3000)); /* simula os segundos de medicao */

	/* [MUTEX I2C] no sensor real, cada leitura I2C pega/solta o mutex aqui. */
	xSemaphoreTake(g_mutex_i2c, portMAX_DELAY);
	/* ... aqui, no futuro, virao as leituras I2C reais do MAX30102 ... */
	xSemaphoreGive(g_mutex_i2c);

	*bpm = 75; /* valores falsos fixos */
	*spo2 = 98;
}

/*******************************************************************************
 * Funcao: tarefa_vitais
 * ----------------------------------------------------------------------------
 * Descricao : Tarefa reativa - dorme ate EVT_MEDIR_VITAIS, mede (sensor falso)
 *             e notifica por BLE. Hoje fica OCIOSA, pois o gatilho automatico
 *             foi desligado na tarefa de UI (vitais estao como trabalho futuro).
 * Parametros: arg - nao utilizado.
 * Retorno   : nao retorna (laco infinito).
 ******************************************************************************/
void tarefa_vitais(void *arg) {
	(void)arg;
	g_handle_tarefa_vitais = xTaskGetCurrentTaskHandle();

	for (;;) {
		uint32_t eventos = 0;
		xTaskNotifyWait(0x00, 0xFFFFFFFF, &eventos, portMAX_DELAY);

		if (eventos & EVT_MEDIR_VITAIS) {
			printf(">> Medindo vitais...\r\n");
			uint8_t bpm = 0, spo2 = 0;
			medir_vitais_fake(&bpm, &spo2);
			printf(">> Vitais: %u bpm, SpO2 %u%%\r\n", bpm, spo2);
			notificar_vitais(bpm, spo2);
		}
	}
}
