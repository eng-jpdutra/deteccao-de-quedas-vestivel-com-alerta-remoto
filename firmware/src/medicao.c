/*******************************************************************************
 * Arquivo    : medicao.c
 * -----------------------------------------------------------------------------
 * Descricao  : Implementa a instrumentacao declarada em medicao.h. Os carimbos
 *              usam o contador de ciclos do Cortex-M4 (DWT->CYCCNT). Quem imprime
 *              e sempre a tarefa de UI (prioridade 1), para que a UART nao atrase
 *              a tarefa de queda durante uma coleta.
 *
 * Saida      : linhas [E1], [E1L], [E2], [BLE], [BRUTO], [CLK] e [PILHA] no
 *              terminal serial; medicao/analisar_log.py as transforma em tabelas.
 *
 * Limite     : se o CYCCNT parar em Sleep ou Deep Sleep, intervalos que cruzam
 *              o sono saem subestimados. A linha [CLK] compara o contador com os
 *              ticks do FreeRTOS para revelar isso.
 ******************************************************************************/

#include "medicao.h"

#if MEDICAO

#include "comum.h"
#include "cybsp.h"
#include "cyhal.h"
#include "deteccao_queda.h"
#include "stdio.h"
#include <FreeRTOS.h>
#include <string.h>
#include <task.h>

#define PINO_ESTIMULO (P9_0) /* jumper ate P0_4 (SW2) para o estimulo        */
#define PINO_PULSO (P9_1)	 /* sobe na ISR e desce quando a tarefa acorda   */

#define E1_EVENTOS (1000)
#define E2_AMOSTRAS ((VERIFICACAO_MS * TAXA_ANALISE_HZ) / 1000)
#define MAX_TAREFAS (12)
#define CICLOS_RELATORIO (100) /* relatorio de pilha e relogio a cada ~10 s  */

/* E1: latencia ISR -> tarefa com o estimulo pelo botao. */
static uint32_t e1_ciclos[E1_EVENTOS];
static volatile int e1_n = 0;
static volatile uint32_t t_isr = 0;
/* Houve ISR desde o ultimo despertar. Uma ISR durante a analise nao acorda a
 * tarefa na hora; medir esse despertar daria segundos, e nao latencia. */
static volatile bool isr_nova = false;

/* E1L: latencia real do low-g (ISR -> tarefa -> primeira amostra). Pertence a
 * analise coletada; so vale se o despertar veio de uma ISR nova. */
static uint32_t despertar_ciclos = 0;
static bool despertar_valido = false;
static volatile uint32_t e1l_tarefa = 0;
static volatile uint32_t e1l_amostra = 0;
static volatile bool e1l_valida = false;
static bool e1l_falta_amostra = false;

/* E2: periodo entre amostras da analise. */
static uint32_t e2_ciclos[E2_AMOSTRAS];
static int e2_n = 0;
static uint32_t t_amostra_ant = 0;
static volatile bool analise_pronta = false;
static volatile bool analise_ativa = false;
static bool coletando = false; /* esta analise achou o buffer livre */

/* Duracao da ultima notificacao BLE enviada de dentro da analise. */
static uint32_t t_ble = 0;
static volatile uint32_t ble_ciclos = 0;

#if MEDICAO >= 2
static int16_t bruto[E2_AMOSTRAS][3];
#endif

/*******************************************************************************
 * Funcao: tarefa_estimulo
 * ----------------------------------------------------------------------------
 * Descricao : Gera bordas no pino de estimulo em intervalos pseudoaleatorios,
 *             para coletar milhares de eventos sem depender de quedas. Pausa
 *             com alerta ativo, pois a borda equivale a apertar o botao.
 * Parametros: arg - nao utilizado.
 * Retorno   : nao retorna (laco infinito).
 ******************************************************************************/
static void tarefa_estimulo(void *arg) {
	(void)arg;
	uint32_t sorteio = 0x2545F491u;

	for (;;) {
		sorteio ^= sorteio << 13;
		sorteio ^= sorteio >> 17;
		sorteio ^= sorteio << 5;

		if (e1_n < E1_EVENTOS && g_estado_sistema != EST_PROBLEMA &&
			!analise_ativa) {
			cyhal_gpio_write(PINO_ESTIMULO, 0);
			vTaskDelay(pdMS_TO_TICKS(2));
			cyhal_gpio_write(PINO_ESTIMULO, 1);
		}
		vTaskDelay(pdMS_TO_TICKS(50 + (sorteio % 100)));
	}
}

/*******************************************************************************
 * Funcao: medicao_iniciar
 * ----------------------------------------------------------------------------
 * Descricao : Liga o contador de ciclos, prepara os pinos e cria a tarefa de
 *             estimulo com prioridade 1.
 * Parametros: nenhum.
 * Retorno   : nenhum.
 ******************************************************************************/
void medicao_iniciar(void) {
	CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;
	DWT->CYCCNT = 0;
	DWT->CTRL |= DWT_CTRL_CYCCNTENA_Msk;

	cyhal_gpio_init(PINO_ESTIMULO, CYHAL_GPIO_DIR_OUTPUT,
					CYHAL_GPIO_DRIVE_STRONG, 1);
	cyhal_gpio_init(PINO_PULSO, CYHAL_GPIO_DIR_OUTPUT, CYHAL_GPIO_DRIVE_STRONG,
					0);
	xTaskCreate(tarefa_estimulo, "Estimulo", 512, NULL, 1, NULL);
	printf("[MED] modo de medicao %d | clock %lu Hz\r\n", MEDICAO,
		   (unsigned long)SystemCoreClock);
}

/* Primeira coisa feita pelas ISRs instrumentadas. */
void medicao_isr(void) {
	t_isr = DWT->CYCCNT;
	isr_nova = true;
	cyhal_gpio_write(PINO_PULSO, 1);
}

/* Primeira coisa feita pela tarefa de queda ao acordar. */
void medicao_tarefa_acordou(uint32_t eventos) {
	uint32_t agora = DWT->CYCCNT;
	cyhal_gpio_write(PINO_PULSO, 0);

	/* Sem ISR nova, o despertar veio de um gatilho pendente de uma analise
	 * anterior, e o intervalo ate t_isr nao e latencia. */
	bool nova = isr_nova;
	isr_nova = false;

	if (eventos & EVT_IMPACTO) {
		despertar_ciclos = agora - t_isr;
		despertar_valido = nova;
	} else if (nova && (eventos & EVT_BOTAO) && e1_n < E1_EVENTOS) {
		e1_ciclos[e1_n] = agora - t_isr;
		e1_n = e1_n + 1;
	}
}

/* Prepara a coleta. Uma analise que comeca com dados ainda nao impressos fica
 * de fora inteira: antes, ela completava o buffer da anterior e as misturava. */
void medicao_analise_inicio(void) {
	analise_ativa = true;
	coletando = !analise_pronta;
	if (coletando) {
		e2_n = 0;
		t_amostra_ant = 0;
		ble_ciclos = 0;
		e1l_valida = despertar_valido;
		e1l_tarefa = despertar_ciclos;
		e1l_falta_amostra = despertar_valido;
	}
}

/* Registra o instante e os dados de cada amostra da analise. */
void medicao_amostra(int x, int y, int z) {
	uint32_t agora = DWT->CYCCNT;

	if (!coletando || e2_n >= E2_AMOSTRAS)
		return;
	if (e1l_falta_amostra) {
		e1l_amostra = agora - t_isr;
		e1l_falta_amostra = false;
	}

	e2_ciclos[e2_n] = (t_amostra_ant == 0) ? 0 : agora - t_amostra_ant;
	t_amostra_ant = agora;
#if MEDICAO >= 2
	bruto[e2_n][0] = (int16_t)x;
	bruto[e2_n][1] = (int16_t)y;
	bruto[e2_n][2] = (int16_t)z;
#else
	(void)x;
	(void)y;
	(void)z;
#endif
	e2_n++;
}

void medicao_ble_inicio(void) { t_ble = DWT->CYCCNT; }

void medicao_ble_fim(void) {
	if (coletando)
		ble_ciclos = DWT->CYCCNT - t_ble;
}

/* Entrega os dados da analise para a tarefa de UI imprimir. */
void medicao_analise_fim(void) {
	analise_ativa = false;
	isr_nova = false; /* gatilhos desta analise nao sao um despertar novo */
	if (coletando && e2_n > 0)
		analise_pronta = true;
	coletando = false;
}

/*******************************************************************************
 * Funcao: imprimir_valores
 * ----------------------------------------------------------------------------
 * Descricao : Imprime uma serie em linhas curtas, com etiqueta, para o parser.
 * Parametros: etiqueta - identifica a serie; v - valores; n - quantidade.
 * Retorno   : nenhum.
 ******************************************************************************/
static void imprimir_valores(const char *etiqueta, const uint32_t *v, int n) {
	for (int i = 0; i < n; i += 20) {
		printf("[%s]", etiqueta);
		for (int j = i; j < n && j < i + 20; j++)
			printf(" %lu", (unsigned long)v[j]);
		printf("\r\n");
	}
}

/*******************************************************************************
 * Funcao: relatar_pilha_e_relogio
 * ----------------------------------------------------------------------------
 * Descricao : Imprime o minimo de pilha livre de todas as tarefas, incluindo as
 *             da pilha BLE, e compara o CYCCNT com os ticks. Se o CYCCNT parar
 *             durante o sono, a razao fica abaixo de clock/1000.
 * Parametros: nenhum.
 * Retorno   : nenhum.
 ******************************************************************************/
static void relatar_pilha_e_relogio(void) {
	static TaskStatus_t tarefas[MAX_TAREFAS];
	static uint32_t cyc_ant = 0;
	static TickType_t tick_ant = 0;

	uint32_t cyc = DWT->CYCCNT;
	TickType_t tick = xTaskGetTickCount();
	if (tick != tick_ant)
		printf("[CLK] ciclos_por_tick=%lu\r\n",
			   (unsigned long)((cyc - cyc_ant) / (tick - tick_ant)));
	cyc_ant = cyc;
	tick_ant = tick;

	UBaseType_t n = uxTaskGetSystemState(tarefas, MAX_TAREFAS, NULL);
	for (UBaseType_t i = 0; i < n; i++)
		printf("[PILHA] %s prio=%lu livre_min_palavras=%lu\r\n",
			   tarefas[i].pcTaskName,
			   (unsigned long)tarefas[i].uxCurrentPriority,
			   (unsigned long)tarefas[i].usStackHighWaterMark);
}

/*******************************************************************************
 * Funcao: medicao_servico_ui
 * ----------------------------------------------------------------------------
 * Descricao : Chamada pela tarefa de UI a cada ciclo. Imprime o que ficou pronto.
 * Parametros: nenhum.
 * Retorno   : nenhum.
 ******************************************************************************/
void medicao_servico_ui(void) {
	static int cont = 0;

	if (e1_n >= E1_EVENTOS) {
		imprimir_valores("E1", e1_ciclos, E1_EVENTOS);
		e1_n = 0;
	}

	if (analise_pronta) {
		if (e1l_valida)
			printf("[E1L] tarefa=%lu primeira_amostra=%lu\r\n",
				   (unsigned long)e1l_tarefa, (unsigned long)e1l_amostra);
		printf("[BLE] ciclos=%lu\r\n", (unsigned long)ble_ciclos);
		ble_ciclos = 0;
		imprimir_valores("E2", e2_ciclos, e2_n);
#if MEDICAO >= 2
		for (int i = 0; i < e2_n; i++)
			printf("[BRUTO] %d %d %d %d\r\n", i, bruto[i][0], bruto[i][1],
				   bruto[i][2]);
#endif
		printf("[FIM]\r\n");
		analise_pronta = false;
	}

	if (++cont >= CICLOS_RELATORIO) {
		cont = 0;
		relatar_pilha_e_relogio();
	}
}

#endif /* MEDICAO */
