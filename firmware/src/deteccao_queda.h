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
 *              para avaliar o IMPACTO, a IMOBILIDADE e a POSTURA ("Caminho B").
 *              Fora da analise, uma leitura por segundo guarda a postura de antes
 *              da queda e acompanha se o detector ficou parado por muito tempo.
 ******************************************************************************/

#ifndef DETECCAO_QUEDA_H
#define DETECCAO_QUEDA_H

/*******************************************************************************
 * PARAMETROS DE CALIBRACAO
 * =============================================================================
 * Todos os "numeros magicos" da deteccao ficam aqui, juntos e documentados,
 * para o ajuste empirico (quedas simuladas vs. ADLs) ser rapido e rastreavel.
 * Os valores de partida vieram da literatura (Bourke 2007; Bagala 2012; revisao
 * Sensors 2025). Os atuais foram escolhidos pelo replay sobre o SisFall
 * (replay/replay_sisfall.py), em sujeitos separados dos usados no teste. Com os
 * valores de partida, a sensibilidade era de 32%; o sensor do SisFall fica na
 * cintura, entao ainda valem os ensaios na colocacao real.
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
/* Literatura ~1,79 g a 3,52 g; projeto: 3,5 g.                               */
#define LIMIAR_IMPACTO_MG (3500)

/* Imobilidade: desvio (mg) em relacao a 1 g abaixo do qual = "parado".       */
#define TOLERANCIA_PARADO_MG (200)

/* --- Postura (PONTOS DE CALIBRACAO) -------------------------------------- */
/* A alta confianca exige que a postura mude ao menos este angulo em relacao a
 * de antes da queda: no trecho parado, ou no fim da janela (a pessoa terminou
 * deitada, ainda que se mexendo). No replay do SisFall, a postura mudou em media
 * 92 graus nas quedas e 4 graus nas atividades que chegavam a alta confianca;
 * de 30 a 50 graus o resultado e o mesmo, e 45 fica no meio.                 */
#define ANGULO_POSTURA_GRAUS (45)
/* Fim da janela em que a postura deitada tambem confirma a queda.            */
#define POSTURA_FIM_MS (1000)
/* A postura de antes da queda vem das leituras de 1 por segundo: guarda as
 * ultimas 4 e usa as que tem pelo menos 1 s, porque a mais recente pode ja
 * estar no meio da queda. O replay faz a mesma conta.                        */
#define POSTURA_GUARDADAS (4)
#define POSTURA_IDADE_MINIMA_MS (1000)
/* Leituras velhas demais nao valem: so ficam velhas se a leitura parou (sensor
 * em falha), e entao a postura delas pode nao ser mais a da pessoa. Analises
 * seguidas param a leitura por alguns segundos, bem abaixo disto.            */
#define POSTURA_IDADE_MAXIMA_MS (30000)

/* --- Sem movimento prolongado -------------------------------------------- */
/* Detector parado por muito tempo: esquecido fora do corpo, ou a pessoa imovel.
 * Conta enquanto nenhum eixo das leituras de 1 por segundo variar mais que a
 * tolerancia. Parado sobre a mesa, o BMI160 varia poucos mg; preso ao corpo, a
 * respiracao ja passa disso. Sao parametros de prototipo.                    */
#ifdef TESTE_SEM_MOVIMENTO
#define SEM_MOVIMENTO_MS (2UL * 60UL * 1000UL) /* build de teste: 2 min        */
#else
#define SEM_MOVIMENTO_MS (60UL * 60UL * 1000UL) /* 1 h                         */
#endif
#define SEM_MOVIMENTO_TOLERANCIA_MG (20)

/* --- Interrupcao LOW-G do BMI160 (queda-livre) - PONTOS DE CALIBRACAO ------ */
/* low_thres: LSB = 7,81 mg (fixo, independe do range). 70 -> ~547 mg.        */
#define LOWG_THRES (70)
/* low_dur: duracao = (valor + 1) x 2,5 ms. 9 -> 25 ms de queda-livre.        */
#define LOWG_DUR (9)
/* low_mode: 1 = soma dos eixos, 0 = eixo unico. Na soma, o limiar compara
 * |x|+|y|+|z|, e nao a magnitude: 547 mg equivalem a 316-547 mg de magnitude,
 * conforme a orientacao. Nao comparar direto com a faixa da literatura.       */
#define LOWG_MODO (1)

/* --- Interrupcao HIGH-G do BMI160 (segundo gatilho) - PONTOS DE CALIBRACAO - */
/* Em quedas simuladas, o corpo raramente chega perto de zero g: so o low-g
 * deixaria a maioria passar. O high-g so ACORDA a analise; quem confirma a queda
 * continua sendo o algoritmo, e por isso chacoalhar nao vira alarme de alta
 * confianca: falta a imobilidade.                                             */
/* high_thres: a +-8 g, LSB = 31,25 mg, em cada eixo. 96 -> 3 g.              */
#define HIGHG_THRES (96)
/* high_dur: duracao = (valor + 1) x 2,5 ms. 1 -> 5 ms.                       */
#define HIGHG_DUR (1)

/* --- Retencao do alerta --------------------------------------------------- */
/* Periodo do "sinal de vida" (heartbeat) enviado ao gateway pelo BLE.        */
#define HEARTBEAT_MS (60000) /* 60 s */
/* Com alerta aberto, o status e repetido mais vezes: a notificacao BLE nao tem
 * confirmacao da aplicacao, e um envio que falhou (pilha sem buffer, conexao
 * caindo) so seria repetido no heartbeat seguinte, ate 60 s depois.          */
#define HEARTBEAT_ALERTA_MS (5000) /* 5 s */

/* --- Botao de usuario (SW2) ----------------------------------------------- */
/* Aperto curto: cancela o alerta ("estou bem"). Segurar por este tempo: pede
 * socorro, com ou sem queda detectada. Serve a quem cai consciente e nao
 * consegue levantar, ou passa mal sem cair. 3 s evitam o pedido por esbarrao. */
#define SOCORRO_MS (3000)
/* O botao so conta como solto depois de ficar este tempo sem contato: o repique
 * do contato nao pode virar um aperto curto e cancelar um alerta.            */
#define BOTAO_REPIQUE_MS (30)

/*******************************************************************************
 * Funcoes publicas
 ******************************************************************************/

#include <stdbool.h>
#include <stdint.h>

/*******************************************************************************
 * Funcao: deteccao_queda_iniciar_hardware
 * ----------------------------------------------------------------------------
 * Descricao : Configura o botao de usuario como fonte de interrupcao e tenta
 *             iniciar o BMI160 (via I2C), com as interrupcoes LOW-G e HIGH-G.
 *             Se o sensor nao responder, NAO fica presa esperando: marca a falha,
 *             que vai ao gateway e ao LED, e a tarefa tenta de novo a cada
 *             heartbeat. Chamada uma vez, com o I2C e o mutex ja prontos.
 * Parametros: nenhum.
 * Retorno   : nenhum (registra falhas via printf e pelo estado do sistema).
 ******************************************************************************/
void deteccao_queda_iniciar_hardware(void);

/*******************************************************************************
 * Funcao: tarefa_queda
 * ----------------------------------------------------------------------------
 * Descricao : Tarefa FreeRTOS (alta prioridade) da deteccao de quedas. Dorme
 *             ate um evento (impacto, botao, heartbeat ou prova de vida) e reage
 *             a cada um.
 * Parametros: arg - nao utilizado (exigido pela assinatura do FreeRTOS).
 * Retorno   : nao retorna (laco infinito).
 ******************************************************************************/
void tarefa_queda(void *arg);

/* Nivel do alerta pendente (QUEDA_NENHUMA a QUEDA_SOCORRO), para o LED e para a
 * tela do E-INK. So informa: quem decide o alerta e a tarefa de queda. */
uint8_t deteccao_queda_nivel(void);

/* true se o sensor de movimento nao responde, para a tela do E-INK. */
bool deteccao_queda_falha_sensor(void);

#endif /* DETECCAO_QUEDA_H */
