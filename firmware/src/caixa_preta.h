/*******************************************************************************
 * Arquivo    : caixa_preta.h
 * -----------------------------------------------------------------------------
 * Descricao  : Interface da "caixa-preta": um registro numa area da RAM que o
 *              reinicio nao apaga (secao .noinit), com os ultimos sinais de vida
 *              do sistema e, se houver, o motivo da parada (falha de hardware,
 *              assert, estouro de pilha, falta de memoria). No boot seguinte a
 *              um reinicio pelo watchdog, a placa imprime o registro.
 *
 * Por que    : o watchdog reinicia a placa, mas nao diz por que ela travou: o
 *              firmware morre calado. A caixa-preta transforma cada reinicio
 *              num diagnostico, sem depurador ligado.
 *
 * Custo      : a tarefa de queda so grava duas palavras na RAM a cada despertar
 *              (funcoes "inline" abaixo, sem chamada); o gancho do tick grava o
 *              tick e, quando a tarefa em execucao muda, o nome dela.
 ******************************************************************************/

#ifndef CAIXA_PRETA_H
#define CAIXA_PRETA_H

#include <FreeRTOS.h>
#include <stdbool.h>
#include <stdint.h>

/* Por onde a tarefa de queda andava (campo etapa_queda). */
typedef enum {
	ETAPA_INICIO = 0,		   /* ainda nao entrou no laco                  */
	ETAPA_ESPERANDO,		   /* dormindo em xTaskNotifyWait               */
	ETAPA_EVENTOS,			   /* acordou e esta tratando os eventos        */
	ETAPA_ANALISANDO,		   /* analise de queda (800 leituras I2C)       */
	ETAPA_CONFERINDO_SENSOR,   /* heartbeat: le 3 registradores do BMI160   */
	ETAPA_NOTIFICANDO,		   /* heartbeat: envia o FallStatus por BLE     */
	ETAPA_REANUNCIANDO,		   /* reinicia o anuncio BLE                    */
	ETAPA_BOTAO,			   /* decide o aperto do botao                  */
	ETAPA_LENDO_POSTURA,	   /* leitura de 1 por segundo do acelerometro  */
	ETAPA_TOTAL
} etapa_queda_t;

/* O registro. Fica na RAM .noinit: sobrevive ao reinicio pelo watchdog. Os
 * tempos sao ticks do FreeRTOS (1 tick = 1 ms); rtc_ui sao segundos do RTC,
 * que roda no cristal de 32 kHz e continua contando durante um travamento. */
typedef struct {
	uint32_t magica;		/* CAIXA_PRETA_MAGICA: o registro e valido      */
	uint32_t reinicios;		/* reinicios pelo watchdog desde que foi ligada */
	uint32_t tick_sistema;	/* ultimo tick visto pelo gancho do tick        */
	uint32_t tick_ui;		/* ultima volta da tarefa de UI                 */
	uint32_t tick_queda;	/* quando a UI viu a prova de vida mudar (100 ms) */
	uint32_t rtc_ui;		/* segundos do RTC na ultima volta da UI        */
	uint32_t rtc_valido;	/* o RTC estava contando                        */
	uint32_t ui_alimentou;	/* a UI alimentou o watchdog na ultima volta    */
	uint32_t etapa_queda;	/* etapa_queda_t                                */
	uint32_t eventos_queda; /* bits EVT_* do ultimo despertar               */
	char tarefa_no_tick[configMAX_TASK_NAME_LEN]; /* rodando no ultimo tick */
	/* Motivo da parada, se algum gancho de erro rodou. */
	uint32_t motivo;
	uint32_t pc, lr, psr, cfsr, hfsr, mmfar, bfar;
	const char *arquivo; /* configASSERT: arquivo e linha (texto na flash) */
	uint32_t linha;
	char tarefa_motivo[configMAX_TASK_NAME_LEN];
} caixa_preta_t;

#ifdef SEM_CAIXA_PRETA
/* Build de comparacao (SEM_CAIXA_PRETA=1): o firmware fica como era antes da
 * caixa-preta, para ver se o reinicio pelo watchdog de 17-18/11 volta sem ela.
 * As chamadas viram funcoes vazias, que o compilador elimina. */
static inline void caixa_preta_iniciar(bool reset_por_watchdog) {
	(void)reset_por_watchdog;
}
static inline void caixa_preta_ui(bool alimentou) { (void)alimentou; }
static inline void caixa_preta_queda_acordou(uint32_t eventos) { (void)eventos; }
static inline void caixa_preta_etapa(etapa_queda_t etapa) { (void)etapa; }
#else

extern volatile caixa_preta_t g_caixa_preta;

/*******************************************************************************
 * Funcao: caixa_preta_iniciar
 * ----------------------------------------------------------------------------
 * Descricao : Chamada no main, depois da UART e antes do escalonador. Se o
 *             reinicio foi pelo watchdog e o registro e valido, imprime o
 *             registro e um diagnostico. Depois zera o registro e liga o RTC.
 * Parametros: reset_por_watchdog - a causa do reset lida no main.
 * Retorno   : nenhum.
 ******************************************************************************/
void caixa_preta_iniciar(bool reset_por_watchdog);

/*******************************************************************************
 * Funcao: caixa_preta_ui
 * ----------------------------------------------------------------------------
 * Descricao : Chamada pela tarefa de UI a cada volta: grava o tick, se o
 *             watchdog foi alimentado e, uma vez por segundo, a hora do RTC.
 * Parametros: alimentou - a UI alimentou o watchdog nesta volta.
 * Retorno   : nenhum.
 ******************************************************************************/
void caixa_preta_ui(bool alimentou);

/*******************************************************************************
 * Funcao: caixa_preta_queda_acordou
 * ----------------------------------------------------------------------------
 * Descricao : A tarefa de queda acordou com estes eventos. "Inline": sao duas
 *             gravacoes na RAM, sem chamada de funcao, antes da analise.
 * Parametros: eventos - bits EVT_* recebidos.
 * Retorno   : nenhum.
 ******************************************************************************/
static inline void caixa_preta_queda_acordou(uint32_t eventos) {
	g_caixa_preta.eventos_queda = eventos;
	g_caixa_preta.etapa_queda = ETAPA_EVENTOS;
}

/*******************************************************************************
 * Funcao: caixa_preta_etapa
 * ----------------------------------------------------------------------------
 * Descricao : Marca a etapa em que a tarefa de queda entrou. "Inline": uma
 *             gravacao na RAM.
 * Parametros: etapa - etapa_queda_t.
 * Retorno   : nenhum.
 ******************************************************************************/
static inline void caixa_preta_etapa(etapa_queda_t etapa) {
	g_caixa_preta.etapa_queda = (uint32_t)etapa;
}

#endif /* SEM_CAIXA_PRETA */

#endif /* CAIXA_PRETA_H */
