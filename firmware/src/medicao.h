/*******************************************************************************
 * Arquivo    : medicao.h
 * -----------------------------------------------------------------------------
 * Descricao  : Instrumentacao dos experimentos da monografia: latencia ate a
 *              tarefa de queda, jitter da amostragem de 200 Hz, tempo da
 *              notificacao BLE, uso de pilha e log bruto da aceleracao. Existe
 *              para trocar afirmacoes sobre tempo real por numeros medidos.
 *
 * Compilacao : so entra no build de teste. MEDICAO=1 mede; MEDICAO=2 tambem
 *              grava a aceleracao bruta de cada analise. Sem MEDICAO, todas as
 *              macros somem e o firmware final nao muda.
 *
 * Fios       : pulso para o osciloscopio em P9_1. Para o estimulo automatico,
 *              jumper de P9_0 ate P0_4 (SW2).
 ******************************************************************************/

#ifndef MEDICAO_H
#define MEDICAO_H

#include <stdint.h>

#ifndef MEDICAO
#define MEDICAO 0
#endif

#if MEDICAO

void medicao_iniciar(void);
void medicao_isr(void);
void medicao_tarefa_acordou(uint32_t eventos);
void medicao_analise_inicio(void);
void medicao_amostra(int x, int y, int z);
void medicao_ble_inicio(void);
void medicao_ble_fim(void);
void medicao_analise_fim(void);
void medicao_servico_ui(void);

#define MED_INICIAR() medicao_iniciar()
#define MED_ISR() medicao_isr()
#define MED_TAREFA_ACORDOU(e) medicao_tarefa_acordou(e)
#define MED_ANALISE_INICIO() medicao_analise_inicio()
#define MED_AMOSTRA(x, y, z) medicao_amostra((x), (y), (z))
#define MED_BLE_INICIO() medicao_ble_inicio()
#define MED_BLE_FIM() medicao_ble_fim()
#define MED_ANALISE_FIM() medicao_analise_fim()
#define MED_SERVICO_UI() medicao_servico_ui()

#else

#define MED_INICIAR()
#define MED_ISR()
#define MED_TAREFA_ACORDOU(e)
#define MED_ANALISE_INICIO()
#define MED_AMOSTRA(x, y, z)
#define MED_BLE_INICIO()
#define MED_BLE_FIM()
#define MED_ANALISE_FIM()
#define MED_SERVICO_UI()

#endif /* MEDICAO */

#endif /* MEDICAO_H */
