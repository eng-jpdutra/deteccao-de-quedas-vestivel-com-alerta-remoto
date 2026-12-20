/*******************************************************************************
 * Arquivo    : registro_eventos.h
 * -----------------------------------------------------------------------------
 * Descricao  : Interface do registro de eventos: guarda o que aconteceu na placa
 *              (alertas, cancelamentos, falhas do sensor, detector parado,
 *              reinicios) ate o gateway confirmar que recebeu cada um.
 * Por que    : o FallStatus so diz o estado ATUAL. Se o gateway estava fora do
 *              ar quando a pessoa caiu e cancelou no botao, ele reconecta, le
 *              "normal" e nunca fica sabendo da queda. Com o registro, ele recebe
 *              a historia completa, com a idade de cada evento.
 * Onde       : na RAM .noinit, como a caixa-preta: sobrevive ao reinicio pelo
 *              watchdog, que e o que o protege de um travamento. Se perde se a
 *              placa ficar sem energia e, como visto na bancada de 21/11/2026, no
 *              reset pelo botao SW1 e na gravacao do firmware: a numeracao
 *              recomeca do 1. A flash sobreviveria a tudo isso, mas gravar nela
 *              pausa o nucleo do Bluetooth e as interrupcoes da tarefa de queda.
 * Acesso     : so a tarefa de queda chama estas funcoes (e o main, antes do
 *              escalonador): nao ha trava.
 ******************************************************************************/

#ifndef REGISTRO_EVENTOS_H
#define REGISTRO_EVENTOS_H

#include <stdbool.h>
#include <stdint.h>

/* Tipos de evento. O gateway (gateway.py) le os mesmos numeros. */
typedef enum {
	EVENTO_ALERTA = 1,		   /* alerta aberto ou elevado; detalhe = nivel 1 a 3 */
	EVENTO_CANCELADO = 2,	   /* a pessoa cancelou no botao                     */
	EVENTO_SENSOR_FALHOU = 3,  /* o BMI160 parou de responder                    */
	EVENTO_SENSOR_VOLTOU = 4,  /* o BMI160 voltou                                */
	EVENTO_PARADO = 5,		   /* detector parado ha muito tempo                 */
	EVENTO_VOLTOU_A_MEXER = 6, /* o detector voltou a se mexer                   */
	EVENTO_REINICIO = 7		   /* a placa iniciou; detalhe = 1 se foi o watchdog */
} tipo_evento_t;

/* Tamanho de um evento no Bluetooth (caracteristica Eventos), little-endian:
 *   bytes 0-1  numero do evento (cresce sempre; 1 depois de faltar energia)
 *   byte  2    tipo (tipo_evento_t)
 *   byte  3    detalhe
 *   bytes 4-6  idade em segundos no instante do envio (satura em 0xFFFFFF)
 *   byte  7    marcas: bit 0 = idade aproximada (houve reinicio desde o evento) */
#define EVENTO_BYTES (8u)
#define EVENTO_IDADE_APROXIMADA (0x01u)

/*******************************************************************************
 * Funcao: registro_eventos_iniciar
 * ----------------------------------------------------------------------------
 * Descricao : No boot: recupera o registro da RAM .noinit, se ele for valido, ou
 *             comeca um novo (placa recem-ligada), e registra o proprio reinicio.
 * Parametros: por_watchdog - o reinicio foi causado pelo watchdog.
 * Retorno   : nenhum.
 ******************************************************************************/
void registro_eventos_iniciar(bool por_watchdog);

/*******************************************************************************
 * Funcao: registro_eventos_anotar
 * ----------------------------------------------------------------------------
 * Descricao : Guarda um evento com o instante atual. So escreve na RAM (alguns
 *             microssegundos), sem printf: pode ser chamada no meio da analise.
 *             Com o registro cheio, o evento mais antigo ainda nao entregue e
 *             descartado.
 * Parametros: tipo - o que aconteceu; detalhe - complemento (ver tipo_evento_t).
 * Retorno   : nenhum.
 ******************************************************************************/
void registro_eventos_anotar(tipo_evento_t tipo, uint8_t detalhe);

/*******************************************************************************
 * Funcao: registro_eventos_marcar_tempo
 * ----------------------------------------------------------------------------
 * Descricao : Anota o segundo atual na RAM .noinit. Chamada uma vez por segundo:
 *             depois de um reinicio, e dele que se calcula a idade dos eventos
 *             antigos (com a margem do reinicio, por isso "aproximada").
 * Parametros: nenhum.
 * Retorno   : nenhum.
 ******************************************************************************/
void registro_eventos_marcar_tempo(void);

/*******************************************************************************
 * Funcao: registro_eventos_proximo
 * ----------------------------------------------------------------------------
 * Descricao : Monta, no formato do Bluetooth, o evento mais antigo que o gateway
 *             ainda nao confirmou, com a idade calculada agora.
 * Parametros: saida [saida] - EVENTO_BYTES bytes; numero [saida] - o numero dele.
 * Retorno   : true se ha evento a enviar.
 ******************************************************************************/
bool registro_eventos_proximo(uint8_t saida[EVENTO_BYTES], uint16_t *numero);

/*******************************************************************************
 * Funcao: registro_eventos_entregue
 * ----------------------------------------------------------------------------
 * Descricao : O gateway confirmou o evento (confirmacao da indicacao Bluetooth):
 *             ele e os anteriores nao sao mais enviados.
 * Parametros: numero - o numero do evento confirmado.
 * Retorno   : nenhum.
 ******************************************************************************/
void registro_eventos_entregue(uint16_t numero);

/* Quantos eventos esperam a confirmacao do gateway (para o log). */
uint16_t registro_eventos_pendentes(void);

#endif /* REGISTRO_EVENTOS_H */
