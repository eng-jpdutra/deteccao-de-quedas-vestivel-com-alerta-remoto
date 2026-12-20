/*******************************************************************************
 * Arquivo    : ui_saude.c
 * -----------------------------------------------------------------------------
 * Descricao  : Camada de interface com o usuario e de "saude" do sistema.
 *              Responsavel por: (1) refletir o estado do sistema no LED RGB;
 *              (2) emitir o heartbeat (sinal de vida) periodico ao gateway.
 *
 * Papel RTOS : e a tarefa PERIODICA do sistema (roda a cada ~100 ms). Cutuca a
 *              tarefa de queda para o heartbeat, mantendo TODO o envio BLE
 *              concentrado numa unica tarefa (evita duas tarefas na pilha BLE).
 *
 * Cores      : Verde = ok | Amarelo = atencao/sistema | Vermelho = problema
 *              (queda) | Branco = inicializando.
 ******************************************************************************/

#include "ui_saude.h"

#include "comum.h"
#include "cy_rgb_led.h" /* lib "rgb-led" (adicionar pelo Library Manager) */
#include "cybsp.h"
#include "deteccao_queda.h" /* HEARTBEAT_MS */
#include "stdio.h"
#include <FreeRTOS.h>
#include <task.h>

/*******************************************************************************
 * Funcao: tarefa_ui_saude
 * ----------------------------------------------------------------------------
 * Descricao : Inicializa o LED RGB e entra no laco periodico: a cada ciclo,
 *             pinta o RGB conforme g_estado_sistema; a cada 60 s, cutuca a
 *             tarefa de queda (EVT_HEARTBEAT) para o envio do sinal de vida.
 * Parametros: arg - nao utilizado.
 * Retorno   : nao retorna (laco infinito).
 * Observacao : o gatilho automatico de VITAIS (teste dos 20 s) esta DESLIGADO -
 *             vitais sao trabalho futuro. O bloco fica comentado como
 *             referencia para reativacao.
 ******************************************************************************/
void tarefa_ui_saude(void *arg) {
	(void)arg;

	int cont_heartbeat = 0;
	const int CICLOS_HEARTBEAT = HEARTBEAT_MS / UI_SAUDE_PERIODO_MS; /* 60 s */

	/* Inicializa o RGB (a lib cuida do PWM e da polaridade active-low). Se a
	 * cor sair invertida, troque CY_RGB_LED_ACTIVE_LOW por _ACTIVE_HIGH. */
	if (CY_RSLT_SUCCESS !=
		cy_rgb_led_init(CYBSP_LED_RGB_RED, CYBSP_LED_RGB_GREEN,
						CYBSP_LED_RGB_BLUE, CY_RGB_LED_ACTIVE_LOW)) {
		printf("Falha ao iniciar o RGB!\n");
	}

	for (;;) {
		/* --- Reflete o estado do sistema no LED RGB --- */
		switch (g_estado_sistema) {
		case EST_INICIALIZANDO:
			cy_rgb_led_on(CY_RGB_LED_COLOR_WHITE, CY_RGB_LED_MAX_BRIGHTNESS);
			break;
		case EST_OK:
			cy_rgb_led_on(CY_RGB_LED_COLOR_GREEN, CY_RGB_LED_MAX_BRIGHTNESS);
			break;
		case EST_ATENCAO:
			cy_rgb_led_on(CY_RGB_LED_COLOR_YELLOW, CY_RGB_LED_MAX_BRIGHTNESS);
			break;
		case EST_PROBLEMA:
			cy_rgb_led_on(CY_RGB_LED_COLOR_RED, CY_RGB_LED_MAX_BRIGHTNESS);
			break;
		}

		/* --- Heartbeat BLE a cada 60 s (cutuca a tarefa de queda, dona do
		 * envio BLE de status). --- */
		if (++cont_heartbeat >= CICLOS_HEARTBEAT) {
			cont_heartbeat = 0;
			if (g_handle_tarefa_queda != NULL)
				xTaskNotify(g_handle_tarefa_queda, EVT_HEARTBEAT, eSetBits);
		}

		/* --- (DESLIGADO) Gatilho automatico de vitais - trabalho futuro. ---
		 * Para reativar a demonstracao de vitais, restaure este bloco e o
		 * define VITAIS_TESTE_MS:
		 *
		 * if (++cont_vitais >= CICLOS_VITAIS) {
		 *     cont_vitais = 0;
		 *     if (g_handle_tarefa_vitais != NULL)
		 *         xTaskNotify(g_handle_tarefa_vitais, EVT_MEDIR_VITAIS,
		 *                     eSetBits);
		 * }
		 */

		vTaskDelay(pdMS_TO_TICKS(UI_SAUDE_PERIODO_MS));
	}
}
