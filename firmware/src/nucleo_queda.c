/*******************************************************************************
 * Arquivo    : nucleo_queda.c
 * -----------------------------------------------------------------------------
 * Descricao  : Nucleo de decisao da deteccao de quedas, sem dependencia de
 *              hardware. Na placa e chamado por analisar_queda(); no computador,
 *              pelo replay sobre bases publicas (replay/replay_sisfall.py).
 *
 * Postura    : o impacto seguido de imobilidade tambem aparece quando a pessoa
 *              senta com forca, pula ou larga o corpo na cadeira, e para em pe ou
 *              sentada. Numa queda, ela termina deitada: a gravidade muda de eixo.
 *              Por isso, quando ha a postura de antes da queda, a alta confianca
 *              exige que o trecho parado esteja num angulo minimo dela. O angulo
 *              e relativo, e nao contra um eixo fixo, para nao depender de como o
 *              detector esta preso ao corpo. Pelo mesmo motivo, quem termina a
 *              janela deitado depois de um impacto, ainda que se mexendo no chao,
 *              tambem conta como alta confianca. No replay do SisFall, nenhuma
 *              atividade do dia a dia terminou a janela deitada.
 ******************************************************************************/

#include "nucleo_queda.h"

#include <math.h>
#include <string.h>

void nucleo_queda_iniciar(nucleo_queda_t *n) {
	memset(n, 0, sizeof(*n));
	n->angulo_graus = NUCLEO_ANGULO_DESCONHECIDO;
}

void nucleo_queda_referencia(nucleo_queda_t *n, float x, float y, float z) {
	n->referencia[0] = x;
	n->referencia[1] = y;
	n->referencia[2] = z;
	n->tem_referencia = (x != 0.0f || y != 0.0f || z != 0.0f);
}

int nucleo_queda_angulo_entre(const float a[3], const float b[3]) {
	float produto = a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
	float modulos = sqrtf(a[0] * a[0] + a[1] * a[1] + a[2] * a[2]) *
					sqrtf(b[0] * b[0] + b[1] * b[1] + b[2] * b[2]);
	if (modulos <= 0.0f)
		return NUCLEO_ANGULO_DESCONHECIDO;
	float cosseno = produto / modulos;
	if (cosseno > 1.0f)
		cosseno = 1.0f;
	if (cosseno < -1.0f)
		cosseno = -1.0f;
	return (int)(acosf(cosseno) * 57.29578f + 0.5f);
}

/*******************************************************************************
 * Funcao: conferir_postura
 * ----------------------------------------------------------------------------
 * Descricao : Chamada quando um trecho parado completa a duracao exigida. Mede o
 *             angulo entre a postura de antes da queda e a media do trecho parado
 *             e diz se ele basta para a alta confianca. Sem referencia, ou com o
 *             criterio desligado, vale so a imobilidade, como antes.
 * Parametros: n - estado; p - parametros.
 * Retorno   : true se a imobilidade confirma a queda.
 ******************************************************************************/
static bool conferir_postura(nucleo_queda_t *n, const nucleo_queda_params_t *p) {
	if (n->tem_referencia) {
		const float media[3] = {(float)n->soma_parado[0], (float)n->soma_parado[1],
								(float)n->soma_parado[2]};
		n->angulo_graus = nucleo_queda_angulo_entre(n->referencia, media);
	}
	if (p->angulo_minimo_graus <= 0 || !n->tem_referencia ||
		n->angulo_graus == NUCLEO_ANGULO_DESCONHECIDO)
		return true;
	return n->angulo_graus >= p->angulo_minimo_graus;
}

nucleo_evento_t nucleo_queda_amostra(nucleo_queda_t *n,
									 const nucleo_queda_params_t *p, int x,
									 int y, int z) {
	nucleo_evento_t evento = NUCLEO_CONTINUA;
	n->amostras++;

	/* Magnitude do vetor de aceleracao, convertida para mili-g. */
	float mag = sqrtf((float)x * x + (float)y * y + (float)z * z);
	int mag_mg = (int)(mag * 1000.0f / p->lsb_por_g);
	if (mag_mg > n->pico_mg)
		n->pico_mg = mag_mg;

	/* Desvio em relacao a 1 g (repouso) - usado para a imobilidade. */
	int desvio = mag_mg - 1000;
	if (desvio < 0)
		desvio = -desvio;

	/* Fase 2: impacto - detectado na borda de subida acima do limiar. */
	if (mag_mg > p->limiar_impacto_mg) {
		if (!n->acima) {
			n->acima = true;
			if (!n->impacto) {
				n->impacto = true;
				evento = NUCLEO_NOVO_IMPACTO;
			}
		}
	} else {
		n->acima = false;
	}

	/* Fim da janela: soma as ultimas amostras e, no fim, confere se a pessoa
	 * terminou deitada. So depois de um impacto, que e o que confirma a queda. */
	if (n->amostras > p->amostras_janela - p->amostras_postura_fim) {
		n->soma_fim[0] += x;
		n->soma_fim[1] += y;
		n->soma_fim[2] += z;
	}
	if (n->amostras == p->amostras_janela && n->impacto && !n->imobilidade &&
		n->tem_referencia && p->angulo_minimo_graus > 0 &&
		p->amostras_postura_fim > 0) {
		const float media[3] = {(float)n->soma_fim[0], (float)n->soma_fim[1],
								(float)n->soma_fim[2]};
		int angulo = nucleo_queda_angulo_entre(n->referencia, media);
		if (angulo != NUCLEO_ANGULO_DESCONHECIDO) {
			n->angulo_graus = angulo;
			n->deitado_no_fim = (angulo >= p->angulo_minimo_graus);
		}
	}

	/* Fase 3: apos o impacto, conta amostras seguidas "paradas" e soma a
	 * aceleracao delas, que em repouso e so a gravidade: a postura. */
	if (n->impacto && !n->imobilidade) {
		if (desvio < p->tolerancia_parado_mg) {
			n->parado++;
			n->soma_parado[0] += x;
			n->soma_parado[1] += y;
			n->soma_parado[2] += z;
		} else {
			n->parado = 0;
			memset(n->soma_parado, 0, sizeof(n->soma_parado));
		}

		/* A postura e conferida uma vez por trecho parado: se nao mudou, a pessoa
		 * pode ainda se deitar depois, e um novo trecho e conferido de novo. */
		if (n->parado == p->amostras_parado) {
			if (conferir_postura(n, p)) {
				n->imobilidade = true;
				evento = NUCLEO_IMOBILIDADE_OK;
			} else {
				n->parado_em_pe = true;
			}
		}
	}
	return evento;
}

bool nucleo_queda_fim_da_janela(const nucleo_queda_t *n,
								const nucleo_queda_params_t *p) {
	return n->amostras >= p->amostras_janela;
}

int nucleo_queda_nivel(const nucleo_queda_t *n) {
	if (n->imobilidade || n->deitado_no_fim)
		return NUCLEO_NIVEL_ALTA;
	return n->impacto ? NUCLEO_NIVEL_POSSIVEL : NUCLEO_NIVEL_NENHUM;
}

int nucleo_queda_pico_mg(const nucleo_queda_t *n) { return n->pico_mg; }

int nucleo_queda_angulo_graus(const nucleo_queda_t *n) {
	return n->angulo_graus;
}
