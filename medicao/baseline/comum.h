/*******************************************************************************
 * Arquivo    : comum.h
 * -----------------------------------------------------------------------------
 * Descricao  : Definicoes partilhadas por todos os modulos do projeto - tipos,
 *              estados do sistema, bits de evento e as variaveis globais que
 *              mais de um modulo precisa enxergar (declaradas aqui como
 *              'extern' e definidas uma unica vez em main.c).
 *
 * Projeto    : Prototipo vestivel de deteccao de quedas com alerta remoto.
 *              PSoC 6 BLE + FreeRTOS. (TCC - Eng. da Computacao, UNILINS.)
 *
 * Observacao : Este cabecalho reune o "contrato" comum entre os modulos. Se um
 *              modulo precisa de algo de outro, o caminho preferencial e passar
 *              por aqui, para evitar dependencias cruzadas espalhadas.
 ******************************************************************************/

#ifndef COMUM_H
#define COMUM_H

#include "cyhal.h"
#include <FreeRTOS.h>
#include <semphr.h>
#include <stdint.h>
#include <task.h>

/*******************************************************************************
 * Estado do sistema (usado pela camada de UI para pintar o LED RGB)
 * -----------------------------------------------------------------------------
 * Verde   = tudo ok        | Amarelo = atencao/sistema
 * Vermelho = problema/queda | Branco  = inicializando
 ******************************************************************************/
typedef enum {
	EST_INICIALIZANDO, /* branco   - boot, antes de anunciar        */
	EST_OK,			   /* verde    - conectado, tudo normal         */
	EST_ATENCAO,	   /* amarelo  - sem gateway / verificando      */
	EST_PROBLEMA	   /* vermelho - queda confirmada (alerta ativo)*/
} estado_sistema_t;

/*******************************************************************************
 * Niveis de confianca da analise de queda ("Caminho B")
 ******************************************************************************/
enum {
	QUEDA_NENHUMA = 0,		 /* sem impacto -> nao e queda            */
	QUEDA_POSSIVEL = 1,		 /* impacto, sem imobilidade -> verificar */
	QUEDA_ALTA_CONFIANCA = 2 /* impacto + imobilidade                 */
};

/*******************************************************************************
 * Bits de notificacao que acordam a tarefa_queda
 * -----------------------------------------------------------------------------
 * A tarefa de queda dorme (portMAX_DELAY) e acorda por um destes eventos,
 * diferenciados por bits (xTaskNotifyWait / xTaskNotifyFromISR + eSetBits).
 ******************************************************************************/
#define EVT_IMPACTO (1UL << 0)	 /* interrupcao low-g do BMI160         */
#define EVT_BOTAO (1UL << 1)	 /* botao de usuario (reconhecer alerta)*/
#define EVT_HEARTBEAT (1UL << 2) /* cutucada periodica da tarefa_ui     */

/* Bit de notificacao que acorda a tarefa_vitais (trabalho futuro). */
#define EVT_MEDIR_VITAIS (1UL << 0)

/*******************************************************************************
 * Variaveis globais partilhadas
 * -----------------------------------------------------------------------------
 * DEFINIDAS uma unica vez em main.c; aqui apenas DECLARADAS como 'extern' para
 * os demais modulos poderem usa-las sem duplicar.
 ******************************************************************************/

/* Estado atual do sistema (escrito pela deteccao/BLE, lido pela UI). */
extern volatile estado_sistema_t g_estado_sistema;

/* ID da conexao BLE ativa (0 = desconectado). */
extern uint16_t g_id_conexao_ble;

/* Barramento I2C partilhado (hoje so o BMI160 usa). */
extern cyhal_i2c_t g_i2c;

/* Mutex do barramento I2C (arbitra o acesso; ver observacao em vitais.c). */
extern SemaphoreHandle_t g_mutex_i2c;

/* Handles das tarefas (para notificacoes entre elas e a partir de ISRs). */
extern TaskHandle_t g_handle_tarefa_queda;
extern TaskHandle_t g_handle_tarefa_vitais;

#endif /* COMUM_H */
