/*******************************************************************************
 * Arquivo    : ui_saude.c
 * -----------------------------------------------------------------------------
 * Descricao  : Camada de interface com o usuario e de "saude" do sistema.
 *              Responsavel por: (1) refletir o estado do sistema no LED RGB, e
 *              o "ajuda a caminho" no LED8; (2) emitir o heartbeat (sinal de
 *              vida) periodico ao gateway; (3) pedir o reinicio do anuncio BLE
 *              quando ele expira; (4) alimentar o watchdog.
 *
 * Papel RTOS : e a tarefa PERIODICA do sistema (roda a cada ~100 ms). Cutuca a
 *              tarefa de queda para o heartbeat, mantendo TODO o envio BLE
 *              concentrado numa unica tarefa (evita duas tarefas na pilha BLE).
 *
 * Cores      : Verde = ok | Amarelo = atencao/sistema | Vermelho = alerta (fixo
 *              na queda, piscando rapido no pedido de socorro) | Magenta = o
 *              sensor de movimento nao responde | Branco = inicializando.
 *
 * Watchdog   : esta tarefa tem a menor prioridade, entao um travamento que ocupe
 *              o processador a impede de rodar e o watchdog reinicia a placa. Um
 *              travamento que so BLOQUEIA a tarefa de queda (um impasse, uma
 *              espera sem fim) nao impede: por isso a UI tambem pede a ela uma
 *              prova de vida por segundo e para de alimentar o watchdog se a
 *              resposta nao vier.
 *
 * Energia    : o LED e acionado por GPIO, sem PWM. Um contador PWM ativo recusa
 *              a entrada em Deep Sleep, e o sistema nunca dormiria. Em repouso o
 *              LED so pisca; o vermelho do alerta continua fixo, de proposito.
 ******************************************************************************/

#include "ui_saude.h"

#include "ble_servico.h"
#include "caixa_preta.h"
#include "comum.h"
#include "cybsp.h"
#include "deteccao_queda.h" /* HEARTBEAT_MS */
#include "medicao.h"
#include "stdio.h"
#include <FreeRTOS.h>
#include <task.h>

/*******************************************************************************
 * Funcao: pintar_led
 * ----------------------------------------------------------------------------
 * Descricao : Acende ou apaga cada canal do LED RGB (ativo em nivel baixo).
 * Parametros: r, g, b - true acende o canal.
 * Retorno   : nenhum.
 ******************************************************************************/
static void pintar_led(bool r, bool g, bool b) {
	cyhal_gpio_write(CYBSP_LED_RGB_RED, r ? CYBSP_LED_STATE_ON : CYBSP_LED_STATE_OFF);
	cyhal_gpio_write(CYBSP_LED_RGB_GREEN, g ? CYBSP_LED_STATE_ON : CYBSP_LED_STATE_OFF);
	cyhal_gpio_write(CYBSP_LED_RGB_BLUE, b ? CYBSP_LED_STATE_ON : CYBSP_LED_STATE_OFF);
}

#ifndef SEM_WATCHDOG
/* Ciclos do ILO (32768 Hz) em WATCHDOG_MS, a mesma conta do cyhal_wdt_init.
 * Entre 4000 e 6000 ms a HAL nao arredonda o tempo nem ignora bits do contador,
 * e por isso a conta de alimentar_watchdog fica igual a dela. */
#define CICLOS_WATCHDOG \
	((uint32_t)(((uint64_t)WATCHDOG_MS * CY_SYSCLK_ILO_FREQ) / 1000u))
_Static_assert((WATCHDOG_MS >= 4000) && (WATCHDOG_MS <= 6000),
			   "alimentar_watchdog supoe WATCHDOG_MS entre 4000 e 6000 ms");

/*******************************************************************************
 * Funcao: alimentar_watchdog
 * ----------------------------------------------------------------------------
 * Descricao : Faz o mesmo que o cyhal_wdt_kick da HAL 2.7.4, com uma correcao.
 *             A HAL calcula o novo valor de comparacao como (contador +
 *             CICLOS_WATCHDOG) modulo 65536, que pode dar 0xFFFF; mas a PDL
 *             (Cy_WDT_SetMatch) aceita no maximo 0xFFFE, e no build Debug o
 *             assert dela para o processador (instrucao bkpt). Com 6000 ms,
 *             CICLOS_WATCHDOG e multiplo de 65536 e a conta da o proprio
 *             contador: basta ele estar em 0xFFFF no instante da alimentacao.
 *             Sao 10 alimentacoes por segundo, cada uma com 1 chance em 65536:
 *             um travamento a cada ~1,8 h, em media. Era essa a causa dos
 *             reinicios pelo watchdog vistos nos testes longos.
 *             Aqui o 0xFFFF vira 0xFFFE: o prazo encurta 1 ciclo do ILO (~31 us).
 *             Nao ha HAL mais nova que corrija: a 2.7.4 e a ultima versao, e o
 *             ramo principal da Infineon (de 02/09/2025, conferido em 21/11/2026)
 *             tem a mesma conta. Por isso esta funcao continua necessaria.
 * Parametros: nenhum.
 * Retorno   : nenhum.
 ******************************************************************************/
static void alimentar_watchdog(void) {
	Cy_WDT_Unlock();
	Cy_WDT_ClearWatchdog();
	uint32_t volta = 2UL << (WDT_MAX_IGNORE_BITS - Cy_WDT_GetIgnoreBits());
	uint32_t comparacao = (Cy_WDT_GetCount() + CICLOS_WATCHDOG) % volta;
	if (comparacao > WDT_MAX_MATCH_VALUE - 1u)
		comparacao = WDT_MAX_MATCH_VALUE - 1u;
	Cy_WDT_SetMatch(comparacao);
	Cy_WDT_Lock();
}
#endif /* SEM_WATCHDOG */

#if defined(TESTE_WDT_LIMITE) && !defined(SEM_WATCHDOG)
/*******************************************************************************
 * Funcao: testar_limite_watchdog
 * ----------------------------------------------------------------------------
 * Descricao : Build de teste (firmware.ps1 -TesteWatchdogLimite). Espera o
 *             contador do watchdog chegar ao valor que leva a comparacao a
 *             0xFFFF e alimenta nesse instante, uma vez. Reproduz em segundos o
 *             defeito que nos testes longos levava horas para aparecer.
 *             TESTE_WDT_LIMITE=1 usa alimentar_watchdog (a placa segue normal);
 *             TESTE_WDT_LIMITE=2 usa o cyhal_wdt_kick (o assert para o
 *             processador e o watchdog reinicia a placa).
 * Parametros: watchdog - objeto da HAL, usado so com TESTE_WDT_LIMITE=2.
 * Retorno   : nenhum.
 ******************************************************************************/
static void testar_limite_watchdog(cyhal_wdt_t *watchdog) {
	(void)watchdog;
	uint32_t volta = 2UL << (WDT_MAX_IGNORE_BITS - Cy_WDT_GetIgnoreBits());
	uint32_t alvo = (WDT_MAX_MATCH_VALUE + volta - (CICLOS_WATCHDOG % volta)) % volta;
	printf("[teste] alimentando o watchdog com o contador em 0x%04lX, pela %s\r\n",
		   (unsigned long)alvo,
		   (2 == TESTE_WDT_LIMITE) ? "funcao da HAL" : "funcao corrigida");

	/* Uma volta do contador leva ~2 s; desiste depois de 3 s (sem alimentar
	 * por mais tempo que isso, o proprio watchdog reiniciaria a placa). */
	TickType_t inicio = xTaskGetTickCount();
	bool alimentou = false;
	while (!alimentou && (xTaskGetTickCount() - inicio) < pdMS_TO_TICKS(3000)) {
		taskENTER_CRITICAL();
		if (Cy_WDT_GetCount() == alvo) {
#if (2 == TESTE_WDT_LIMITE)
			cyhal_wdt_kick(watchdog);
#else
			alimentar_watchdog();
#endif
			alimentou = true;
		}
		taskEXIT_CRITICAL();
	}
	if (alimentou)
		printf("[teste] alimentado; comparacao gravada: 0x%04lX\r\n",
			   (unsigned long)Cy_WDT_GetMatch());
	else
		printf("[teste] o contador nao foi pego no valor certo; repita o teste\r\n");
}
#endif /* TESTE_WDT_LIMITE */

/*******************************************************************************
 * Funcao: tarefa_ui_saude
 * ----------------------------------------------------------------------------
 * Descricao : Inicializa o LED RGB e entra no laco periodico: a cada ciclo,
 *             pinta o RGB conforme g_estado_sistema; a cada 60 s, cutuca a
 *             tarefa de queda (EVT_HEARTBEAT) para o envio do sinal de vida.
 * Parametros: arg - nao utilizado.
 * Retorno   : nao retorna (laco infinito).
 ******************************************************************************/
void tarefa_ui_saude(void *arg) {
	(void)arg;

	int cont_heartbeat = 0;
	int cont_pisca = 0;
	int cont_anuncio = 0;
	int cont_vivo = 0;
	int ciclos_sem_resposta = 0;
	uint32_t batidas_vistas = 0;
	bool queda_muda = false;
	bool pisca_socorro = false;
	const int CICLOS_HEARTBEAT = HEARTBEAT_MS / UI_SAUDE_PERIODO_MS; /* 60 s */
	const int CICLOS_HEARTBEAT_ALERTA = HEARTBEAT_ALERTA_MS / UI_SAUDE_PERIODO_MS;
	const int CICLOS_PISCA = UI_PISCA_PERIODO_MS / UI_SAUDE_PERIODO_MS;
	const int CICLOS_ANUNCIO = 1000 / UI_SAUDE_PERIODO_MS;
	const int CICLOS_VIVO = PROVA_DE_VIDA_MS / UI_SAUDE_PERIODO_MS;
	const int CICLOS_QUEDA_MUDA = QUEDA_MUDA_MS / UI_SAUDE_PERIODO_MS;

	cyhal_gpio_init(CYBSP_LED_RGB_RED, CYHAL_GPIO_DIR_OUTPUT,
					CYHAL_GPIO_DRIVE_STRONG, CYBSP_LED_STATE_OFF);
	cyhal_gpio_init(CYBSP_LED_RGB_GREEN, CYHAL_GPIO_DIR_OUTPUT,
					CYHAL_GPIO_DRIVE_STRONG, CYBSP_LED_STATE_OFF);
	cyhal_gpio_init(CYBSP_LED_RGB_BLUE, CYHAL_GPIO_DIR_OUTPUT,
					CYHAL_GPIO_DRIVE_STRONG, CYBSP_LED_STATE_OFF);
	cyhal_gpio_init(CYBSP_USER_LED1, CYHAL_GPIO_DIR_OUTPUT,
					CYHAL_GPIO_DRIVE_STRONG, CYBSP_LED_STATE_OFF);

	/* O watchdog fica nesta tarefa porque ela tem a MENOR prioridade: se ela
	 * roda, o escalonador esta vivo e nenhuma tarefa acima dela esta presa num
	 * laco. Uma tarefa bloqueada nao aparece assim: para isso ha a prova de vida. */
#ifndef SEM_WATCHDOG
	static cyhal_wdt_t watchdog;
	bool watchdog_ok = (CY_RSLT_SUCCESS == cyhal_wdt_init(&watchdog, WATCHDOG_MS));
	if (!watchdog_ok)
		printf("Falha ao iniciar o watchdog\r\n");
#endif

	for (;;) {
		/* Em repouso, aceso em apenas um ciclo por periodo de pisca. */
		cont_pisca = (cont_pisca + 1) % CICLOS_PISCA;
		bool aceso = !UI_PISCA_EM_REPOUSO || (cont_pisca == 0);

		/* --- Reflete o estado do sistema no LED RGB --- */
		switch (g_estado_sistema) {
		case EST_INICIALIZANDO:
			pintar_led(true, true, true);
			break;
		case EST_OK:
			pintar_led(false, aceso, false);
			break;
		case EST_ATENCAO:
			pintar_led(aceso, aceso, false);
			break;
		case EST_PROBLEMA:
			/* Queda: vermelho fixo. Socorro: pisca a cada ciclo, para a pessoa
			 * ver que o pedido saiu, mesmo com o vermelho de uma queda ja aceso. */
			pisca_socorro = !pisca_socorro;
			pintar_led((QUEDA_SOCORRO != deteccao_queda_nivel()) || pisca_socorro,
					   false, false);
			break;
		case EST_FALHA:
			pintar_led(true, false, true); /* magenta fixo: nao detecta quedas */
			break;
		}

		/* --- LED8: um cuidador confirmou o alerta que ainda esta pendente --- */
		bool ajuda = (EST_PROBLEMA == g_estado_sistema) && g_ajuda_a_caminho;
		cyhal_gpio_write(CYBSP_USER_LED1,
						 ajuda ? CYBSP_LED_STATE_ON : CYBSP_LED_STATE_OFF);

		/* --- Heartbeat BLE a cada 60 s, ou a cada 5 s com alerta aberto (cutuca
		 * a tarefa de queda, dona do envio BLE de status). --- */
		int ciclos_heartbeat = (EST_PROBLEMA == g_estado_sistema)
								   ? CICLOS_HEARTBEAT_ALERTA
								   : CICLOS_HEARTBEAT;
		if (++cont_heartbeat >= ciclos_heartbeat) {
			cont_heartbeat = 0;
			if (g_handle_tarefa_queda != NULL)
				xTaskNotify(g_handle_tarefa_queda, EVT_HEARTBEAT, eSetBits);
		}

		/* --- Prova de vida da tarefa de queda: um pedido por segundo. Se o
		 * contador dela parar por QUEDA_MUDA_MS, o watchdog deixa de ser
		 * alimentado e reinicia a placa. --- */
		if (++cont_vivo >= CICLOS_VIVO) {
			cont_vivo = 0;
			if (g_handle_tarefa_queda != NULL)
				xTaskNotify(g_handle_tarefa_queda, EVT_VIVO, eSetBits);
		}
		if (g_batidas_queda != batidas_vistas) {
			batidas_vistas = g_batidas_queda;
			ciclos_sem_resposta = 0;
		} else if (++ciclos_sem_resposta >= CICLOS_QUEDA_MUDA && !queda_muda) {
			queda_muda = true;
			printf("*** A tarefa de queda não responde há %d s: o watchdog vai "
				   "reiniciar a placa ***\r\n",
				   QUEDA_MUDA_MS / 1000);
		}

		/* --- Anuncio expirado sem gateway: pede o reinicio apos 1 s. A espera
		 * evita reanunciar durante uma conexao que ainda esta se completando. --- */
		if (ble_anuncio_parado()) {
			if (++cont_anuncio >= CICLOS_ANUNCIO) {
				cont_anuncio = 0;
				if (g_handle_tarefa_queda != NULL)
					xTaskNotify(g_handle_tarefa_queda, EVT_ANUNCIO, eSetBits);
			}
		} else {
			cont_anuncio = 0;
		}

		MED_SERVICO_UI();

		bool alimentou = false;
#ifndef SEM_WATCHDOG
#ifdef TESTE_WATCHDOG
		/* Build de teste: simula um travamento 30 s apos o boot. */
		if (xTaskGetTickCount() > pdMS_TO_TICKS(30000))
			watchdog_ok = false;
#endif
		if (watchdog_ok && !queda_muda) {
			alimentar_watchdog();
			alimentou = true;
		}
#ifdef TESTE_WDT_LIMITE
		static bool limite_testado = false;
		if (!limite_testado && xTaskGetTickCount() > pdMS_TO_TICKS(30000)) {
			limite_testado = true;
			testar_limite_watchdog(&watchdog);
		}
#endif
#endif
		/* Sinal de vida para a caixa-preta (diagnostico do proximo reinicio). */
		caixa_preta_ui(alimentou);

		vTaskDelay(pdMS_TO_TICKS(UI_SAUDE_PERIODO_MS));
	}
}
