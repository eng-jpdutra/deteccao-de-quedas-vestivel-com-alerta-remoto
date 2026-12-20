/*******************************************************************************
 * Arquivo    : vitais.h
 * -----------------------------------------------------------------------------
 * Descricao  : Interface do modulo de sinais vitais (batimento e oximetria).
 *
 * STATUS     : FORA DO ESCOPO ENTREGAVEL - mantido como TRABALHO FUTURO.
 *              A arquitetura (tarefa reativa, notificacao BLE, uso do mutex de
 *              I2C, gatilho por evento) esta pronta e validada com um "sensor
 *              falso"; para ativar de verdade, basta implementar a leitura real
 *              do MAX30102 dentro de medir_vitais_fake() e religar o gatilho.
 *
 * Observacao : a caracteristica BLE "Vitals" (2 bytes: batimento, SpO2) segue
 *              existindo no GATT; a tarefa fica criada mas OCIOSA (o gatilho
 *              automatico de teste foi desligado para nao poluir o log).
 ******************************************************************************/

#ifndef VITAIS_H
#define VITAIS_H

/*******************************************************************************
 * Funcao: tarefa_vitais
 * ----------------------------------------------------------------------------
 * Descricao : Tarefa FreeRTOS (prioridade media) que, ao ser acordada por
 *             EVT_MEDIR_VITAIS, realiza uma medicao sob demanda e a notifica
 *             pela caracteristica BLE "Vitals". Hoje usa um sensor simulado.
 * Parametros: arg - nao utilizado.
 * Retorno   : nao retorna (laco infinito).
 ******************************************************************************/
void tarefa_vitais(void *arg);

#endif /* VITAIS_H */
