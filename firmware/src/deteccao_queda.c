/*******************************************************************************
 * Arquivo    : deteccao_queda.c
 * -----------------------------------------------------------------------------
 * Descricao  : Nucleo do projeto - a deteccao de quedas orientada a evento.
 *              Contem: a ISR das interrupcoes LOW-G e HIGH-G do BMI160, a ISR do
 *              botao de usuario, a analise de tres fases (queda-livre ->
 *              impacto -> imobilidade e postura, no "Caminho B"), o botao
 *              (cancelar ou pedir socorro), a vigilancia do proprio sensor, a
 *              leitura de 1 por segundo (postura de antes da queda e detector
 *              parado por muito tempo) e a tarefa de alta prioridade que
 *              orquestra tudo.
 *
 * Fluxo      : A queda-livre e detectada em HARDWARE pelo BMI160, que acorda a
 *              tarefa_queda. A tarefa amostra o acelerometro a 200 Hz (range
 *              +-8 g) para capturar o pico do impacto e verificar a imobilidade
 *              posterior. O impacto CONFIRMA a queda; a imobilidade com mudanca
 *              de postura so QUALIFICA a confianca (alta confianca x possivel
 *              queda).
 *
 * Falhas     : um detector que para de detectar sem avisar e pior que nenhum.
 *              Por isso o sensor e conferido a cada heartbeat, e a falha vai ao
 *              gateway (bit do FallStatus) e ao LED. A tarefa tambem da prova de
 *              vida a UI, que so alimenta o watchdog enquanto ela responde.
 *
 * Depende de : comum.h (estado, eventos, globais), ble_servico.h (envio),
 *              registro_eventos.h (o que aconteceu, ate o gateway confirmar), o
 *              BMI160 do shield E-INK e o botao de usuario do kit.
 ******************************************************************************/

/* mtb_bmi160.h PRECISA ser o primeiro include (deteccao de endianness da lib;
 * senao a struct bmi160_int_pin_settg aparece "vazia" ao compilar). */
#include "mtb_bmi160.h"

#include "deteccao_queda.h"

#include "ble_servico.h"
#include "caixa_preta.h"
#include "comum.h"
#include "cybsp.h"
#include "cyhal.h"
#include "medicao.h"
#include "nucleo_queda.h"
#include "registro_eventos.h"
#include "stdio.h"
#include <FreeRTOS.h>
#include <semphr.h>
#include <string.h>
#include <task.h>

/*******************************************************************************
 * Constantes internas do modulo
 ******************************************************************************/
#define BMI160_INT_PIN (P13_1)	/* INT1 do BMI160 -> P13_1 no shield E-INK  */
#define BMI160_INT_PRIORITY (5) /* >= configMAX_SYSCALL_INTERRUPT_PRIORITY  */
#define BOTAO_INT_PRIORITY (5)	/* idem, para a ISR do botao                */

/* Estado esperado do BMI160, conferido a cada heartbeat (ver sensor_saudavel). */
#define PMU_ACEL_NORMAL (0x01) /* bits 5:4 do PMU_STATUS: acelerometro ligado */
#define INT_QUEDA_LIGADAS                                                      \
	(BMI160_LOW_G_INT_EN_MASK | BMI160_HIGH_G_X_INT_EN_MASK |                  \
	 BMI160_HIGH_G_Y_INT_EN_MASK | BMI160_HIGH_G_Z_INT_EN_MASK)

/*******************************************************************************
 * Variaveis internas (privadas ao modulo)
 ******************************************************************************/
static mtb_bmi160_t sensor_movimento;			/* objeto do BMI160          */
static cyhal_gpio_callback_data_t dados_cb_botao; /* callback do botao (persiste)*/
static uint8_t status_alerta = QUEDA_NENHUMA;	/* alerta pendente (0 a 3)      */
static bool alerta_cancelado = false; /* o ultimo alerta saiu pelo botao       */

/* Sensor: a falha e escrita so pela tarefa de queda e lida pela tela. */
static bool falha_sensor = false;	  /* o BMI160 nao responde                */
static bool pino_int_registrado = false; /* o lado do PSoC (GPIO) ja esta pronto */
static bool analise_sem_leitura = false; /* a ultima analise nao leu nada      */

/* Botao: as bordas sao carimbadas na ISR e interpretadas na tarefa. */
static volatile bool botao_em_curso = false; /* ha um aperto ainda nao decidido */
static volatile TickType_t botao_tick_aperto = 0;
static volatile TickType_t botao_tick_solta = 0;
static bool botao_solto = false;	 /* a tarefa ja viu o botao solto          */
static TickType_t botao_solto_visto = 0;
static bool socorro_dado = false;	 /* este aperto ja virou pedido de socorro */

/* Leituras de 1 por segundo: as ultimas, para a postura de antes da queda. */
typedef struct {
	int16_t x, y, z;
	TickType_t tick;
} leitura_postura_t;
static leitura_postura_t posturas[POSTURA_GUARDADAS];
static uint8_t posturas_guardadas = 0; /* quantas ja foram feitas (ate o maximo) */
static uint8_t postura_proxima = 0;	   /* onde entra a proxima                   */

/* Detector parado: a faixa de cada eixo desde o ultimo movimento. */
static bool parado_iniciado = false;
static int16_t parado_min[3], parado_max[3];
static TickType_t parado_desde = 0;
static bool sem_movimento = false; /* parado alem de SEM_MOVIMENTO_MS          */

/*******************************************************************************
 * Funcao: notificar_status
 * ----------------------------------------------------------------------------
 * Descricao : Envia ao gateway o nivel do alerta mais tres marcas: a de
 *             cancelamento, a de falha do sensor e a de detector parado. A
 *             primeira existe porque, depois de um reinicio, a placa tambem diz
 *             "normal": sem ela, o gateway avisaria aos cuidadores que a pessoa
 *             cancelou um alerta que, na verdade, se perdeu com o reset. A
 *             segunda, porque uma placa com o sensor morto tambem diz "normal", e
 *             para sempre. A terceira, porque um detector esquecido na mesa
 *             tambem: e nao protege ninguem.
 * Parametros: nenhum.
 * Retorno   : nenhum.
 ******************************************************************************/
static void notificar_status(void) {
	ble_notificar_fallstatus(status_alerta |
							 (sem_movimento ? FALLSTATUS_SEM_MOVIMENTO : 0) |
							 (falha_sensor ? FALLSTATUS_FALHA_SENSOR : 0) |
							 (alerta_cancelado ? FALLSTATUS_CANCELADO : 0));
}

/*******************************************************************************
 * Funcao: estado_de_repouso
 * ----------------------------------------------------------------------------
 * Descricao : Calcula o estado que o LED deve mostrar quando nao ha analise em
 *             curso. Existe para que nenhum caminho deixe o sistema preso no
 *             amarelo de "verificando" ou apague um alerta pendente.
 * Parametros: nenhum.
 * Retorno   : EST_PROBLEMA se ha alerta pendente (ele vale mais que a falha);
 *             EST_FALHA se o sensor nao responde; senao EST_OK (com gateway) ou
 *             EST_ATENCAO (sem gateway).
 ******************************************************************************/
static estado_sistema_t estado_de_repouso(void) {
	if (status_alerta != QUEDA_NENHUMA)
		return EST_PROBLEMA;
	if (falha_sensor)
		return EST_FALHA;
	return (g_id_conexao_ble != 0) ? EST_OK : EST_ATENCAO;
}

/*******************************************************************************
 * Funcoes: deteccao_queda_nivel e deteccao_queda_falha_sensor  (PUBLICAS)
 * ----------------------------------------------------------------------------
 * Descricao : Informam o nivel do alerta pendente e a falha do sensor ao LED e a
 *             tela. A leitura de um byte e atomica, e quem le so mostra o valor:
 *             quem decide continua sendo a tarefa de queda.
 * Parametros: nenhum.
 * Retorno   : o nivel (QUEDA_NENHUMA a QUEDA_SOCORRO); true se o sensor falhou.
 ******************************************************************************/
uint8_t deteccao_queda_nivel(void) {
	return *(volatile uint8_t *)&status_alerta;
}

bool deteccao_queda_falha_sensor(void) {
	return *(volatile bool *)&falha_sensor;
}

/*******************************************************************************
 * Funcao: elevar_alerta
 * ----------------------------------------------------------------------------
 * Descricao : Eleva o nivel do alerta, acende o vermelho e notifica o gateway.
 *             Nunca rebaixa nem repete um nivel: e isso que permite avisar no
 *             impacto (possivel queda) e refinar depois (alta confianca), sem
 *             que uma nova analise enfraqueca um alerta ainda nao reconhecido.
 * Parametros: nivel - QUEDA_POSSIVEL, QUEDA_ALTA_CONFIANCA ou QUEDA_SOCORRO.
 * Retorno   : nenhum.
 ******************************************************************************/
static void elevar_alerta(uint8_t nivel) {
	if (nivel > status_alerta) {
		/* Alerta novo comeca sem cuidador ciente; refinar mantem a confirmacao. */
		if (status_alerta == QUEDA_NENHUMA)
			g_ajuda_a_caminho = false;
		status_alerta = nivel;
		alerta_cancelado = false;
		g_estado_sistema = EST_PROBLEMA; /* vermelho ate o botao */
		registro_eventos_anotar(EVENTO_ALERTA, nivel);
		notificar_status();
	}
}

/*******************************************************************************
 * Funcao: isr_queda_bmi160
 * ----------------------------------------------------------------------------
 * Descricao : Rotina de interrupcao do BMI160 (queda-livre ou impacto). Apenas
 *             sinaliza a tarefa_queda (EVT_IMPACTO). NADA de I2C aqui: o I2C e
 *             bloqueante e lento, jamais deve ser usado dentro de uma ISR.
 * Parametros: callback_arg, event - nao utilizados.
 * Retorno   : nenhum.
 ******************************************************************************/
static void isr_queda_bmi160(void *callback_arg, cyhal_gpio_event_t event) {
	(void)callback_arg;
	(void)event;
	MED_ISR();
	BaseType_t acordou = pdFALSE;
	xTaskNotifyFromISR(g_handle_tarefa_queda, EVT_IMPACTO, eSetBits, &acordou);
	portYIELD_FROM_ISR(acordou);
}

/*******************************************************************************
 * Funcao: isr_botao
 * ----------------------------------------------------------------------------
 * Descricao : Rotina de interrupcao do botao de usuario, nas duas bordas. Carimba
 *             o instante do aperto e o da soltura e acorda a tarefa_queda
 *             (EVT_BOTAO), que decide se foi um aperto curto (cancelar) ou longo
 *             (socorro). O carimbo fica na ISR porque a tarefa pode estar no meio
 *             de uma analise de 4 s quando o botao e apertado: medido so na
 *             tarefa, um toque rapido pareceria ter durado segundos.
 * Parametros: callback_arg, event - nao utilizados (o nivel do pino diz a borda).
 * Retorno   : nenhum.
 ******************************************************************************/
static void isr_botao(void *callback_arg, cyhal_gpio_event_t event) {
	(void)callback_arg;
	(void)event;
	bool apertado = (CYBSP_BTN_PRESSED == cyhal_gpio_read(CYBSP_USER_BTN));
	/* So a borda do aperto entra na medicao de latencia (E1), como antes. */
	if (apertado)
		MED_ISR();

	TickType_t agora = xTaskGetTickCountFromISR();
	if (!apertado) {
		botao_tick_solta = agora;
	} else if (!botao_em_curso) { /* o repique nao recomeca a contagem */
		botao_tick_aperto = agora;
		botao_em_curso = true;
	}

	BaseType_t acordou = pdFALSE;
	xTaskNotifyFromISR(g_handle_tarefa_queda, EVT_BOTAO, eSetBits, &acordou);
	portYIELD_FROM_ISR(acordou);
}

/*******************************************************************************
 * Funcao: cancelar_alerta
 * ----------------------------------------------------------------------------
 * Descricao : Aperto curto: a pessoa diz que esta bem. Encerra o alerta pendente,
 *             de queda ou de socorro, e avisa o gateway com a marca de
 *             cancelamento. Sem alerta, nao faz nada.
 * Parametros: nenhum.
 * Retorno   : nenhum.
 ******************************************************************************/
static void cancelar_alerta(void) {
	if (status_alerta == QUEDA_NENHUMA)
		return;
	printf(">>> Alerta cancelado no botão\r\n");
	status_alerta = QUEDA_NENHUMA;
	alerta_cancelado = true;
	g_ajuda_a_caminho = false;
	g_estado_sistema = estado_de_repouso();
	registro_eventos_anotar(EVENTO_CANCELADO, 0);
	notificar_status();
}

/*******************************************************************************
 * Funcao: pedir_socorro
 * ----------------------------------------------------------------------------
 * Descricao : Aperto longo: a pessoa pede ajuda. Vale com ou sem queda detectada
 *             e eleva um alerta de queda ja aberto, sem perder a confirmacao de
 *             um cuidador. O LED vermelho passa a piscar rapido, para a pessoa
 *             ver que o pedido saiu (ver ui_saude.c).
 * Parametros: nenhum.
 * Retorno   : nenhum.
 ******************************************************************************/
static void pedir_socorro(void) {
	if (status_alerta >= QUEDA_SOCORRO)
		return;
	printf(">>> PEDIDO DE SOCORRO (botão segurado). Um toque curto cancela\r\n");
	elevar_alerta(QUEDA_SOCORRO);
}

/*******************************************************************************
 * Funcao: tratar_botao
 * ----------------------------------------------------------------------------
 * Descricao : Decide o aperto em curso. Curto (solto antes de SOCORRO_MS):
 *             cancela o alerta. Longo: pede socorro assim que o tempo se
 *             completa, sem esperar a pessoa soltar. Um aperto so e dado por
 *             encerrado depois de o botao ficar BOTAO_REPIQUE_MS solto: sem isso,
 *             o repique do contato ao soltar um aperto longo viraria um aperto
 *             curto e cancelaria o socorro recem-pedido.
 * Parametros: nenhum.
 * Retorno   : quanto a tarefa pode dormir ate a proxima decisao (portMAX_DELAY
 *             se nao ha aperto em curso ou se so resta esperar a soltura).
 ******************************************************************************/
static TickType_t tratar_botao(void) {
	if (!botao_em_curso)
		return portMAX_DELAY;

	TickType_t agora = xTaskGetTickCount();
	const TickType_t LIMITE = pdMS_TO_TICKS(SOCORRO_MS);
	const TickType_t REPIQUE = pdMS_TO_TICKS(BOTAO_REPIQUE_MS);

	if (CYBSP_BTN_PRESSED == cyhal_gpio_read(CYBSP_USER_BTN)) {
		botao_solto = false;
		if (socorro_dado)
			return portMAX_DELAY; /* ja pediu: so falta soltar */
		TickType_t segurando = agora - botao_tick_aperto;
		if (segurando < LIMITE)
			return LIMITE - segurando;
		socorro_dado = true;
		pedir_socorro();
		return portMAX_DELAY;
	}

	/* Solto: espera o contato se firmar antes de encerrar o aperto. */
	if (!botao_solto) {
		botao_solto = true;
		botao_solto_visto = agora;
	}
	if ((agora - botao_solto_visto) < REPIQUE)
		return REPIQUE - (agora - botao_solto_visto);

	/* As bordas vem da ISR; a secao critica evita ler um aperto pela metade. */
	taskENTER_CRITICAL();
	int32_t duracao = (int32_t)(botao_tick_solta - botao_tick_aperto);
	botao_em_curso = false;
	taskEXIT_CRITICAL();

	bool ja_pediu = socorro_dado;
	botao_solto = false;
	socorro_dado = false;
	if (!ja_pediu) {
		if (duracao >= (int32_t)LIMITE)
			pedir_socorro(); /* segurou durante uma analise, que nao viu o tempo */
		else
			cancelar_alerta();
	}
	return portMAX_DELAY;
}

#ifdef TESTE_SENSOR
/* Build de teste: finge que o sensor sumiu entre 30 s e 90 s depois do boot, para
 * provar o aviso de falha e o de volta sem desencaixar o shield com a placa
 * ligada (firmware.ps1 -TesteSensor). */
static bool teste_sensor_falhando(void) {
	TickType_t agora = xTaskGetTickCount();
	return agora > pdMS_TO_TICKS(30000) && agora < pdMS_TO_TICKS(90000);
}
#endif

/*******************************************************************************
 * Funcao: referencia_postura
 * ----------------------------------------------------------------------------
 * Descricao : Calcula a postura de antes da queda: a media das leituras de 1 por
 *             segundo que tem pelo menos POSTURA_IDADE_MINIMA_MS. A mais recente
 *             pode ja ter sido feita no meio da queda, e por isso fica de fora; as
 *             mais velhas que POSTURA_IDADE_MAXIMA_MS tambem.
 *             So soma o que ja esta na RAM, sem I2C: e chamada antes da primeira
 *             amostra da analise e nao pode atrasa-la.
 * Parametros: agora - instante do inicio da analise; media [saida] - em LSB.
 * Retorno   : true se havia ao menos uma leitura valida.
 ******************************************************************************/
static bool referencia_postura(TickType_t agora, float media[3]) {
	int32_t soma[3] = {0, 0, 0};
	int validas = 0;
	for (int i = 0; i < posturas_guardadas; i++) {
		TickType_t idade = agora - posturas[i].tick;
		if (idade >= pdMS_TO_TICKS(POSTURA_IDADE_MINIMA_MS) &&
			idade <= pdMS_TO_TICKS(POSTURA_IDADE_MAXIMA_MS)) {
			soma[0] += posturas[i].x;
			soma[1] += posturas[i].y;
			soma[2] += posturas[i].z;
			validas++;
		}
	}
	if (0 == validas)
		return false;
	for (int eixo = 0; eixo < 3; eixo++)
		media[eixo] = (float)soma[eixo] / (float)validas;
	return true;
}

/*******************************************************************************
 * Funcao: reiniciar_movimento
 * ----------------------------------------------------------------------------
 * Descricao : Recomeca a contagem do detector parado: houve movimento (um
 *             gatilho de queda, por exemplo) ou a leitura deixou de ser confiavel
 *             (sensor em falha). Nao imprime nada: no gatilho, e chamada antes
 *             da primeira amostra da analise, que a UART atrasaria. Quem chama
 *             imprime depois, com avisar_movimento().
 * Parametros: nenhum.
 * Retorno   : true se a marca de detector parado estava ligada e caiu.
 ******************************************************************************/
static bool reiniciar_movimento(void) {
	parado_iniciado = false;
	if (!sem_movimento)
		return false;
	sem_movimento = false;
	return true;
}

/* Registra no terminal que o detector voltou a se mexer. */
static void avisar_movimento(void) {
	printf("O detector voltou a se mexer\r\n");
}

/*******************************************************************************
 * Funcao: acompanhar_movimento
 * ----------------------------------------------------------------------------
 * Descricao : Acompanha a faixa de cada eixo desde o ultimo movimento. Se algum
 *             eixo variar mais que SEM_MOVIMENTO_TOLERANCIA_MG, recomeca a
 *             contagem; se ela passar de SEM_MOVIMENTO_MS, liga a marca de
 *             detector parado. Um detector esquecido fora do corpo nao protege
 *             ninguem, e uma pessoa imovel por tanto tempo tambem merece atencao.
 * Parametros: leitura - a leitura de agora.
 * Retorno   : true se a marca mudou (quem chama avisa o gateway).
 ******************************************************************************/
static bool acompanhar_movimento(const leitura_postura_t *leitura) {
	const int16_t eixos[3] = {leitura->x, leitura->y, leitura->z};
	const int32_t tolerancia = (SEM_MOVIMENTO_TOLERANCIA_MG * LSB_POR_G) / 1000;
	bool mexeu = !parado_iniciado;

	for (int i = 0; i < 3 && !mexeu; i++) {
		if (eixos[i] < parado_min[i])
			parado_min[i] = eixos[i];
		if (eixos[i] > parado_max[i])
			parado_max[i] = eixos[i];
		mexeu = ((int32_t)parado_max[i] - parado_min[i]) > tolerancia;
	}
	if (mexeu) {
		bool mudou = reiniciar_movimento();
		if (mudou) {
			avisar_movimento();
			registro_eventos_anotar(EVENTO_VOLTOU_A_MEXER, 0);
		}
		for (int i = 0; i < 3; i++)
			parado_min[i] = parado_max[i] = eixos[i];
		parado_desde = leitura->tick;
		parado_iniciado = true;
		return mudou;
	}

	if (!sem_movimento &&
		(leitura->tick - parado_desde) >= pdMS_TO_TICKS(SEM_MOVIMENTO_MS)) {
		sem_movimento = true;
		registro_eventos_anotar(EVENTO_PARADO, 0);
		printf("*** Detector parado há %lu min: fora do corpo ou pessoa imóvel ***\r\n",
			   (unsigned long)(SEM_MOVIMENTO_MS / 60000UL));
		return true;
	}
	return false;
}

/*******************************************************************************
 * Funcao: ler_postura
 * ----------------------------------------------------------------------------
 * Descricao : Leitura de 1 por segundo, no despertar da prova de vida: guarda a
 *             postura para a proxima analise e acompanha o detector parado. Sao
 *             6 bytes de I2C (cerca de 0,25 ms a 400 kHz), como a conferencia do
 *             sensor no heartbeat: um gatilho de queda que chegue nesse instante
 *             so comeca a ser analisado depois dela.
 * Parametros: nenhum.
 * Retorno   : true se a marca de detector parado mudou.
 ******************************************************************************/
static bool ler_postura(void) {
	if (falha_sensor)
		return false;
#ifdef TESTE_SENSOR
	if (teste_sensor_falhando())
		return false;
#endif
	struct bmi160_sensor_data acel;
	xSemaphoreTake(g_mutex_i2c, portMAX_DELAY);
	int8_t resultado = bmi160_get_sensor_data(BMI160_ACCEL_SEL, &acel, NULL,
											  &sensor_movimento.sensor);
	xSemaphoreGive(g_mutex_i2c);
	if (BMI160_OK != resultado)
		return false;

	leitura_postura_t *leitura = &posturas[postura_proxima];
	leitura->x = acel.x;
	leitura->y = acel.y;
	leitura->z = acel.z;
	leitura->tick = xTaskGetTickCount();
	postura_proxima = (uint8_t)((postura_proxima + 1) % POSTURA_GUARDADAS);
	if (posturas_guardadas < POSTURA_GUARDADAS)
		posturas_guardadas++;
	return acompanhar_movimento(leitura);
}

/*******************************************************************************
 * Funcao: analisar_queda
 * ----------------------------------------------------------------------------
 * Descricao : Chamada apos a interrupcao de queda-livre (low-g). Amostra o
 *             acelerometro a 200 Hz procurando o IMPACTO (pico acima do limiar)
 *             e, em seguida, a IMOBILIDADE com a postura mudada em relacao a de
 *             antes da queda. Segue o "Caminho B": o impacto confirma a queda; a
 *             postura so eleva a confianca. O gateway e avisado ja no primeiro
 *             impacto, sem esperar o fim da janela, pois o tempo ate o socorro e
 *             o que o sistema busca reduzir.
 * Parametros: nenhum (le o sensor_movimento do modulo).
 * Retorno   : QUEDA_ALTA_CONFIANCA (2) - impacto + imobilidade com a postura
 *                                        mudada, ou deitado no fim da janela;
 *             QUEDA_POSSIVEL (1)       - impacto, sem isso a tempo;
 *             QUEDA_NENHUMA (0)        - sem impacto (nao e queda).
 * Observacao : imprime uma linha [diag] com o pico e a mudanca de postura - base
 *             para a calibracao (quedas reais vs. ADLs). Deixa em
 *             analise_sem_leitura se NENHUMA leitura do sensor deu certo.
 ******************************************************************************/
static int analisar_queda(void) {
	static const nucleo_queda_params_t PARAMETROS = {
		.limiar_impacto_mg = LIMIAR_IMPACTO_MG,
		.tolerancia_parado_mg = TOLERANCIA_PARADO_MG,
		.amostras_parado = (PARADO_MS * TAXA_ANALISE_HZ) / 1000,
		.amostras_janela = (VERIFICACAO_MS * TAXA_ANALISE_HZ) / 1000,
		.lsb_por_g = LSB_POR_G,
		.angulo_minimo_graus = ANGULO_POSTURA_GRAUS,
		.amostras_postura_fim = (POSTURA_FIM_MS * TAXA_ANALISE_HZ) / 1000};
	struct bmi160_sensor_data acel;
	nucleo_queda_t nucleo;
	TickType_t instante = xTaskGetTickCount();
	bool imobilidade = false;
	int falhas = 0;
	int leituras = 0;

	nucleo_queda_iniciar(&nucleo);
	float referencia[3];
	if (referencia_postura(instante, referencia))
		nucleo_queda_referencia(&nucleo, referencia[0], referencia[1],
								referencia[2]);
	MED_ANALISE_INICIO();

	/* A janela conta periodos de 5 ms, e nao leituras boas, para uma falha de I2C
	 * nao alongar a analise. Sem falhas, e o mesmo laco do replay. */
	for (int periodo = 0; !imobilidade && periodo < PARAMETROS.amostras_janela;
		 periodo++) {
		/* [MUTEX I2C] arbitra o barramento (partilhado, em tese, com outros
		 * sensores). Hoje so o BMI160 usa, mas mantemos a disciplina. Le apenas
		 * o acelerometro: o giroscopio esta suspenso e so alongaria a transacao. */
		xSemaphoreTake(g_mutex_i2c, portMAX_DELAY);
		int8_t leitura = bmi160_get_sensor_data(BMI160_ACCEL_SEL, &acel, NULL,
												&sensor_movimento.sensor);
		xSemaphoreGive(g_mutex_i2c);

		/* Leitura falha nao entra no nucleo: o conteudo de acel seria lixo ou
		 * repetido, e poderia simular um impacto ou uma imobilidade. */
		if (BMI160_OK != leitura) {
			falhas++;
		} else {
			leituras++;
			MED_AMOSTRA(acel.x, acel.y, acel.z);

			switch (nucleo_queda_amostra(&nucleo, &PARAMETROS, acel.x, acel.y,
										 acel.z)) {
			case NUCLEO_NOVO_IMPACTO:
				/* Com alerta ja pendente nao ha envio; medir a chamada vazia
				 * poluiria o tempo da notificacao no build de medicao. */
				if (status_alerta < QUEDA_POSSIVEL) {
					MED_BLE_INICIO();
					elevar_alerta(QUEDA_POSSIVEL); /* avisa ja, refina depois */
					MED_BLE_FIM();
				}
				break;
			case NUCLEO_IMOBILIDADE_OK:
				imobilidade = true;
				break;
			case NUCLEO_CONTINUA:
				break;
			}
		}

		if (!imobilidade)
			vTaskDelayUntil(&instante, pdMS_TO_TICKS(1000 / TAXA_ANALISE_HZ));
	}
	MED_ANALISE_FIM();
	analise_sem_leitura = (0 == leituras);

	int nivel = nucleo_queda_nivel(&nucleo);
	const char *resumo;
	if (nivel == QUEDA_ALTA_CONFIANCA)
		resumo = nucleo.imobilidade ? "impacto=SIM | imobilidade=OK -> ALTA"
									: "impacto=SIM | deitado no fim -> ALTA";
	else if (nivel == QUEDA_POSSIVEL)
		resumo = nucleo.parado_em_pe
					 ? "impacto=SIM | parado sem mudar de postura -> POSSIVEL"
					 : "impacto=SIM | imobilidade=nao -> POSSIVEL";
	else
		resumo = "impacto=NAO -> nao e queda";
	int angulo = nucleo_queda_angulo_graus(&nucleo);
	if (angulo == NUCLEO_ANGULO_DESCONHECIDO)
		printf("   [diag] pico=%d mg | postura=? | %s\r\n",
			   nucleo_queda_pico_mg(&nucleo), resumo);
	else
		printf("   [diag] pico=%d mg | postura=%d graus | %s\r\n",
			   nucleo_queda_pico_mg(&nucleo), angulo, resumo);
	if (falhas > 0)
		printf("   [diag] %d leituras do BMI160 falharam\r\n", falhas);
	return nivel;
}

/*******************************************************************************
 * Funcao: configurar_sensor
 * ----------------------------------------------------------------------------
 * Descricao : Inicia o BMI160 (200 Hz, +-8 g, giroscopio suspenso) e arma as
 *             interrupcoes LOW-G (queda-livre) e HIGH-G (impacto) no INT1. Pode
 *             ser chamada de novo a qualquer momento, para recuperar um sensor
 *             que reiniciou e perdeu a configuracao: o lado do PSoC (o pino e a
 *             ISR) so e registrado na primeira vez que da certo.
 * Parametros: nenhum.
 * Retorno   : true se o sensor ficou pronto para detectar quedas.
 * Observacao : sem o mutex de I2C: a configuracao tem esperas internas (reset do
 *             sensor), e o mutex nunca e segurado durante uma espera. So esta
 *             tarefa usa o barramento.
 ******************************************************************************/
static bool configurar_sensor(void) {
#ifdef TESTE_SENSOR
	if (teste_sensor_falhando())
		return false;
#endif

	/* Na primeira vez, a biblioteca do kit prepara o objeto e reinicia o sensor.
	 * Depois, so o reinicio: repetir a primeira parte desfaria o registro do pino. */
	if (!pino_int_registrado) {
		if (CY_RSLT_SUCCESS != mtb_bmi160_init_i2c(&sensor_movimento, &g_i2c,
												  MTB_BMI160_DEFAULT_ADDRESS))
			return false;
	} else if (BMI160_OK != bmi160_init(&sensor_movimento.sensor)) {
		return false;
	}

	/* Acelerometro a 200 Hz, +-8 g (capta o pico do impacto sem saturar);
	 * giroscopio suspenso (nao usamos). */
	sensor_movimento.sensor.accel_cfg.odr = BMI160_ACCEL_ODR_200HZ;
	sensor_movimento.sensor.accel_cfg.range = BMI160_ACCEL_RANGE_8G;
	sensor_movimento.sensor.accel_cfg.bw = BMI160_ACCEL_BW_NORMAL_AVG4;
	sensor_movimento.sensor.accel_cfg.power = BMI160_ACCEL_NORMAL_MODE;
	sensor_movimento.sensor.gyro_cfg.power = BMI160_GYRO_SUSPEND_MODE;
	if (BMI160_OK != bmi160_set_sens_conf(&sensor_movimento.sensor))
		return false;

	/* --- Interrupcao LOW-G (queda-livre) no INT1 -> P13_1. --- */
	struct bmi160_int_settg cfg_int;
	memset(&cfg_int, 0, sizeof(cfg_int));
	cfg_int.int_channel = BMI160_INT_CHANNEL_1;
	cfg_int.int_type = BMI160_ACC_LOW_G_INT;
	cfg_int.int_pin_settg.output_en = BMI160_ENABLE;
	cfg_int.int_pin_settg.output_mode = BMI160_DISABLE; /* push-pull        */
	cfg_int.int_pin_settg.output_type = BMI160_ENABLE;	/* ativo em nivel alto*/
	cfg_int.int_pin_settg.edge_ctrl = BMI160_ENABLE;	/* borda            */
	cfg_int.int_pin_settg.input_en = BMI160_DISABLE;
	cfg_int.int_pin_settg.latch_dur = BMI160_LATCH_DUR_NONE;
	cfg_int.int_type_cfg.acc_low_g_int.low_en = BMI160_ENABLE;
	cfg_int.int_type_cfg.acc_low_g_int.low_thres = LOWG_THRES;
	cfg_int.int_type_cfg.acc_low_g_int.low_dur = LOWG_DUR;
	cfg_int.int_type_cfg.acc_low_g_int.low_hyst = 0;
	cfg_int.int_type_cfg.acc_low_g_int.low_mode = LOWG_MODO;
	cfg_int.int_type_cfg.acc_low_g_int.low_data_src = 0; /* dados filtrados   */

	if (!pino_int_registrado) {
		if (CY_RSLT_SUCCESS !=
			mtb_bmi160_config_int(&sensor_movimento, &cfg_int, BMI160_INT_PIN,
								  BMI160_INT_PRIORITY, CYHAL_GPIO_IRQ_RISE,
								  isr_queda_bmi160, NULL))
			return false;
		pino_int_registrado = true;
	} else if (BMI160_OK !=
			   bmi160_set_int_config(&cfg_int, &sensor_movimento.sensor)) {
		return false;
	}

	/* --- Interrupcao HIGH-G no mesmo INT1: acorda a mesma analise. --- */
	cfg_int.int_type = BMI160_ACC_HIGH_G_INT;
	memset(&cfg_int.int_type_cfg, 0, sizeof(cfg_int.int_type_cfg));
	cfg_int.int_type_cfg.acc_high_g_int.high_g_x = BMI160_ENABLE;
	cfg_int.int_type_cfg.acc_high_g_int.high_g_y = BMI160_ENABLE;
	cfg_int.int_type_cfg.acc_high_g_int.high_g_z = BMI160_ENABLE;
	cfg_int.int_type_cfg.acc_high_g_int.high_hy = 0;
	cfg_int.int_type_cfg.acc_high_g_int.high_data_src = 0; /* filtrado, como o low-g */
	cfg_int.int_type_cfg.acc_high_g_int.high_thres = HIGHG_THRES;
	cfg_int.int_type_cfg.acc_high_g_int.high_dur = HIGHG_DUR;
	return BMI160_OK == bmi160_set_int_config(&cfg_int, &sensor_movimento.sensor);
}

/*******************************************************************************
 * Funcao: sensor_saudavel
 * ----------------------------------------------------------------------------
 * Descricao : Le tres registradores do BMI160 e confere se ele ainda e o sensor
 *             que configuramos: identificacao, acelerometro ligado e as
 *             interrupcoes de queda armadas. Um sensor que reinicia sozinho
 *             (mau contato do shield, queda de tensao) volta desligado e sem
 *             interrupcoes, e a placa nunca mais acordaria para uma queda.
 * Parametros: id, pmu, ints [saida] - os valores lidos, para o diagnostico.
 * Retorno   : true se o sensor respondeu e esta como foi configurado.
 * Observacao : sao tres transacoes curtas de I2C, uma vez por heartbeat, feitas
 *             pela propria tarefa de queda: um gatilho que chegue nesse instante
 *             espera menos de 1 ms.
 ******************************************************************************/
static bool sensor_saudavel(uint8_t *id, uint8_t *pmu, uint8_t *ints) {
	*id = *pmu = *ints = 0;
#ifdef TESTE_SENSOR
	if (teste_sensor_falhando())
		return false;
#endif
	xSemaphoreTake(g_mutex_i2c, portMAX_DELAY);
	bool leu = (BMI160_OK == bmi160_get_regs(BMI160_CHIP_ID_ADDR, id, 1,
											 &sensor_movimento.sensor)) &&
			   (BMI160_OK == bmi160_get_regs(BMI160_PMU_STATUS_ADDR, pmu, 1,
											 &sensor_movimento.sensor)) &&
			   (BMI160_OK == bmi160_get_regs(BMI160_INT_ENABLE_1_ADDR, ints, 1,
											 &sensor_movimento.sensor));
	xSemaphoreGive(g_mutex_i2c);

	return leu && (BMI160_CHIP_ID == *id) &&
		   (PMU_ACEL_NORMAL == ((*pmu >> 4) & 0x03)) &&
		   (INT_QUEDA_LIGADAS == (*ints & INT_QUEDA_LIGADAS));
}

/*******************************************************************************
 * Funcao: verificar_sensor
 * ----------------------------------------------------------------------------
 * Descricao : Confere o sensor e tenta recupera-lo. Se ele saiu da configuracao
 *             e a reconfiguracao deu certo, so registra no terminal; se nao
 *             responde, marca a falha (LED magenta, bit no FallStatus). Com a
 *             falha marcada, tenta de novo a cada chamada e a desfaz quando o
 *             sensor volta.
 * Parametros: nenhum.
 * Retorno   : true se o estado de falha mudou (quem chama notifica o gateway).
 ******************************************************************************/
static bool verificar_sensor(void) {
	uint8_t id = 0, pmu = 0, ints = 0;
	bool antes = falha_sensor;

	if (!antes && sensor_saudavel(&id, &pmu, &ints))
		return false;

	bool pronto = configurar_sensor();
	if (pronto && !antes)
		printf("[sensor] BMI160 estava fora da configuração (id=%02X pmu=%02X int=%02X), "
			   "reconfigurado\r\n",
			   id, pmu, ints);
	falha_sensor = !pronto;
	if (falha_sensor == antes)
		return false;
	if (falha_sensor)
		reiniciar_movimento(); /* sem leitura, nao da para dizer se esta parado */

	printf(falha_sensor
			   ? "[sensor] *** O SENSOR NÃO RESPONDE: quedas não são detectadas ***\r\n"
			   : "[sensor] O sensor voltou a responder\r\n");
	registro_eventos_anotar(falha_sensor ? EVENTO_SENSOR_FALHOU
										 : EVENTO_SENSOR_VOLTOU,
							0);
	g_estado_sistema = estado_de_repouso();
	return true;
}

/*******************************************************************************
 * Funcao: deteccao_queda_iniciar_hardware
 * ----------------------------------------------------------------------------
 * Descricao : Configura o botao de usuario como interrupcao nas duas bordas
 *             (apertar e soltar) e tenta iniciar o BMI160. Chamada uma vez, com
 *             o I2C e o mutex ja prontos. Se o sensor nao responder, nao fica
 *             presa: antes ficava, com o LED verde e o gateway conectado, e
 *             ninguem saberia que as quedas nao estavam sendo detectadas.
 * Parametros: nenhum.
 * Retorno   : nenhum (falhas sao reportadas via printf, LED e FallStatus).
 ******************************************************************************/
void deteccao_queda_iniciar_hardware(void) {
	MED_INICIAR();

	/* --- Botao de usuario. Se CYBSP_USER_BTN_DRIVE nao existir no BSP, use
	 * CYHAL_GPIO_DRIVE_PULLUP. --- */
	cyhal_gpio_init(CYBSP_USER_BTN, CYHAL_GPIO_DIR_INPUT, CYBSP_USER_BTN_DRIVE,
					CYBSP_BTN_OFF);
	dados_cb_botao.callback = isr_botao;
	dados_cb_botao.callback_arg = NULL;
	cyhal_gpio_register_callback(CYBSP_USER_BTN, &dados_cb_botao);
	cyhal_gpio_enable_event(CYBSP_USER_BTN, CYHAL_GPIO_IRQ_BOTH,
							BOTAO_INT_PRIORITY, true);

	/* --- BMI160 e as duas interrupcoes de queda. --- */
	falha_sensor = !configurar_sensor();
	if (falha_sensor) {
		registro_eventos_anotar(EVENTO_SENSOR_FALHOU, 0);
		printf("[sensor] *** O SENSOR NÃO RESPONDE: quedas não são detectadas ***\r\n");
		g_estado_sistema = estado_de_repouso();
	} else {
		printf("Sensor pronto: queda livre e impacto armados (INT1)\n");
	}
	notificar_status(); /* deixa o valor certo para a primeira leitura */
}

/*******************************************************************************
 * Funcao: tarefa_queda
 * ----------------------------------------------------------------------------
 * Descricao : Tarefa FreeRTOS de alta prioridade da deteccao de quedas. Dorme
 *             ate um evento e trata cada um: impacto (analisa e alerta), botao
 *             (cancela ou pede socorro), heartbeat (confere o sensor e envia o
 *             sinal de vida ao gateway) e prova de vida (pedida pela UI a cada
 *             segundo, quando tambem le a postura). Ao fim de cada despertar,
 *             envia o que esta esperando (ble_bombear): e a unica tarefa que
 *             envia pelo Bluetooth. So tem prazo para acordar sozinha enquanto um aperto do
 *             botao esta em curso.
 * Parametros: arg - nao utilizado.
 * Retorno   : nao retorna (laco infinito).
 ******************************************************************************/
void tarefa_queda(void *arg) {
	(void)arg;

	g_handle_tarefa_queda = xTaskGetCurrentTaskHandle();

	/* Prepara o botao, o BMI160 e as interrupcoes. */
	deteccao_queda_iniciar_hardware();

	TickType_t espera = portMAX_DELAY;
	for (;;) {
		/* Dorme ate um evento, ou ate o prazo do botao em curso. */
		uint32_t eventos = 0;
		caixa_preta_etapa(ETAPA_ESPERANDO);
		xTaskNotifyWait(0x00, 0xFFFFFFFF, &eventos, espera);
		MED_TAREFA_ACORDOU(eventos);

		/* Prova de vida para o watchdog (ver comum.h). */
		g_batidas_queda = g_batidas_queda + 1;
		/* Caixa-preta: duas gravacoes na RAM, sem chamada (ver caixa_preta.h). */
		caixa_preta_queda_acordou(eventos);

#ifdef TESTE_TRAVA_QUEDA
		/* Build de teste: 30 s depois do boot, a tarefa bloqueia para sempre,
		 * como num impasse. A UI segue rodando; quem reinicia a placa e a prova
		 * de vida (firmware.ps1 -TesteTravaQueda). */
		if (xTaskGetTickCount() > pdMS_TO_TICKS(30000)) {
			printf("[teste] tarefa de queda bloqueada de proposito\r\n");
			for (;;)
				vTaskDelay(portMAX_DELAY);
		}
#endif

#ifdef TESTE_FALHA
		/* Build de teste: 30 s depois do boot, executa uma instrucao invalida
		 * (falha de hardware). O watchdog reinicia a placa e o boot seguinte deve
		 * imprimir a caixa-preta com o motivo e o endereco (firmware.ps1
		 * -TesteFalha). */
		if (xTaskGetTickCount() > pdMS_TO_TICKS(30000)) {
			printf("[teste] falha de hardware provocada de proposito\r\n");
			vTaskDelay(pdMS_TO_TICKS(50)); /* deixa a UART esvaziar */
			__builtin_trap();
		}
#endif

		/* --- Evento de impacto (low-g ou high-g do BMI160) --- */
		if (eventos & EVT_IMPACTO) {
			caixa_preta_etapa(ETAPA_ANALISANDO);
			if (status_alerta == QUEDA_NENHUMA)
				g_estado_sistema = EST_ATENCAO; /* amarelo: verificando */
			/* Um gatilho e movimento. O aviso de que o detector voltou a se mexer
			 * vai depois da analise, que nao pode esperar por ele. */
			bool voltou_a_mexer = reiniciar_movimento();

			/* Sem Deep Sleep entre amostras: a volta do sono poderia perturbar
			 * os 200 Hz. Nada de printf antes da primeira amostra: a UART
			 * atrasaria o inicio da analise. */
			cyhal_syspm_lock_deepsleep();
			int nivel = analisar_queda();
			cyhal_syspm_unlock_deepsleep();

			/* O impacto dispara o high-g de novo durante a analise. Se ela acabou
			 * na imobilidade, todo gatilho pendente e anterior aos 2 s parados,
			 * logo e desta mesma queda: sem isto, uma segunda analise de 4 s
			 * atrasaria o botao. Nos outros niveis, o gatilho pendente pode ser
			 * um evento novo e continua valendo, como no replay. */
			if (nivel == QUEDA_ALTA_CONFIANCA)
				ulTaskNotifyValueClear(NULL, EVT_IMPACTO);

			if (nivel >= QUEDA_POSSIVEL) {
				printf(nivel == QUEDA_ALTA_CONFIANCA
						   ? ">>> QUEDA DETECTADA (alta confiança). Um toque no "
							 "botão cancela\r\n"
						   : ">>> POSSÍVEL QUEDA. Um toque no botão cancela\r\n");
				elevar_alerta((uint8_t)nivel);
			} else {
				g_estado_sistema = estado_de_repouso(); /* alarme descartado */
			}

			if (voltou_a_mexer) {
				avisar_movimento();
				registro_eventos_anotar(EVENTO_VOLTOU_A_MEXER, 0);
			}
			/* Nenhuma leitura deu certo: o sensor pode ter sumido no meio. */
			if ((analise_sem_leitura && verificar_sensor()) || voltou_a_mexer)
				notificar_status();
		}

		/* --- Uma vez por segundo (prova de vida): postura e detector parado --- */
		if (eventos & EVT_VIVO) {
			caixa_preta_etapa(ETAPA_LENDO_POSTURA);
			registro_eventos_marcar_tempo();
			if (ler_postura())
				notificar_status();
		}

		/* --- Heartbeat: confere o sensor e manda o sinal de vida ao gateway --- */
		if (eventos & EVT_HEARTBEAT) {
			caixa_preta_etapa(ETAPA_CONFERINDO_SENSOR);
			verificar_sensor();
			caixa_preta_etapa(ETAPA_NOTIFICANDO);
			notificar_status();
		}

		/* --- Anuncio BLE expirado sem gateway: volta a anunciar --- */
		if (eventos & EVT_ANUNCIO) {
			caixa_preta_etapa(ETAPA_REANUNCIANDO);
			ble_reiniciar_anuncio();
		}

		/* --- Botao: a cada volta, porque a decisao depende tambem do tempo --- */
		caixa_preta_etapa(ETAPA_BOTAO);
		espera = tratar_botao();
		if (espera == 0)
			espera = 1;

		/* --- Envio BLE pendente: confirmacoes, FallStatus e eventos --- */
		caixa_preta_etapa(ETAPA_NOTIFICANDO);
		ble_bombear();
	}
}
