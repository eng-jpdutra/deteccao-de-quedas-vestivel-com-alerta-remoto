/*******************************************************************************
 * Arquivo    : nucleo_queda.h
 * -----------------------------------------------------------------------------
 * Descricao  : Interface do nucleo de decisao da deteccao de quedas: recebe uma
 *              amostra do acelerometro por vez e decide impacto, imobilidade e a
 *              mudanca de postura. Nao depende de hardware nem do FreeRTOS. Existe
 *              para que o MESMO codigo rode na placa e no computador, sobre bases
 *              publicas, de modo que os resultados da monografia venham do codigo
 *              do firmware.
 ******************************************************************************/

#ifndef NUCLEO_QUEDA_H
#define NUCLEO_QUEDA_H

#include <stdbool.h>
#include <stdint.h>

/* Niveis de resultado; os valores coincidem com QUEDA_* de comum.h. */
#define NUCLEO_NIVEL_NENHUM (0)
#define NUCLEO_NIVEL_POSSIVEL (1)
#define NUCLEO_NIVEL_ALTA (2)

/* Angulo desconhecido: sem referencia de antes da queda, ou sem trecho parado. */
#define NUCLEO_ANGULO_DESCONHECIDO (-1)

/* Parametros do algoritmo. Na placa vem de deteccao_queda.h. */
typedef struct {
	int limiar_impacto_mg;	  /* magnitude acima da qual ha impacto        */
	int tolerancia_parado_mg; /* desvio de 1 g abaixo do qual = "parado"   */
	int amostras_parado;	  /* amostras seguidas paradas exigidas        */
	int amostras_janela;	  /* total de amostras da analise              */
	int lsb_por_g;			  /* escala do acelerometro                    */
	int angulo_minimo_graus;  /* mudanca de postura exigida para a alta
								 confianca; 0 desliga o criterio          */
	int amostras_postura_fim; /* fim da janela em que a postura deitada
								 tambem confirma a queda                  */
} nucleo_queda_params_t;

/* Estado de uma analise em curso. */
typedef struct {
	bool impacto;
	bool acima;
	bool imobilidade;
	bool parado_em_pe;	 /* ficou parado sem mudar de postura             */
	int parado;
	int pico_mg;
	int amostras;
	bool tem_referencia; /* ha a postura de antes da queda                */
	float referencia[3]; /* gravidade antes da queda, em LSB              */
	int32_t soma_parado[3]; /* soma das amostras do trecho parado atual    */
	int32_t soma_fim[3]; /* soma das amostras do fim da janela            */
	bool deitado_no_fim; /* terminou a janela com a postura mudada        */
	int angulo_graus;	 /* mudanca de postura medida, ou DESCONHECIDO    */
} nucleo_queda_t;

/* O que a amostra recem-processada revelou. */
typedef enum {
	NUCLEO_CONTINUA,		/* nada novo                                */
	NUCLEO_NOVO_IMPACTO,	/* primeiro impacto desta analise           */
	NUCLEO_IMOBILIDADE_OK	/* impacto seguido da imobilidade exigida   */
} nucleo_evento_t;

/*******************************************************************************
 * Funcao: nucleo_queda_iniciar
 * ----------------------------------------------------------------------------
 * Descricao : Zera o estado para uma nova analise, apos o gatilho de queda-livre.
 * Parametros: n - estado a zerar.
 * Retorno   : nenhum.
 ******************************************************************************/
void nucleo_queda_iniciar(nucleo_queda_t *n);

/*******************************************************************************
 * Funcao: nucleo_queda_referencia
 * ----------------------------------------------------------------------------
 * Descricao : Informa a postura de antes da queda: a media de leituras feitas
 *             pouco antes do gatilho. Sem ela, a mudanca de postura nao e
 *             conferida e vale so a imobilidade, como antes. Chamar logo depois
 *             de nucleo_queda_iniciar.
 * Parametros: n - estado; x, y, z - aceleracao media em LSB.
 * Retorno   : nenhum.
 ******************************************************************************/
void nucleo_queda_referencia(nucleo_queda_t *n, float x, float y, float z);

/*******************************************************************************
 * Funcao: nucleo_queda_amostra
 * ----------------------------------------------------------------------------
 * Descricao : Processa uma amostra: fase 2 (impacto) e fase 3 (imobilidade e
 *             mudanca de postura).
 * Parametros: n - estado; p - parametros; x, y, z - aceleracao crua em LSB.
 * Retorno   : o evento revelado por esta amostra.
 ******************************************************************************/
nucleo_evento_t nucleo_queda_amostra(nucleo_queda_t *n,
									 const nucleo_queda_params_t *p, int x,
									 int y, int z);

/*******************************************************************************
 * Funcao: nucleo_queda_fim_da_janela
 * ----------------------------------------------------------------------------
 * Descricao : Indica se a analise ja consumiu todas as amostras da janela.
 * Parametros: n - estado; p - parametros.
 * Retorno   : true se a janela acabou.
 ******************************************************************************/
bool nucleo_queda_fim_da_janela(const nucleo_queda_t *n,
								const nucleo_queda_params_t *p);

/*******************************************************************************
 * Funcao: nucleo_queda_nivel
 * ----------------------------------------------------------------------------
 * Descricao : Traduz o estado no nivel de confianca ("Caminho B": o impacto
 *             confirma a queda; a imobilidade com mudanca de postura, ou a
 *             postura mudada no fim da janela, so eleva a confianca).
 * Parametros: n - estado.
 * Retorno   : NUCLEO_NIVEL_NENHUM, NUCLEO_NIVEL_POSSIVEL ou NUCLEO_NIVEL_ALTA.
 ******************************************************************************/
int nucleo_queda_nivel(const nucleo_queda_t *n);

/*******************************************************************************
 * Funcao: nucleo_queda_pico_mg
 * ----------------------------------------------------------------------------
 * Descricao : Devolve o maior pico visto na analise. Base da calibracao.
 * Parametros: n - estado.
 * Retorno   : pico em mili-g.
 ******************************************************************************/
int nucleo_queda_pico_mg(const nucleo_queda_t *n);

/*******************************************************************************
 * Funcao: nucleo_queda_angulo_graus
 * ----------------------------------------------------------------------------
 * Descricao : Devolve a ultima mudanca de postura medida (num trecho parado
 *             depois do impacto, ou no fim da janela), para o diagnostico e a
 *             calibracao.
 * Parametros: n - estado.
 * Retorno   : angulo em graus (0 a 180) ou NUCLEO_ANGULO_DESCONHECIDO.
 ******************************************************************************/
int nucleo_queda_angulo_graus(const nucleo_queda_t *n);

/*******************************************************************************
 * Funcao: nucleo_queda_angulo_entre
 * ----------------------------------------------------------------------------
 * Descricao : Angulo entre dois vetores de aceleracao. Publica para a tarefa de
 *             queda e o replay usarem a mesma conta.
 * Parametros: a, b - vetores (qualquer escala, a mesma nos dois).
 * Retorno   : angulo em graus (0 a 180), ou NUCLEO_ANGULO_DESCONHECIDO se um dos
 *             vetores for nulo.
 ******************************************************************************/
int nucleo_queda_angulo_entre(const float a[3], const float b[3]);

#endif /* NUCLEO_QUEDA_H */
