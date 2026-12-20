/*******************************************************************************
 * Arquivo    : caixa_preta.c
 * -----------------------------------------------------------------------------
 * Descricao  : "Caixa-preta" do firmware (ver caixa_preta.h). Mantem, numa area
 *              da RAM que o reinicio nao apaga, os ultimos sinais de vida do
 *              sistema e o motivo de uma parada, e os imprime no boot seguinte a
 *              um reinicio pelo watchdog, com um diagnostico.
 *
 * Por que    : em 17 e 18/11/2026 a placa reiniciou pelo watchdog varias vezes,
 *              parada, sem nenhuma mensagem antes. O watchdog so diz QUE travou.
 *              Este modulo diz COMO:
 *              - falha de hardware, assert, estouro de pilha ou falta de
 *                memoria: os ganchos de erro gravam o motivo e o endereco do
 *                codigo (PC e LR), que o arquivo .elf traduz em funcao e linha;
 *              - sem motivo gravado, as marcas de tempo separam os casos: o
 *                relogio do sistema seguiu e a UI parou (tarefa de prioridade
 *                maior presa num laco), ou tudo parou junto, ou a UI rodou ate o
 *                fim (watchdog com o sistema vivo). Para separar os dois ultimos
 *                e preciso um relogio que conte durante o travamento: o RTC, que
 *                roda no cristal de 32 kHz, no dominio de backup, e nao e zerado
 *                pelo reinicio do watchdog.
 *
 * Ganchos    : vApplicationTickHook, vApplicationStackOverflowHook e
 *              vApplicationMallocFailedHook (FreeRTOS); caixa_preta_assert, que o
 *              configASSERT chama (configs/COMPONENT_CM4/FreeRTOSConfig.h); e
 *              Cy_SysLib_ProcessingFault (PDL), chamado pelo tratador de falhas
 *              depois de guardar os registradores em cy_faultFrame. Os asserts
 *              das bibliotecas (CY_ASSERT) terminam numa instrucao bkpt, que sem
 *              depurador vira falha de hardware e cai no mesmo gancho.
 *
 * Depois     : todos os ganchos param o processador com as interrupcoes
 *              desligadas, como antes; o watchdog reinicia a placa em ate 6 s.
 ******************************************************************************/

#include "caixa_preta.h"

#include "comum.h" /* g_batidas_queda */
#include "cy_pdl.h"
#include "cyhal.h"
#include "stdio.h"
#include <string.h>
#include <task.h>
#include <time.h>

/* Com SEM_CAIXA_PRETA (build de comparacao) o modulo inteiro sai do firmware:
 * os ganchos voltam a ser os padroes do FreeRTOS e da PDL. */
#ifndef SEM_CAIXA_PRETA

/* Marca de registro valido. Depois de ligar a placa, a RAM tem lixo; a chance
 * de o lixo coincidir com esta palavra e desprezivel. */
#define CAIXA_PRETA_MAGICA (0x43505245UL) /* "CPRE" */

/* Lacuna do RTC (s) acima da qual o processador ficou parado antes do
 * reinicio. O watchdog dispara 6 s depois da ultima alimentacao (4,2 s com o
 * ILO 30% rapido); o RTC tem resolucao de 1 s e a UI o le a cada 1 s. Sistema
 * vivo ate o fim da no maximo ~2 s; parado, no minimo ~3,5 s. */
#define LACUNA_PARADO_S (3)

/* Diferenca (ms) entre o relogio do sistema e a ultima volta da UI acima da
 * qual o tick seguiu contando com a UI parada. A UI roda a cada 100 ms. */
#define UI_ATRASADA_MS (3000)

/* Bit DEBUGEVT do HFSR: a falha veio de uma instrucao bkpt (assert). */
#define HFSR_DEBUGEVT (1UL << 31)

typedef enum {
	MOTIVO_NENHUM = 0,
	MOTIVO_FALHA,  /* falha de hardware (HardFault) ou bkpt de assert */
	MOTIVO_ASSERT, /* configASSERT do FreeRTOS                         */
	MOTIVO_PILHA,  /* estouro de pilha de uma tarefa                   */
	MOTIVO_MEMORIA /* malloc do FreeRTOS falhou                         */
} motivo_t;

CY_NOINIT volatile caixa_preta_t g_caixa_preta;

/* Quadro da falha, preenchido por Cy_SysLib_FaultHandler (cy_syslib.c). */
extern cy_stc_fault_frame_t cy_faultFrame;

static bool rtc_ligado = false;

static const char *const NOME_ETAPA[ETAPA_TOTAL] = {
	"inicio",		  "esperando",		"tratando eventos", "analisando queda",
	"lendo o sensor", "enviando por BLE", "reanunciando",	  "tratando o botao",
	"lendo a postura"};

/*******************************************************************************
 * Funcao: copiar_nome
 * ----------------------------------------------------------------------------
 * Descricao : Copia um nome de tarefa para o registro (volatile, por isso sem
 *             strncpy), sempre terminado em zero.
 * Parametros: destino - campo do registro; origem - nome (pode ser NULL).
 * Retorno   : nenhum.
 ******************************************************************************/
static void copiar_nome(volatile char *destino, const char *origem) {
	size_t i = 0;
	if (origem != NULL)
		for (; i < configMAX_TASK_NAME_LEN - 1 && origem[i] != '\0'; i++)
			destino[i] = origem[i];
	destino[i] = '\0';
}

/*******************************************************************************
 * Funcao: nome_seguro
 * ----------------------------------------------------------------------------
 * Descricao : Devolve um nome lido do registro so se ele terminar em zero e
 *             tiver so caracteres imprimiveis (o registro pode ter lixo).
 * Parametros: nome - campo do registro.
 * Retorno   : o proprio nome, ou "?".
 ******************************************************************************/
static const char *nome_seguro(const volatile char *nome) {
	for (size_t i = 0; i < configMAX_TASK_NAME_LEN; i++) {
		if (nome[i] == '\0')
			return (i == 0) ? "?" : (const char *)nome;
		if (nome[i] < 0x20 || nome[i] > 0x7E)
			return "?";
	}
	return "?";
}

/*******************************************************************************
 * Funcao: texto_na_flash
 * ----------------------------------------------------------------------------
 * Descricao : O configASSERT grava um ponteiro para o nome do arquivo, que mora
 *             na flash e continua valido depois do reinicio (mesmo firmware).
 *             Confere que o ponteiro cai na flash antes de imprimi-lo.
 * Parametros: texto - ponteiro gravado.
 * Retorno   : o texto, ou "?".
 ******************************************************************************/
static const char *texto_na_flash(const char *texto) {
	uintptr_t endereco = (uintptr_t)texto;
	if (endereco >= CY_FLASH_BASE && endereco < CY_FLASH_BASE + CY_FLASH_SIZE)
		return texto;
	return "?";
}

/*******************************************************************************
 * Funcao: rtc_segundos
 * ----------------------------------------------------------------------------
 * Descricao : Le o RTC e o converte num numero de segundos que so cresce. Nao e
 *             a hora certa (o RTC comeca em 01/01/2026 ao ligar a placa): so
 *             interessa a diferenca entre duas leituras.
 * Parametros: nenhum.
 * Retorno   : segundos.
 * Observacao : a leitura da PDL fica ~1 us com as interrupcoes desligadas
 *             (sincronia com o dominio de backup). So a UI a chama, 1 vez por s.
 ******************************************************************************/
static uint32_t rtc_segundos(void) {
	cy_stc_rtc_config_t agora;
	Cy_RTC_GetDateAndTime(&agora);
	uint32_t hora = agora.hour;
	if (CY_RTC_12_HOURS == agora.hrFormat)
		hora = (hora % 12u) + ((CY_RTC_PM == agora.amPm) ? 12u : 0u);
	uint32_t dias = (agora.year * 12u + agora.month) * 31u + agora.date;
	return ((dias * 24u + hora) * 60u + agora.min) * 60u + agora.sec;
}

/*******************************************************************************
 * Funcao: ligar_rtc
 * ----------------------------------------------------------------------------
 * Descricao : Garante o RTC contando. Depois de ligar a placa, poe uma data
 *             qualquer; num reinicio pelo watchdog a HAL ve que ele ja estava
 *             ligado e nao mexe na contagem.
 * Parametros: nenhum.
 * Retorno   : true se o RTC esta contando.
 ******************************************************************************/
static bool ligar_rtc(void) {
	static cyhal_rtc_t rtc;
	if (CY_RSLT_SUCCESS != cyhal_rtc_init(&rtc))
		return false;
	if (!cyhal_rtc_is_enabled(&rtc)) {
		struct tm inicio = {.tm_year = 126, .tm_mon = 0, .tm_mday = 1};
		return CY_RSLT_SUCCESS == cyhal_rtc_write(&rtc, &inicio);
	}
	return true;
}

/*******************************************************************************
 * Funcao: diagnostico
 * ----------------------------------------------------------------------------
 * Descricao : Traduz o registro numa frase: o que parou e como.
 * Parametros: cp - copia do registro; lacuna_s - segundos do RTC entre a
 *             ultima volta da UI e este boot (negativo = desconhecida).
 * Retorno   : a frase.
 ******************************************************************************/
static const char *diagnostico(const caixa_preta_t *cp, int32_t lacuna_s) {
	switch (cp->motivo) {
	case MOTIVO_FALHA:
		return (cp->hfsr & HFSR_DEBUGEVT)
				   ? "um assert de biblioteca (bkpt) parou o processador; o LR "
					 "aponta quem o chamou"
				   : "falha de hardware (HardFault); o PC aponta a instrucao que "
					 "falhou";
	case MOTIVO_ASSERT:
		return "um configASSERT do FreeRTOS falhou (arquivo e linha acima)";
	case MOTIVO_PILHA:
		return "estouro de pilha na tarefa indicada";
	case MOTIVO_MEMORIA:
		return "faltou memoria para o FreeRTOS (malloc)";
	default:
		break;
	}
	if (!cp->ui_alimentou)
		return "a propria UI deixou de alimentar o watchdog (prova de vida da "
			   "tarefa de queda, ou build de teste)";
	if (lacuna_s >= 0 && lacuna_s < LACUNA_PARADO_S)
		return "a UI rodou ate o reinicio: o watchdog disparou com o sistema vivo";
	if (cp->tick_sistema - cp->tick_ui >= UI_ATRASADA_MS)
		return "o relogio do sistema seguiu e a UI parou: uma tarefa de "
			   "prioridade maior ficou presa (ver 'rodando no ultimo tick')";
	if (lacuna_s >= LACUNA_PARADO_S)
		return "tudo parou junto, sem erro registrado: laco com as interrupcoes "
			   "desligadas, ou processador parado (ver 'rodando no ultimo tick')";
	return "RTC indisponivel: nao da para separar 'tudo parou' de 'watchdog com "
		   "o sistema vivo'";
}

/*******************************************************************************
 * Funcao: relatar
 * ----------------------------------------------------------------------------
 * Descricao : Imprime o registro do ciclo anterior, linhas "[caixa-preta]".
 * Parametros: cp - copia do registro; lacuna_s - ver diagnostico().
 * Retorno   : nenhum.
 ******************************************************************************/
static void relatar(const caixa_preta_t *cp, int32_t lacuna_s) {
	uint32_t etapa = (cp->etapa_queda < ETAPA_TOTAL) ? cp->etapa_queda : 0;

	printf("[caixa-preta] reinicio pelo watchdog n. %lu desde que a placa foi "
		   "ligada; ela estava no ar ha %lu s\r\n",
		   (unsigned long)(cp->reinicios + 1), (unsigned long)(cp->tick_sistema / 1000u));
	printf("[caixa-preta] ultimos sinais (ms): relogio %lu | UI %lu | prova de "
		   "vida da queda %lu | UI alimentou: %s\r\n",
		   (unsigned long)cp->tick_sistema, (unsigned long)cp->tick_ui,
		   (unsigned long)cp->tick_queda, cp->ui_alimentou ? "sim" : "nao");
	printf("[caixa-preta] tarefa de queda: %s (eventos 0x%02lX) | rodando no "
		   "ultimo tick: %s\r\n",
		   NOME_ETAPA[etapa], (unsigned long)cp->eventos_queda,
		   nome_seguro(cp->tarefa_no_tick));
	if (lacuna_s >= 0)
		printf("[caixa-preta] RTC: %ld s entre a ultima volta da UI e este boot\r\n",
			   (long)lacuna_s);

	if (MOTIVO_FALHA == cp->motivo)
		printf("[caixa-preta] FALHA: pc=%08lX lr=%08lX psr=%08lX cfsr=%08lX "
			   "hfsr=%08lX mmfar=%08lX bfar=%08lX\r\n",
			   (unsigned long)cp->pc, (unsigned long)cp->lr, (unsigned long)cp->psr,
			   (unsigned long)cp->cfsr, (unsigned long)cp->hfsr,
			   (unsigned long)cp->mmfar, (unsigned long)cp->bfar);
	else if (MOTIVO_ASSERT == cp->motivo)
		printf("[caixa-preta] ASSERT: %s:%lu (chamado de %08lX)\r\n",
			   texto_na_flash(cp->arquivo), (unsigned long)cp->linha,
			   (unsigned long)cp->lr);
	else if (MOTIVO_PILHA == cp->motivo || MOTIVO_MEMORIA == cp->motivo)
		printf("[caixa-preta] %s na tarefa %s\r\n",
			   (MOTIVO_PILHA == cp->motivo) ? "ESTOURO DE PILHA" : "FALTA DE MEMORIA",
			   nome_seguro(cp->tarefa_motivo));

	printf("[caixa-preta] diagnostico: %s\r\n", diagnostico(cp, lacuna_s));
}

/*******************************************************************************
 * Funcao: caixa_preta_iniciar
 * ----------------------------------------------------------------------------
 * Descricao : Ver caixa_preta.h. Copia o registro antes de tudo (a RAM .noinit
 *             guarda o ciclo anterior), liga o RTC, relata se o reinicio foi
 *             pelo watchdog e comeca um registro novo. Conta os reinicios
 *             seguidos pelo watchdog desde que a placa foi ligada.
 * Parametros: reset_por_watchdog - a causa do reset lida no main.
 * Retorno   : nenhum.
 ******************************************************************************/
void caixa_preta_iniciar(bool reset_por_watchdog) {
	caixa_preta_t anterior;
	memcpy(&anterior, (const void *)&g_caixa_preta, sizeof(anterior));
	bool valido = (CAIXA_PRETA_MAGICA == anterior.magica);

	rtc_ligado = ligar_rtc();

	uint32_t reinicios = 0;
	if (reset_por_watchdog) {
		if (valido) {
			int32_t lacuna_s = -1;
			if (rtc_ligado && anterior.rtc_valido) {
				int32_t diferenca = (int32_t)(rtc_segundos() - anterior.rtc_ui);
				if (diferenca >= 0 && diferenca < 3600)
					lacuna_s = diferenca;
			}
			relatar(&anterior, lacuna_s);
			reinicios = anterior.reinicios + 1;
		} else {
			printf("[caixa-preta] vazia: o registro anterior nao sobreviveu\r\n");
		}
	}

	memset((void *)&g_caixa_preta, 0, sizeof(g_caixa_preta));
	g_caixa_preta.reinicios = reinicios;
	g_caixa_preta.magica = CAIXA_PRETA_MAGICA;
}

/*******************************************************************************
 * Funcao: caixa_preta_ui
 * ----------------------------------------------------------------------------
 * Descricao : Ver caixa_preta.h. Alem da volta da UI, anota quando a prova de
 *             vida da tarefa de queda mudou: assim a tarefa de queda nao precisa
 *             ler o tick (nenhuma chamada a mais no caminho dela).
 * Parametros: alimentou - a UI alimentou o watchdog nesta volta.
 * Retorno   : nenhum.
 ******************************************************************************/
void caixa_preta_ui(bool alimentou) {
	static uint32_t batidas_vistas = 0;
	static TickType_t ultimo_rtc = 0;
	TickType_t agora = xTaskGetTickCount();

	g_caixa_preta.tick_ui = agora;
	g_caixa_preta.ui_alimentou = alimentou;
	if (g_batidas_queda != batidas_vistas) {
		batidas_vistas = g_batidas_queda;
		g_caixa_preta.tick_queda = agora;
	}
	if (rtc_ligado && (agora - ultimo_rtc >= pdMS_TO_TICKS(1000) || ultimo_rtc == 0)) {
		ultimo_rtc = agora;
		g_caixa_preta.rtc_ui = rtc_segundos();
		g_caixa_preta.rtc_valido = 1;
	}
}

/*******************************************************************************
 * Funcao: vApplicationTickHook
 * ----------------------------------------------------------------------------
 * Descricao : Gancho do FreeRTOS, chamado na interrupcao do tick (1 ms). Grava
 *             o tick e, quando a tarefa em execucao muda, o nome dela: se uma
 *             tarefa ficar presa num laco, e o nome dela que fica no registro.
 * Parametros: nenhum.
 * Retorno   : nenhum.
 ******************************************************************************/
void vApplicationTickHook(void) {
	static TaskHandle_t ultima = NULL;
	TaskHandle_t atual = xTaskGetCurrentTaskHandle();

	g_caixa_preta.tick_sistema = xTaskGetTickCountFromISR();
	if (atual != ultima) {
		ultima = atual;
		copiar_nome(g_caixa_preta.tarefa_no_tick, pcTaskGetName(atual));
	}
}

/*******************************************************************************
 * Funcao: caixa_preta_assert
 * ----------------------------------------------------------------------------
 * Descricao : Chamada pelo configASSERT quando a condicao falha. Grava arquivo,
 *             linha e quem chamou, e para, como o assert original.
 * Parametros: arquivo, linha - de __FILE__ e __LINE__.
 * Retorno   : nao retorna.
 ******************************************************************************/
void caixa_preta_assert(const char *arquivo, unsigned long linha) {
	taskDISABLE_INTERRUPTS();
	if (MOTIVO_NENHUM == g_caixa_preta.motivo) {
		g_caixa_preta.motivo = MOTIVO_ASSERT;
		g_caixa_preta.arquivo = arquivo;
		g_caixa_preta.linha = linha;
		g_caixa_preta.lr = (uint32_t)(uintptr_t)__builtin_return_address(0);
	}
	for (;;) {
	}
}

/*******************************************************************************
 * Funcao: vApplicationStackOverflowHook
 * ----------------------------------------------------------------------------
 * Descricao : Gancho do FreeRTOS (configCHECK_FOR_STACK_OVERFLOW = 2): uma
 *             tarefa passou do fim da pilha. Grava o nome dela e para.
 * Parametros: tarefa - a tarefa; nome - o nome dela.
 * Retorno   : nao retorna.
 ******************************************************************************/
void vApplicationStackOverflowHook(TaskHandle_t tarefa, char *nome) {
	(void)tarefa;
	taskDISABLE_INTERRUPTS();
	if (MOTIVO_NENHUM == g_caixa_preta.motivo) {
		g_caixa_preta.motivo = MOTIVO_PILHA;
		copiar_nome(g_caixa_preta.tarefa_motivo, nome);
	}
	for (;;) {
	}
}

/*******************************************************************************
 * Funcao: vApplicationMallocFailedHook
 * ----------------------------------------------------------------------------
 * Descricao : Gancho do FreeRTOS: faltou memoria numa alocacao. Grava a tarefa
 *             que pediu e para.
 * Parametros: nenhum.
 * Retorno   : nao retorna.
 ******************************************************************************/
void vApplicationMallocFailedHook(void) {
	taskDISABLE_INTERRUPTS();
	if (MOTIVO_NENHUM == g_caixa_preta.motivo) {
		g_caixa_preta.motivo = MOTIVO_MEMORIA;
		/* Antes da primeira tarefa nao ha tarefa corrente: sem nome. */
		TaskHandle_t atual = xTaskGetCurrentTaskHandle();
		copiar_nome(g_caixa_preta.tarefa_motivo,
					(atual != NULL) ? pcTaskGetName(atual) : "antes do escalonador");
	}
	for (;;) {
	}
}

/*******************************************************************************
 * Funcao: Cy_SysLib_ProcessingFault
 * ----------------------------------------------------------------------------
 * Descricao : Substitui o gancho fraco da PDL. O tratador de falhas ja guardou
 *             os registradores em cy_faultFrame; aqui eles vao para o registro.
 *             Se um assert ja gravou o motivo, ele e mantido.
 * Parametros: nenhum.
 * Retorno   : nao retorna.
 ******************************************************************************/
void Cy_SysLib_ProcessingFault(void) {
	if (MOTIVO_NENHUM == g_caixa_preta.motivo) {
		g_caixa_preta.motivo = MOTIVO_FALHA;
		g_caixa_preta.pc = cy_faultFrame.pc;
		g_caixa_preta.lr = cy_faultFrame.lr;
		g_caixa_preta.psr = cy_faultFrame.psr;
		g_caixa_preta.cfsr = cy_faultFrame.cfsr.cfsrReg;
		g_caixa_preta.hfsr = cy_faultFrame.hfsr.hfsrReg;
		g_caixa_preta.mmfar = cy_faultFrame.mmfar;
		g_caixa_preta.bfar = cy_faultFrame.bfar;
	}
	for (;;) {
	}
}

#endif /* SEM_CAIXA_PRETA */
