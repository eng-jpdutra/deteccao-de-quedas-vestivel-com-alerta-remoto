/*******************************************************************************
 * Arquivo    : ui_saude.h
 * -----------------------------------------------------------------------------
 * Descricao  : Interface da camada de UI/saude - a tarefa de BAIXA prioridade
 *              que reflete o estado do sistema no LED RGB e emite o "sinal de
 *              vida" (heartbeat) periodico. E a tarefa naturalmente PERIODICA
 *              do sistema (roda a cada ~100 ms), em contraste com a tarefa
 *              reativa de queda.
 *
 * Observacao : o alerta VERMELHO de queda e disparado imediatamente pela tarefa
 *              de queda (alta prioridade); esta tarefa apenas REFLETE o estado
 *              ja definido.
 ******************************************************************************/

#ifndef UI_SAUDE_H
#define UI_SAUDE_H

/* Periodo de atualizacao da tarefa de UI (varredura do estado -> LED). */
#define UI_SAUDE_PERIODO_MS (100)

/* Em repouso, o LED pisca por um ciclo a cada periodo, para economizar energia.
 * Com 0, volta a ficar aceso direto (util para comparar o consumo). */
#define UI_PISCA_EM_REPOUSO (1)
#define UI_PISCA_PERIODO_MS (2000)

/* Watchdog: reinicia a placa se esta tarefa, a de menor prioridade, ficar mais
 * que isto sem rodar. 6000 ms e o maximo do PSoC 6; o relogio dele (ILO) varia
 * cerca de 30%, entao o reset pode vir ja em ~4,2 s. A maior pausa legitima e a
 * impressao de uma analise no build MEDICAO=2, de cerca de 3 s. Para depurar
 * com breakpoints, compile com SEM_WATCHDOG (firmware.ps1 -SemWatchdog). */
#define WATCHDOG_MS (6000)

/* Prova de vida da tarefa de queda. A UI pede um despertar a cada
 * PROVA_DE_VIDA_MS; se a tarefa de queda passar QUEDA_MUDA_MS sem acordar, a UI
 * para de alimentar o watchdog. O limite fica bem acima da maior pausa legitima
 * dela, uma analise de 4 s: duas analises seguidas ainda acordam entre si. */
#define PROVA_DE_VIDA_MS (1000)
#define QUEDA_MUDA_MS (10000)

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
