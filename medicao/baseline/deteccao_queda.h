/*******************************************************************************
 * Arquivo    : deteccao_queda.h
 * -----------------------------------------------------------------------------
 * Descricao  : Interface do modulo de deteccao de quedas - o nucleo do projeto.
 *              Expoe a tarefa de queda (a criar em main.c) e reune, num unico
 *              lugar, os PARAMETROS DE CALIBRACAO do algoritmo, para facilitar
 *              o ajuste durante os ensaios (sensibilidade x especificidade).
 *
 * Estrategia : Deteccao orientada a EVENTO. A interrupcao LOW-G do BMI160
 *              (queda-livre) acorda a tarefa; a tarefa amostra rapido (200 Hz)
 *              para avaliar o IMPACTO e a IMOBILIDADE ("Caminho B").
 ******************************************************************************/

#ifndef DETECCAO_QUEDA_H
#define DETECCAO_QUEDA_H

/*******************************************************************************
 * PARAMETROS DE CALIBRACAO
 * =============================================================================
 * Todos os "numeros magicos" da deteccao ficam aqui, juntos e documentados,
 * para o ajuste empirico (quedas simuladas vs. ADLs) ser rapido e rastreavel.
 * Os valores de partida vem da literatura (Bourke 2007; Bagala 2012; revisao
 * Sensors 2025) e devem ser refinados para a colocacao real do sensor.
 ******************************************************************************/

/* --- Amostragem da analise ------------------------------------------------ */
/* Taxa da rajada de amostragem apos o gatilho de queda-livre.                */
/* NOTA: exige configTICK_RATE_HZ >= 200 (no PSoC 6 costuma ser 1000).        */
#define TAXA_ANALISE_HZ (200)

/* --- Janelas de tempo ----------------------------------------------------- */
#define VERIFICACAO_MS (4000) /* janela total da analise apos a queda-livre  */
#define PARADO_MS (2000)	  /* imobilidade exigida apos o impacto (~2 s)   */

/* --- Escala do acelerometro ----------------------------------------------- */
/* LSB por g = 32768 / range_em_g. Em +-8 g -> 4096. (Se mudar o range do     */
/* acelerometro, mude aqui tambem.)                                           */
#define LSB_POR_G (4096)

/* --- Limiares da deteccao (PONTOS DE CALIBRACAO) -------------------------- */
/* Impacto: magnitude (mg) acima da qual consideramos que houve o baque.      */
/* Literatura ~1,79 g a 3,52 g; projeto: 2,5 g.                               */
#define LIMIAR_IMPACTO_MG (2500)

/* Imobilidade: desvio (mg) em relacao a 1 g abaixo do qual = "parado".       */
#define TOLERANCIA_PARADO_MG (200)

/* --- Interrupcao LOW-G do BMI160 (queda-livre) - PONTOS DE CALIBRACAO ------ */
/* low_thres: LSB = 7,81 mg (fixo, independe do range). 60 -> ~0,47 g.        */
/* Literatura para queda-livre: ~0,41 g a 0,73 g.                             */
#define LOWG_THRES (60)
/* low_dur: duracao = (valor + 1) x 2,5 ms. 10 -> ~27 ms de queda-livre.      */
#define LOWG_DUR (10)

/* --- Retencao do alerta --------------------------------------------------- */
/* Periodo do "sinal de vida" (heartbeat) enviado ao gateway pelo BLE.        */
#define HEARTBEAT_MS (60000) /* 60 s */

/*******************************************************************************
 * Funcoes publicas
 ******************************************************************************/

/*******************************************************************************
 * Funcao: deteccao_queda_iniciar_hardware
 * ----------------------------------------------------------------------------
 * Descricao : Inicializa o BMI160 (via I2C) e arma a interrupcao LOW-G, alem
 *             de configurar o botao de usuario como fonte de interrupcao para
 *             reconhecer o alerta. Deve ser chamada uma vez, ja com o
 *             barramento I2C e o mutex prontos.
 * Parametros: nenhum.
 * Retorno   : nenhum (registra falhas via printf).
 ******************************************************************************/
void deteccao_queda_iniciar_hardware(void);

/*******************************************************************************
 * Funcao: tarefa_queda
 * ----------------------------------------------------------------------------
 * Descricao : Tarefa FreeRTOS (alta prioridade) da deteccao de quedas. Dorme
 *             ate um evento (impacto, botao ou heartbeat) e reage a cada um.
 * Parametros: arg - nao utilizado (exigido pela assinatura do FreeRTOS).
 * Retorno   : nao retorna (laco infinito).
 ******************************************************************************/
void tarefa_queda(void *arg);

#endif /* DETECCAO_QUEDA_H */
