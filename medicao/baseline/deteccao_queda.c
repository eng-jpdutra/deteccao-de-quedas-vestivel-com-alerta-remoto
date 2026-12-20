/*******************************************************************************
 * Arquivo    : deteccao_queda.c
 * -----------------------------------------------------------------------------
 * Descricao  : Nucleo do projeto - a deteccao de quedas orientada a evento.
 *              Contem: a ISR da interrupcao LOW-G do BMI160 (queda-livre), a
 *              ISR do botao de usuario, a analise de tres fases (queda-livre ->
 *              impacto -> imobilidade, no "Caminho B") e a tarefa de alta
 *              prioridade que orquestra tudo.
 *
 * Fluxo      : A queda-livre e detectada em HARDWARE pelo BMI160, que acorda a
 *              tarefa_queda. A tarefa amostra o acelerometro a 200 Hz (range
 *              +-8 g) para capturar o pico do impacto e verificar a imobilidade
 *              posterior. O impacto CONFIRMA a queda; a imobilidade so QUALIFICA
 *              a confianca (alta confianca x possivel queda).
 *
 * Depende de : comum.h (estado, eventos, globais), ble_servico.h (notificacao),
 *              o BMI160 do shield E-INK e o botao de usuario do kit.
 ******************************************************************************/

/* mtb_bmi160.h PRECISA ser o primeiro include (deteccao de endianness da lib;
 * senao a struct bmi160_int_pin_settg aparece "vazia" ao compilar). */
#include "mtb_bmi160.h"

#include "deteccao_queda.h"

#include "ble_servico.h"
#include "comum.h"
#include "cybsp.h"
#include "cyhal.h"
#include "stdio.h"
#include <FreeRTOS.h>
#include <math.h>
#include <semphr.h>
#include <string.h>
#include <task.h>

/*******************************************************************************
 * Constantes internas do modulo
 ******************************************************************************/
#define BMI160_INT_PIN (P13_1)	/* INT1 do BMI160 -> P13_1 no shield E-INK  */
#define BMI160_INT_PRIORITY (5) /* >= configMAX_SYSCALL_INTERRUPT_PRIORITY  */
#define BOTAO_INT_PRIORITY (5)	/* idem, para a ISR do botao                */

/*******************************************************************************
 * Variaveis internas (privadas ao modulo)
 ******************************************************************************/
static mtb_bmi160_t sensor_movimento;			/* objeto do BMI160          */
static cyhal_gpio_callback_data_t dados_cb_botao; /* callback do botao (persiste)*/
static uint8_t status_alerta = QUEDA_NENHUMA;	/* alerta pendente (0, 1 ou 2)  */

/*******************************************************************************
 * Funcao: estado_de_repouso
 * ----------------------------------------------------------------------------
 * Descricao : Calcula o estado que o LED deve mostrar quando nao ha analise em
 *             curso. Existe para que nenhum caminho deixe o sistema preso no
 *             amarelo de "verificando" ou apague um alerta pendente.
 * Parametros: nenhum.
 * Retorno   : EST_PROBLEMA se ha alerta pendente; senao EST_OK (com gateway) ou
 *             EST_ATENCAO (sem gateway).
 ******************************************************************************/
static estado_sistema_t estado_de_repouso(void) {
	if (status_alerta != QUEDA_NENHUMA)
		return EST_PROBLEMA;
	return (g_id_conexao_ble != 0) ? EST_OK : EST_ATENCAO;
}

/*******************************************************************************
 * Funcao: elevar_alerta
 * ----------------------------------------------------------------------------
 * Descricao : Eleva o nivel do alerta, acende o vermelho e notifica o gateway.
 *             Nunca rebaixa nem repete um nivel: e isso que permite avisar no
 *             impacto (possivel queda) e refinar depois (alta confianca), sem
 *             que uma nova analise enfraqueca um alerta ainda nao reconhecido.
 * Parametros: nivel - QUEDA_POSSIVEL ou QUEDA_ALTA_CONFIANCA.
 * Retorno   : nenhum.
 ******************************************************************************/
static void elevar_alerta(uint8_t nivel) {
	if (nivel > status_alerta) {
		status_alerta = nivel;
		g_estado_sistema = EST_PROBLEMA; /* vermelho ate o botao */
		ble_notificar_fallstatus(status_alerta);
	}
}

/*******************************************************************************
 * Funcao: isr_queda_bmi160
 * ----------------------------------------------------------------------------
 * Descricao : Rotina de interrupcao da queda-livre (LOW-G) do BMI160. Apenas
 *             sinaliza a tarefa_queda (EVT_IMPACTO). NADA de I2C aqui: o I2C e
 *             bloqueante e lento, jamais deve ser usado dentro de uma ISR.
 * Parametros: callback_arg, event - nao utilizados.
 * Retorno   : nenhum.
 ******************************************************************************/
static void isr_queda_bmi160(void *callback_arg, cyhal_gpio_event_t event) {
	(void)callback_arg;
	(void)event;
	BaseType_t acordou = pdFALSE;
	xTaskNotifyFromISR(g_handle_tarefa_queda, EVT_IMPACTO, eSetBits, &acordou);
	portYIELD_FROM_ISR(acordou);
}

/*******************************************************************************
 * Funcao: isr_botao
 * ----------------------------------------------------------------------------
 * Descricao : Rotina de interrupcao do botao de usuario. Sinaliza a
 *             tarefa_queda (EVT_BOTAO) para reconhecer/limpar o alerta. Sem
 *             debounce dedicado: a acao de limpar e idempotente, entao repique
 *             de contato e inofensivo.
 * Parametros: callback_arg, event - nao utilizados.
 * Retorno   : nenhum.
 ******************************************************************************/
static void isr_botao(void *callback_arg, cyhal_gpio_event_t event) {
	(void)callback_arg;
	(void)event;
	BaseType_t acordou = pdFALSE;
	xTaskNotifyFromISR(g_handle_tarefa_queda, EVT_BOTAO, eSetBits, &acordou);
	portYIELD_FROM_ISR(acordou);
}

/*******************************************************************************
 * Funcao: analisar_queda
 * ----------------------------------------------------------------------------
 * Descricao : Chamada apos a interrupcao de queda-livre (low-g). Amostra o
 *             acelerometro a 200 Hz procurando o IMPACTO (pico acima do limiar)
 *             e, em seguida, a IMOBILIDADE. Segue o "Caminho B": o impacto
 *             confirma a queda; a imobilidade so eleva a confianca. O gateway e
 *             avisado ja no primeiro impacto, sem esperar o fim da janela, pois
 *             o tempo ate o socorro e o que o sistema busca reduzir.
 * Parametros: nenhum (le o sensor_movimento do modulo).
 * Retorno   : QUEDA_ALTA_CONFIANCA (2) - impacto + imobilidade;
 *             QUEDA_POSSIVEL (1)       - impacto, sem imobilidade a tempo;
 *             QUEDA_NENHUMA (0)        - sem impacto (nao e queda).
 * Observacao : imprime uma linha [diag] com o pico medido - base para a
 *             calibracao (registrar picos de quedas reais vs. ADLs).
 ******************************************************************************/
static int analisar_queda(void) {
	mtb_bmi160_data_t d;
	TickType_t instante = xTaskGetTickCount();
	const int MAX_AMOSTRAS = (VERIFICACAO_MS * TAXA_ANALISE_HZ) / 1000;
	const int PARADO_NEC = (PARADO_MS * TAXA_ANALISE_HZ) / 1000;
	bool impacto = false, acima = false;
	int parado = 0, pico_mg = 0;

	for (int i = 0; i < MAX_AMOSTRAS; i++) {
		/* [MUTEX I2C] arbitra o barramento (partilhado, em tese, com outros
		 * sensores). Hoje so o BMI160 usa, mas mantemos a disciplina. */
		xSemaphoreTake(g_mutex_i2c, portMAX_DELAY);
		mtb_bmi160_read(&sensor_movimento, &d);
		xSemaphoreGive(g_mutex_i2c);

		/* Magnitude do vetor de aceleracao, convertida para mili-g. */
		float mag =
			sqrtf((float)d.accel.x * d.accel.x + (float)d.accel.y * d.accel.y +
				  (float)d.accel.z * d.accel.z);
		int mag_mg = (int)(mag * 1000.0f / LSB_POR_G);
		if (mag_mg > pico_mg)
			pico_mg = mag_mg; /* registra o maior pico (diagnostico) */

		/* Desvio em relacao a 1 g (repouso) - usado para a imobilidade. */
		int desvio = mag_mg - 1000;
		if (desvio < 0)
			desvio = -desvio;

		/* Fase 2: impacto - detectado na borda de subida acima do limiar. */
		if (mag_mg > LIMIAR_IMPACTO_MG) {
			if (!acima) {
				acima = true;
				if (!impacto) {
					impacto = true;
					elevar_alerta(QUEDA_POSSIVEL); /* avisa ja, refina depois */
				}
			}
		} else {
			acima = false;
		}

		/* Fase 3: apos o impacto, conta amostras seguidas "paradas". */
		if (impacto) {
			if (desvio < TOLERANCIA_PARADO_MG)
				parado++;
			else
				parado = 0;

			if (parado >= PARADO_NEC) {
				printf("   [diag] low-g | pico=%d mg | impacto=SIM | "
					   "imobilidade=OK -> ALTA\r\n",
					   pico_mg);
				return QUEDA_ALTA_CONFIANCA;
			}
		}

		vTaskDelayUntil(&instante, pdMS_TO_TICKS(1000 / TAXA_ANALISE_HZ));
	}

	/* Janela expirou. Se houve impacto, ainda e queda (sem imobilidade a
	 * tempo) -> possivel queda. Sem impacto -> nao e queda. */
	if (impacto) {
		printf("   [diag] low-g | pico=%d mg | impacto=SIM | "
			   "imobilidade=nao -> POSSIVEL\r\n",
			   pico_mg);
		return QUEDA_POSSIVEL;
	}
	printf("   [diag] low-g | pico=%d mg | impacto=NAO -> nao e queda\r\n",
		   pico_mg);
	return QUEDA_NENHUMA;
}

/*******************************************************************************
 * Funcao: deteccao_queda_iniciar_hardware
 * ----------------------------------------------------------------------------
 * Descricao : Inicializa o BMI160 (200 Hz, +-8 g, giroscopio suspenso), arma a
 *             interrupcao LOW-G (queda-livre) no INT1 e configura o botao de
 *             usuario como interrupcao (borda de descida) para reconhecer o
 *             alerta. Chamada uma vez, com o I2C e o mutex ja prontos.
 * Parametros: nenhum.
 * Retorno   : nenhum (falhas sao reportadas via printf).
 ******************************************************************************/
void deteccao_queda_iniciar_hardware(void) {
	cy_rslt_t resultado;

	/* --- BMI160: inicializacao com recuperacao (o I2C ja foi criado). --- */
	while (CY_RSLT_SUCCESS != mtb_bmi160_init_i2c(&sensor_movimento, &g_i2c,
												  MTB_BMI160_DEFAULT_ADDRESS)) {
		printf("BMI160 nao respondeu. Reconecte o USB se persistir...\n");
		vTaskDelay(pdMS_TO_TICKS(1000));
	}
	mtb_bmi160_config_default(&sensor_movimento);

	/* Acelerometro a 200 Hz, +-8 g (capta o pico do impacto sem saturar);
	 * giroscopio suspenso (nao usamos). */
	sensor_movimento.sensor.accel_cfg.odr = BMI160_ACCEL_ODR_200HZ;
	sensor_movimento.sensor.accel_cfg.range = BMI160_ACCEL_RANGE_8G;
	sensor_movimento.sensor.accel_cfg.bw = BMI160_ACCEL_BW_NORMAL_AVG4;
	sensor_movimento.sensor.accel_cfg.power = BMI160_ACCEL_NORMAL_MODE;
	sensor_movimento.sensor.gyro_cfg.power = BMI160_GYRO_SUSPEND_MODE;
	if (BMI160_OK != bmi160_set_sens_conf(&sensor_movimento.sensor))
		printf("Falha ao configurar o BMI160!\n");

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
	cfg_int.int_type_cfg.acc_low_g_int.low_mode = 1; /* axis-summing (magnitude)*/
	cfg_int.int_type_cfg.acc_low_g_int.low_data_src = 0; /* dados filtrados   */

	resultado = mtb_bmi160_config_int(&sensor_movimento, &cfg_int,
									  BMI160_INT_PIN, BMI160_INT_PRIORITY,
									  CYHAL_GPIO_IRQ_RISE, isr_queda_bmi160, NULL);
	if (CY_RSLT_SUCCESS != resultado)
		printf("Falha ao armar a interrupcao low-g!\n");
	else
		printf("Interrupcao LOW-G (queda-livre) armada no P13_1 (INT1).\n");

	/* --- Botao de usuario: interrupcao na borda de descida (pressionar). Se
	 * CYBSP_USER_BTN_DRIVE nao existir no BSP, use CYHAL_GPIO_DRIVE_PULLUP. --- */
	cyhal_gpio_init(CYBSP_USER_BTN, CYHAL_GPIO_DIR_INPUT, CYBSP_USER_BTN_DRIVE,
					CYBSP_BTN_OFF);
	dados_cb_botao.callback = isr_botao;
	dados_cb_botao.callback_arg = NULL;
	cyhal_gpio_register_callback(CYBSP_USER_BTN, &dados_cb_botao);
	cyhal_gpio_enable_event(CYBSP_USER_BTN, CYHAL_GPIO_IRQ_FALL,
							BOTAO_INT_PRIORITY, true);
}

/*******************************************************************************
 * Funcao: tarefa_queda
 * ----------------------------------------------------------------------------
 * Descricao : Tarefa FreeRTOS de alta prioridade da deteccao de quedas. Dorme
 *             indefinidamente (portMAX_DELAY) e acorda por eventos, tratando
 *             cada um: impacto (analisa e alerta), botao (reconhece o alerta)
 *             e heartbeat (envia o sinal de vida ao gateway). E puramente
 *             REATIVA: nao faz polling de tempo.
 * Parametros: arg - nao utilizado.
 * Retorno   : nao retorna (laco infinito).
 ******************************************************************************/
void tarefa_queda(void *arg) {
	(void)arg;

	g_handle_tarefa_queda = xTaskGetCurrentTaskHandle();

	/* Prepara o BMI160 e as interrupcoes (queda e botao). */
	deteccao_queda_iniciar_hardware();

	for (;;) {
		/* Dorme PARA SEMPRE ate um evento (impacto, botao ou heartbeat). */
		uint32_t eventos = 0;
		xTaskNotifyWait(0x00, 0xFFFFFFFF, &eventos, portMAX_DELAY);

		/* --- Evento de impacto (queda-livre detectada pelo low-g) --- */
		if (eventos & EVT_IMPACTO) {
			printf(">>> Queda-livre (low-g). Verificando...\r\n");
			if (status_alerta == QUEDA_NENHUMA)
				g_estado_sistema = EST_ATENCAO; /* amarelo: verificando */

			int nivel = analisar_queda();
			if (nivel >= QUEDA_POSSIVEL) {
				printf(nivel == QUEDA_ALTA_CONFIANCA
						   ? ">>> QUEDA (alta confianca)! Aperte o botao p/ "
							 "limpar.\r\n"
						   : ">>> POSSIVEL QUEDA! Aperte o botao p/ limpar.\r\n");
				elevar_alerta((uint8_t)nivel);
			} else {
				g_estado_sistema = estado_de_repouso(); /* alarme descartado */
			}
		}

		/* --- Evento de botao (reconhecer/limpar o alerta) --- */
		if (eventos & EVT_BOTAO) {
			if (status_alerta != QUEDA_NENHUMA) { /* so se ha alerta pendente */
				printf(">>> Alerta reconhecido pelo usuario (botao).\r\n");
				status_alerta = QUEDA_NENHUMA;
				g_estado_sistema = estado_de_repouso();
				ble_notificar_fallstatus(status_alerta);
			}
		}

		/* --- Evento de heartbeat (sinal de vida periodico ao gateway) --- */
		if (eventos & EVT_HEARTBEAT) {
			ble_notificar_fallstatus(status_alerta);
		}
	}
}
