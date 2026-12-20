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
 *              UNILINS.) Monitoramento de vitais = trabalho futuro.
 *
 * Modulos    : deteccao_queda (nucleo), ble_servico (comunicacao), ui_saude
 *              (LED RGB + heartbeat), vitais (trabalho futuro, ocioso).
 ******************************************************************************/

#include "ble_servico.h"
#include "comum.h"
#include "cy_retarget_io.h"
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
uint16_t g_id_conexao_ble = 0;
cyhal_i2c_t g_i2c;
SemaphoreHandle_t g_mutex_i2c = NULL;
TaskHandle_t g_handle_tarefa_queda = NULL;
TaskHandle_t g_handle_tarefa_vitais = NULL;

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

	__enable_irq();

	/* UART de depuracao (retarget-io) - saida do printf no Tera Term. */
	cy_retarget_io_init(CYBSP_DEBUG_UART_TX, CYBSP_DEBUG_UART_RX,
						CY_RETARGET_IO_BAUDRATE);
	printf("*** Prototipo de deteccao de quedas - inicio ***\n");

	/* Sobe a pilha Bluetooth (a aplicacao/tarefas sao criadas quando pronta). */
	wiced_result = ble_inicializar_pilha();
	if (WICED_BT_SUCCESS != wiced_result) {
		printf("Falha ao iniciar a pilha Bluetooth!\n");
		CY_ASSERT(0);
	}

	/* Inicia o escalonador do FreeRTOS (nao retorna). */
	vTaskStartScheduler();
	CY_ASSERT(0);
	return 0;
}
