/*******************************************************************************
 * Arquivo    : ponte_replay.c
 * -----------------------------------------------------------------------------
 * Descricao  : Ponte entre o Python e o nucleo do firmware. Percorre um bloco de
 *              amostras chamando nucleo_queda_amostra(), o mesmo codigo que roda
 *              na placa. So existe para evitar uma chamada do Python por amostra,
 *              que tornaria lenta a varredura de limiares.
 ******************************************************************************/

#include "../firmware/src/nucleo_queda.h"

#include <stdint.h>

#ifdef _WIN32
#define EXPORTA __declspec(dllexport)
#else
#define EXPORTA
#endif

/*******************************************************************************
 * Funcao: analisar_bloco
 * ----------------------------------------------------------------------------
 * Descricao : Executa uma analise completa a partir da primeira amostra do bloco,
 *             como faz analisar_queda() na placa apos o gatilho de queda-livre.
 * Parametros: xyz - amostras cruas intercaladas (x, y, z); n - numero de amostras;
 *             limiar_mg, tolerancia_mg, amostras_parado, amostras_janela,
 *             lsb_por_g, angulo_minimo e amostras_postura_fim - parametros do
 *             algoritmo; referencia -
 *             postura de antes da queda (3 valores em LSB; zeros = sem
 *             referencia); consumidas - amostras usadas; pico_mg - maior pico
 *             visto; angulo - mudanca de postura medida (-1 = desconhecida).
 * Retorno   : nivel da analise (0, 1 ou 2).
 ******************************************************************************/
EXPORTA int analisar_bloco(const int16_t *xyz, int n, int limiar_mg,
						   int tolerancia_mg, int amostras_parado,
						   int amostras_janela, int lsb_por_g, int angulo_minimo,
						   int amostras_postura_fim, const float *referencia, int *consumidas,
						   int *pico_mg, int *angulo) {
	const nucleo_queda_params_t p = {limiar_mg,		  tolerancia_mg,
									 amostras_parado, amostras_janela,
									 lsb_por_g,		  angulo_minimo,
									 amostras_postura_fim};
	nucleo_queda_t nucleo;
	int i = 0;
	nucleo_queda_iniciar(&nucleo);
	nucleo_queda_referencia(&nucleo, referencia[0], referencia[1], referencia[2]);

	while (i < n && !nucleo_queda_fim_da_janela(&nucleo, &p)) {
		nucleo_evento_t e = nucleo_queda_amostra(
			&nucleo, &p, xyz[3 * i], xyz[3 * i + 1], xyz[3 * i + 2]);
		i++;
		if (e == NUCLEO_IMOBILIDADE_OK)
			break;
	}
	*consumidas = i;
	*pico_mg = nucleo_queda_pico_mg(&nucleo);
	*angulo = nucleo_queda_angulo_graus(&nucleo);
	return nucleo_queda_nivel(&nucleo);
}
