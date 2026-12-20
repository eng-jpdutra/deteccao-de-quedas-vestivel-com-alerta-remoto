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
#include <stdbool.h>
#include <stdint.h>
#include <task.h>

/*******************************************************************************
 * Estado do sistema (usado pela camada de UI para pintar o LED RGB)
 * -----------------------------------------------------------------------------
 * Verde   = tudo ok        | Amarelo = atencao/sistema
 * Vermelho = problema/queda | Branco  = inicializando
 * Magenta = o sensor de movimento nao responde (quedas nao sao detectadas)
 ******************************************************************************/
typedef enum {
	EST_INICIALIZANDO, /* branco   - boot, antes de anunciar        */
	EST_OK,			   /* verde    - conectado, tudo normal         */
	EST_ATENCAO,	   /* amarelo  - sem gateway / verificando      */
	EST_PROBLEMA,	   /* vermelho - alerta ativo (queda ou socorro)*/
	EST_FALHA		   /* magenta  - sensor de movimento com defeito*/
} estado_sistema_t;

/*******************************************************************************
 * Niveis do alerta. Os tres primeiros sao a confianca da analise de queda
 * ("Caminho B"); o ultimo e o pedido de socorro feito pela propria pessoa, que
 * vale mais que qualquer analise. Um alerta so sobe de nivel, nunca desce.
 ******************************************************************************/
enum {
	QUEDA_NENHUMA = 0,		  /* sem impacto -> nao e queda            */
	QUEDA_POSSIVEL = 1,		  /* impacto, sem imobilidade -> verificar */
	QUEDA_ALTA_CONFIANCA = 2, /* impacto + imobilidade                 */
	QUEDA_SOCORRO = 3		  /* a pessoa segurou o botao: pede ajuda  */
};

/* Byte do FallStatus enviado ao gateway: bits 0-1 = nivel acima; bit 5 = o
 * detector esta parado ha muito tempo (fora do corpo, ou a pessoa imovel);
 * bit 6 = o sensor de movimento nao responde; bit 7 = o ultimo alerta foi
 * cancelado no botao. Depois de um reset, a placa manda 0 sem a marca de cancelamento, e o
 * gateway sabe que um alerta aberto nao foi cancelado pela pessoa. Sem o bit 6,
 * uma placa com o sensor morto pareceria saudavel: conectada e sem alertas.
 * O gateway (gateway.py) le os mesmos bits: os dois mudam juntos. */
#define FALLSTATUS_SEM_MOVIMENTO (0x20u)
#define FALLSTATUS_FALHA_SENSOR (0x40u)
#define FALLSTATUS_CANCELADO (0x80u)

/*******************************************************************************
 * Bits de notificacao que acordam a tarefa_queda
 * -----------------------------------------------------------------------------
 * A tarefa de queda dorme (portMAX_DELAY) e acorda por um destes eventos,
 * diferenciados por bits (xTaskNotifyWait / xTaskNotifyFromISR + eSetBits).
 ******************************************************************************/
#define EVT_IMPACTO (1UL << 0)	 /* interrupcao low-g ou high-g do BMI160 */
#define EVT_BOTAO (1UL << 1)	 /* botao de usuario apertado ou solto    */
#define EVT_HEARTBEAT (1UL << 2) /* envia o status atual ao gateway       */
#define EVT_ANUNCIO (1UL << 3)	 /* anuncio BLE expirou: reiniciar        */
#define EVT_VIVO (1UL << 4)		 /* prova de vida pedida pela UI          */
#define EVT_BLE (1UL << 5)		 /* indicacao confirmada ou assinatura nova */

/*******************************************************************************
 * Variaveis globais partilhadas
 * -----------------------------------------------------------------------------
 * DEFINIDAS uma unica vez em main.c; aqui apenas DECLARADAS como 'extern' para
 * os demais modulos poderem usa-las sem duplicar.
 ******************************************************************************/

/* Estado atual do sistema (escrito pela deteccao/BLE, lido pela UI). */
extern volatile estado_sistema_t g_estado_sistema;

/* ID da conexao BLE ativa (0 = desconectado). Escrita pela tarefa da pilha BLE
 * e lida pelas tarefas de queda e de UI: por isso volatile. */
extern volatile uint16_t g_id_conexao_ble;

/* Um cuidador confirmou o alerta pendente ("ajuda a caminho"). Escrita pela
 * pilha BLE quando o gateway grava o Alert Level, zerada pela tarefa de queda a
 * cada alerta novo ou cancelado e lida pela UI, que acende o LED8. So informa:
 * quem encerra o alerta continua sendo o botao. */
extern volatile bool g_ajuda_a_caminho;

/* Prova de vida da tarefa de queda: ela soma 1 a cada vez que acorda, e a UI
 * pede um despertar por segundo (EVT_VIVO). Se o contador parar, a UI deixa de
 * alimentar o watchdog. Sem isto, o watchdog so pegaria um travamento que
 * ocupasse o processador: uma tarefa de queda BLOQUEADA para sempre deixa a UI
 * rodar, e a placa seguiria "viva" sem detectar nada. */
extern volatile uint32_t g_batidas_queda;

/* Barramento I2C partilhado (hoje so o BMI160 usa). */
extern cyhal_i2c_t g_i2c;

/* Mutex do barramento I2C. Protege SO a transacao I2C, nunca uma espera:
 * segurar o mutex durante um vTaskDelay atrasava a deteccao de queda. */
extern SemaphoreHandle_t g_mutex_i2c;

/* Handle da tarefa de queda (para notificacoes a partir de outras tarefas e de ISRs). */
extern TaskHandle_t g_handle_tarefa_queda;

#endif /* COMUM_H */
