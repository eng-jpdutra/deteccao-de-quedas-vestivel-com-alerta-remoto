/*******************************************************************************
 * Arquivo    : ble_servico.h
 * -----------------------------------------------------------------------------
 * Descricao  : Interface da camada de comunicacao BLE (GATT). Concentra toda a
 *              "plumbing" herdada do exemplo LE Find Me da Infineon (pilha
 *              AIROC) mais a caracteristica propria FallStatus.
 *
 * IMPORTANTE : As funcoes internas deste modulo mantem os NOMES ORIGINAIS em
 *              ingles (le_app_*, app_bt_*) porque a pilha e o exemplo esperam
 *              esses simbolos - traduzi-los quebraria a compilacao. Apenas as
 *              funcoes que NOS criamos e expomos (ex.: ble_*) usam portugues.
 ******************************************************************************/

#ifndef BLE_SERVICO_H
#define BLE_SERVICO_H

#include "wiced_bt_dev.h"
#include "wiced_bt_stack.h"

/*******************************************************************************
 * Funcao: ble_inicializar_pilha
 * ----------------------------------------------------------------------------
 * Descricao : Inicializa a pilha Bluetooth (AIROC), registrando o callback de
 *             gerenciamento. Chamada uma vez a partir de main(). A inicializacao
 *             da aplicacao BLE em si ocorre quando a pilha sinaliza que esta
 *             pronta (BTM_ENABLED_EVT).
 * Parametros: nenhum.
 * Retorno   : wiced_result_t - WICED_BT_SUCCESS em caso de sucesso.
 ******************************************************************************/
wiced_result_t ble_inicializar_pilha(void);

/*******************************************************************************
 * Funcao: ble_notificar_fallstatus
 * ----------------------------------------------------------------------------
 * Descricao : Envia o valor do FallStatus (0 = normal, 1 = possivel queda,
 *             2 = alta confianca) por notificacao BLE, se houver conexao ativa
 *             e a notificacao estiver habilitada pelo cliente (gateway).
 * Parametros: status - o valor a notificar (0, 1 ou 2).
 * Retorno   : nenhum.
 ******************************************************************************/
void ble_notificar_fallstatus(uint8_t status);

#endif /* BLE_SERVICO_H */
