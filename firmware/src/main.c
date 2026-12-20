/******************************************************************************
 * Copyright 2020-2025, Cypress Semiconductor Corporation (an Infineon company)
 * or an affiliate of Cypress Semiconductor Corporation. All rights reserved.
 * SPDX-License-Identifier: LicenseRef-Infineon-EULA. Fornecido AS-IS, sem
 * garantias. Uso apenas conforme a EULA que acompanha o pacote. (Bloco de
 * licenca preservado por exigencia de copyright do fabricante.)
 ******************************************************************************/

/*******************************************************************************
 * Arquivo    : main.c
 * -----------------------------------------------------------------------------
 * Descricao  : Ponto de entrada do firmware e "amarracao" dos modulos. Aqui sao
 *              DEFINIDAS (uma unica vez) as variaveis globais partilhadas
 *              declaradas em comum.h, e feita a inicializacao geral: board,
 *              UART de depuracao e pilha BLE. As tarefas sao criadas quando a
 *              pilha fica pronta (ver ble_servico.c / le_app_init).
 *
 * Projeto    : Prototipo vestivel de DETECCAO DE QUEDAS com alerta remoto a
 *              cuidadores. PSoC 6 BLE + FreeRTOS. (TCC - Eng. Computacao,
 *              UNILINS.)
 *
 * Modulos    : deteccao_queda (nucleo), ble_servico (comunicacao), ui_saude
 *              (LED RGB + heartbeat + watchdog), caixa_preta (diagnostico de um
 *              reinicio pelo watchdog), registro_eventos (o que aconteceu, ate o
 *              gateway confirmar) e tela (E-INK, opcional).
 ******************************************************************************/

#include "ble_servico.h"
#include "caixa_preta.h"
#include "comum.h"
#include "cy_retarget_io.h"
#include "registro_eventos.h"
#include "cybsp.h"
#include "stdio.h"
#include "wiced_bt_stack.h"
#include <FreeRTOS.h>
#include <task.h>

/*******************************************************************************
 * DEFINICAO das variaveis globais partilhadas (declaradas em comum.h)
 * -----------------------------------------------------------------------------
 * Estas variaveis "moram" aqui; os demais modulos as acessam via 'extern'.
 ******************************************************************************/
volatile estado_sistema_t g_estado_sistema = EST_INICIALIZANDO;
volatile uint16_t g_id_conexao_ble = 0;
volatile bool g_ajuda_a_caminho = false;
volatile uint32_t g_batidas_queda = 0;
cyhal_i2c_t g_i2c;
SemaphoreHandle_t g_mutex_i2c = NULL;
TaskHandle_t g_handle_tarefa_queda = NULL;

/* Habilita depuracao com reconhecimento de RTOS (OpenOCD). */
volatile int uxTopUsedPriority;

/*******************************************************************************
 * Funcao: main
 * ----------------------------------------------------------------------------
 * Descricao : Inicializa o board e a UART de depuracao, sobe a pilha BLE e
 *             inicia o escalonador do FreeRTOS. As tarefas da aplicacao sao
 *             criadas quando a pilha sinaliza que esta pronta.
 * Parametros: nenhum.
 * Retorno   : int (nunca retorna; o escalonador assume o controle).
 ******************************************************************************/
int main(void) {
	cy_rslt_t cy_result;
	wiced_result_t wiced_result;

	uxTopUsedPriority = configMAX_PRIORITIES - 1;

	/* Board support package. */
	cy_result = cybsp_init();
	if (CY_RSLT_SUCCESS != cy_result)
		CY_ASSERT(0);

	/* A causa do reset precisa ser lida no inicio e depois apagada, senao
	 * persiste entre resets e o proximo boot a repetiria. */
	bool reset_por_watchdog =
		(cyhal_system_get_reset_reason() & CYHAL_SYSTEM_RESET_WDT) != 0;
	cyhal_system_clear_reset_reason();

	__enable_irq();

#ifdef SEM_DEEPSLEEP
	/* Build de teste: compara consumo e latencia com o sistema sem dormir fundo. */
	cyhal_syspm_lock_deepsleep();
#endif

	/* UART de depuracao (retarget-io) - saida do printf no Tera Term. */
	cy_retarget_io_init(CYBSP_DEBUG_UART_TX, CYBSP_DEBUG_UART_RX,
						CY_RETARGET_IO_BAUDRATE);
	printf("Detector de quedas ligado\n");
	if (reset_por_watchdog)
		printf("*** Reinicio pelo watchdog: o firmware tinha travado ***\n");

	/* Relata o registro do ciclo anterior, se o watchdog reiniciou a placa, e
	 * comeca um novo. Antes do escalonador: nenhuma tarefa grava nele ainda. */
	caixa_preta_iniciar(reset_por_watchdog);
	registro_eventos_iniciar(reset_por_watchdog);

	/* Sobe a pilha Bluetooth (a aplicacao/tarefas sao criadas quando pronta). */
	wiced_result = ble_inicializar_pilha();
	if (WICED_BT_SUCCESS != wiced_result) {
		printf("Falha ao iniciar o Bluetooth\n");
		CY_ASSERT(0);
	}

	/* Inicia o escalonador do FreeRTOS (nao retorna). */
	vTaskStartScheduler();
	CY_ASSERT(0);
	return 0;
}
