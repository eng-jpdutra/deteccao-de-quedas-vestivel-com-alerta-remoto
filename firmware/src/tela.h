/*******************************************************************************
 * Arquivo    : tela.h
 * -----------------------------------------------------------------------------
 * Descricao  : Interface da tela de status no E-INK do shield CY8CKIT-028-EPD.
 *              A tela mostra, em texto, o que o LED so sugere: se ha alerta
 *              aberto, se um cuidador ja viu ("ajuda a caminho") e se a placa
 *              esta conectada ao gateway.
 *
 * Build      : so existe com TELA definido (make TELA=1, ou firmware.ps1 -Tela).
 *              Sem isso, o firmware fica identico ao medido no consumo.
 *
 * Papel RTOS : tarefa de prioridade 1, a mesma da UI. Uma atualizacao completa
 *              do E-INK bloqueia a tarefa por 1 a 2 s; como a tarefa de queda
 *              tem prioridade 3, ela preempta a tela a qualquer momento. Medir
 *              isso (E1/E2 com a tela atualizando) e o experimento que justifica
 *              a tela na monografia.
 ******************************************************************************/

#ifndef TELA_H
#define TELA_H

/* Intervalo entre as leituras do estado do sistema. */
#define TELA_PERIODO_MS (500)

/* Uma mudanca SO de conexao espera este tempo antes de redesenhar: a placa
 * costuma reconectar em poucos segundos (gateway reaberto), e cada atualizacao
 * completa do E-INK pisca a tela e gasta energia. Alertas redesenham na hora. */
#define TELA_ESPERA_CONEXAO_MS (10000)

/*******************************************************************************
 * Funcao: tarefa_tela
 * ----------------------------------------------------------------------------
 * Descricao : Inicia o E-INK e o emWin e redesenha a tela quando o estado muda.
 *             Se o display nao responder, avisa no terminal e encerra a tarefa,
 *             sem afetar a deteccao.
 * Parametros: arg - nao utilizado.
 * Retorno   : nao retorna (laco infinito), salvo na falha do display.
 ******************************************************************************/
void tarefa_tela(void *arg);

#endif /* TELA_H */
