/*******************************************************************************
 * Arquivo    : ble_servico.h
 * -----------------------------------------------------------------------------
 * Descricao  : Interface da camada de comunicacao BLE (GATT). Concentra toda a
 *              "plumbing" herdada do exemplo LE Find Me da Infineon (pilha
 *              AIROC) mais as caracteristicas proprias FallStatus e Eventos.
 *
 * Entrega    : com o Bluetooth Configurator marcando as caracteristicas como
 *              "Indicate", cada envio e confirmado pelo gateway, e a placa sabe
 *              o que chegou. Sem isso (configuracao antiga, "Notify"), vale a
 *              notificacao, sem confirmacao, como antes. A escolha e pelo que o
 *              gateway assinou (CCCD), em tempo de execucao.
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
#include <stdbool.h>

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
 * Descricao : Atualiza o FallStatus (ver comum.h) e o envia, se houver conexao
 *             e o gateway tiver assinado: por indicacao, se ele assinou assim,
 *             ou por notificacao. Com outra indicacao ainda sem confirmacao, o
 *             valor fica pendente e sai na confirmacao (so cabe uma por vez).
 *             So a tarefa de queda chama.
 * Parametros: status - o byte do FallStatus.
 * Retorno   : nenhum.
 ******************************************************************************/
void ble_notificar_fallstatus(uint8_t status);

/*******************************************************************************
 * Funcao: ble_bombear
 * ----------------------------------------------------------------------------
 * Descricao : Trata as confirmacoes que chegaram e envia o que esta esperando:
 *             primeiro um FallStatus pendente, depois o evento mais antigo do
 *             registro (registro_eventos.h). Desiste de uma indicacao sem
 *             confirmacao depois de INDICACAO_PRAZO_MS. So a tarefa de queda
 *             chama, ao fim de cada despertar: o envio BLE sai so dela.
 * Parametros: nenhum.
 * Retorno   : nenhum.
 ******************************************************************************/
void ble_bombear(void);

/*******************************************************************************
 * Funcao: ble_anuncio_parado
 * ----------------------------------------------------------------------------
 * Descricao : Informa se o anuncio BLE expirou sem nenhuma conexao.
 * Parametros: nenhum.
 * Retorno   : true se e preciso voltar a anunciar.
 ******************************************************************************/
bool ble_anuncio_parado(void);

/*******************************************************************************
 * Funcao: ble_reiniciar_anuncio
 * ----------------------------------------------------------------------------
 * Descricao : Volta a anunciar. Chamada pela tarefa de queda, dona do BLE.
 * Parametros: nenhum.
 * Retorno   : nenhum.
 ******************************************************************************/
void ble_reiniciar_anuncio(void);

#endif /* BLE_SERVICO_H */
