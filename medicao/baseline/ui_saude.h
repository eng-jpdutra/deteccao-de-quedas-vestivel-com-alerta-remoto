/*******************************************************************************
 * Arquivo    : ui_saude.h
 * -----------------------------------------------------------------------------
 * Descricao  : Interface da camada de UI/saude - a tarefa de BAIXA prioridade
 *              que reflete o estado do sistema no LED RGB e emite o "sinal de
 *              vida" (heartbeat) periodico. E a tarefa naturalmente PERIODICA
 *              do sistema (roda a cada ~100 ms), em contraste com as tarefas
 *              reativas (queda e vitais).
 *
 * Observacao : o alerta VERMELHO de queda e disparado imediatamente pela tarefa
 *              de queda (alta prioridade); esta tarefa apenas REFLETE o estado
 *              ja definido. O gatilho automatico de vitais (teste) foi
 *              DESLIGADO aqui, pois os vitais sao trabalho futuro.
 ******************************************************************************/

#ifndef UI_SAUDE_H
#define UI_SAUDE_H

/* Periodo de atualizacao da tarefa de UI (varredura do estado -> LED). */
#define UI_SAUDE_PERIODO_MS (100)

/*******************************************************************************
 * Funcao: tarefa_ui_saude
 * ----------------------------------------------------------------------------
 * Descricao : Tarefa FreeRTOS (baixa prioridade). A cada ~100 ms le o estado
 *             do sistema e pinta o LED RGB; a cada 60 s cutuca a tarefa de
 *             queda para o envio do heartbeat BLE. Aqui tambem entrarao, no
 *             futuro, as checagens de saude (sensor, bateria) e as telas do
 *             E-INK.
 * Parametros: arg - nao utilizado.
 * Retorno   : nao retorna (laco infinito).
 ******************************************************************************/
void tarefa_ui_saude(void *arg);

#endif /* UI_SAUDE_H */
