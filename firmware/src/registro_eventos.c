/*******************************************************************************
 * Arquivo    : registro_eventos.c
 * -----------------------------------------------------------------------------
 * Descricao  : Registro de eventos da placa, na RAM .noinit, ate o gateway
 *              confirmar cada um (ver registro_eventos.h). E um anel de
 *              REGISTRO_CAPACIDADE eventos: os confirmados saem pela frente, e,
 *              cheio, o mais antigo da lugar ao novo.
 *
 * Relogio    : a idade de cada evento vem de um contador de segundos que segue
 *              entre reinicios: no boot, ele parte do ultimo segundo anotado
 *              antes do reinicio mais a margem do proprio reinicio (os 6 s do
 *              watchdog e o boot). Por isso a idade de um evento anterior a um
 *              reinicio e "aproximada", com erro de alguns segundos.
 ******************************************************************************/

#include "registro_eventos.h"

#include "cy_utils.h"
#include <FreeRTOS.h>
#include <string.h>
#include <task.h>

#define REGISTRO_MAGICA (0x52455631UL) /* "REV1": o registro e valido          */
#define REGISTRO_CAPACIDADE (32u)
#define MARGEM_REINICIO_S (7u) /* 6 s do watchdog mais o boot                */
#define IDADE_MAXIMA_S (0xFFFFFFu)

typedef struct {
	uint16_t numero;
	uint8_t tipo;
	uint8_t detalhe;
	uint32_t segundo; /* no contador que segue entre reinicios              */
	uint16_t boot;	  /* em qual boot aconteceu                             */
} evento_t;

typedef struct {
	uint32_t magica;
	uint32_t ultimo_segundo; /* ultimo segundo anotado (marcar_tempo)        */
	uint16_t proximo_numero;
	uint16_t boot;	 /* conta os boots desde que a placa foi ligada          */
	uint16_t inicio; /* indice do evento mais antigo                          */
	uint16_t total;	 /* eventos guardados, ainda nao confirmados             */
	evento_t eventos[REGISTRO_CAPACIDADE];
} registro_t;

CY_NOINIT static registro_t registro;
static uint32_t base_segundos = 0; /* segundo do registro no tick 0 deste boot */

/*******************************************************************************
 * Funcao: segundo_atual
 * ----------------------------------------------------------------------------
 * Descricao : Segundo atual no contador do registro: a base deste boot mais o
 *             tempo desde o boot.
 * Parametros: nenhum.
 * Retorno   : o segundo atual.
 ******************************************************************************/
static uint32_t segundo_atual(void) {
	return base_segundos +
		   (uint32_t)((uint64_t)xTaskGetTickCount() * portTICK_PERIOD_MS / 1000u);
}

/*******************************************************************************
 * Funcao: depois_de
 * ----------------------------------------------------------------------------
 * Descricao : Compara numeros de evento que podem dar a volta em 65535 (a conta
 *             do numero de serie): a vem depois de b?
 * Parametros: a, b - numeros de evento.
 * Retorno   : true se a e mais novo que b.
 ******************************************************************************/
static bool depois_de(uint16_t a, uint16_t b) {
	return (int16_t)(a - b) > 0;
}

void registro_eventos_iniciar(bool por_watchdog) {
	bool valido = (REGISTRO_MAGICA == registro.magica) &&
				  (registro.total <= REGISTRO_CAPACIDADE) &&
				  (registro.inicio < REGISTRO_CAPACIDADE) &&
				  (0u != registro.proximo_numero);
	if (valido) {
		registro.boot++;
		base_segundos = registro.ultimo_segundo + MARGEM_REINICIO_S;
	} else {
		/* Placa recem-ligada: a RAM tem lixo. Comeca do zero. */
		memset(&registro, 0, sizeof(registro));
		registro.magica = REGISTRO_MAGICA;
		registro.proximo_numero = 1u;
		base_segundos = 0u;
	}
	registro.ultimo_segundo = base_segundos;
	registro_eventos_anotar(EVENTO_REINICIO, por_watchdog ? 1u : 0u);
}

void registro_eventos_anotar(tipo_evento_t tipo, uint8_t detalhe) {
	if (REGISTRO_CAPACIDADE == registro.total) {
		/* Cheio: o mais antigo da lugar ao novo. */
		registro.inicio = (uint16_t)((registro.inicio + 1u) % REGISTRO_CAPACIDADE);
		registro.total--;
	}
	evento_t *e =
		&registro.eventos[(registro.inicio + registro.total) % REGISTRO_CAPACIDADE];
	e->numero = registro.proximo_numero;
	e->tipo = (uint8_t)tipo;
	e->detalhe = detalhe;
	e->segundo = segundo_atual();
	e->boot = registro.boot;
	registro.total++;
	registro.proximo_numero++;
	if (0u == registro.proximo_numero) /* o 0 nao e usado */
		registro.proximo_numero = 1u;
}

void registro_eventos_marcar_tempo(void) { registro.ultimo_segundo = segundo_atual(); }

bool registro_eventos_proximo(uint8_t saida[EVENTO_BYTES], uint16_t *numero) {
	if (0u == registro.total)
		return false;
	const evento_t *e = &registro.eventos[registro.inicio];
	uint32_t agora = segundo_atual();
	uint32_t idade = (agora > e->segundo) ? (agora - e->segundo) : 0u;
	if (idade > IDADE_MAXIMA_S)
		idade = IDADE_MAXIMA_S;

	saida[0] = (uint8_t)(e->numero & 0xFFu);
	saida[1] = (uint8_t)(e->numero >> 8);
	saida[2] = e->tipo;
	saida[3] = e->detalhe;
	saida[4] = (uint8_t)(idade & 0xFFu);
	saida[5] = (uint8_t)((idade >> 8) & 0xFFu);
	saida[6] = (uint8_t)((idade >> 16) & 0xFFu);
	saida[7] = (e->boot != registro.boot) ? EVENTO_IDADE_APROXIMADA : 0u;
	*numero = e->numero;
	return true;
}

void registro_eventos_entregue(uint16_t numero) {
	while (registro.total > 0u &&
		   !depois_de(registro.eventos[registro.inicio].numero, numero)) {
		registro.inicio = (uint16_t)((registro.inicio + 1u) % REGISTRO_CAPACIDADE);
		registro.total--;
	}
}

uint16_t registro_eventos_pendentes(void) { return registro.total; }
