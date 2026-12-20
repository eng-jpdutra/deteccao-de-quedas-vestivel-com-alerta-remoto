/*******************************************************************************
 * Arquivo    : tela.c
 * -----------------------------------------------------------------------------
 * Descricao  : Tela de status no E-INK (ver tela.h). A tarefa le o estado que os
 *              outros modulos ja mantem (nivel do alerta, conexao BLE e "ajuda a
 *              caminho") e redesenha a tela so quando ele muda. Nao decide nada:
 *              a tela apenas mostra, e o alerta continua sendo encerrado so pelo
 *              botao.
 *
 * Desenho    : emWin (SEGGER, distribuido pela Infineon) na versao com sistema
 *              operacional (EMWIN_OSNTS), que usa o relogio do FreeRTOS. A versao
 *              sem SO manteria um timer interrompendo a cada 1 ms, o que tiraria
 *              o sistema do Deep Sleep o tempo todo.
 *
 * Energia    : cada atualizacao liga o display e o desliga no fim (power_cycle);
 *              o E-INK mantem a imagem sem energia. Durante a atualizacao, o
 *              driver impede o Deep Sleep.
 ******************************************************************************/

#include "tela.h"

#ifdef TELA

#include <stdio.h>
#include <string.h>

#include "GUI.h"
#include "LCDConf.h"
#include "comum.h"
#include "cybsp.h"
#include "cyhal.h"
#include "deteccao_queda.h"
#include "mtb_e2271cs021.h"

/* Acentos em UTF-8, como escapes, para o fonte continuar em ASCII: o Eclipse
 * pode abrir o arquivo em outra codificacao e estragar os acentos ao salvar.
 * Ficam em literais separados para o escape nao "comer" a letra seguinte. */
#define A_AGUDO "\xC3\xA1"
#define A_TIL "\xC3\xA3"
#define E_AGUDO "\xC3\xA9"
#define I_AGUDO_MAIUSC "\xC3\x8D"
#define C_CEDILHA "\xC3\xA7"
#define O_AGUDO "\xC3\xB3"

/* Regioes da tela (264 x 176 pixels). */
#define MARGEM (6)
#define FAIXA_TITULO_Y1 (55)
#define CORPO_Y0 (62)
#define CORPO_Y1 (122)
#define RODAPE_Y0 (128)

/* Pinos do shield CY8CKIT-028-EPD no CY8CKIT-062-BLE, como no README do driver.
 * Nenhum colide com o I2C do BMI160 (P6_0/P6_1) nem com o INT1 (P13_1). */
static const mtb_e2271cs021_pins_t pinos_tela = {
	.spi_mosi = CYBSP_D11,
	.spi_miso = CYBSP_D12,
	.spi_sclk = CYBSP_D13,
	.spi_cs = CYBSP_D10,
	.reset = CYBSP_D2,
	.busy = CYBSP_D3,
	.discharge = CYBSP_D5,
	.enable = CYBSP_D4,
	.border = CYBSP_D6,
	.io_enable = CYBSP_D7,
};

/* O que a tela mostra. Duas leituras iguais nao redesenham. */
typedef struct {
	uint8_t nivel;	 /* QUEDA_NENHUMA a QUEDA_SOCORRO                        */
	bool conectado;	 /* ha conexao BLE com o gateway                        */
	bool ajuda;		 /* um cuidador tocou em "Estou ciente"                 */
	bool falha;		 /* o sensor de movimento nao responde                  */
} estado_tela_t;

static cyhal_spi_t spi_tela;
static uint8_t quadro_anterior[PV_EINK_IMAGE_SIZE]; /* o driver compara os dois */

#ifndef ROTULO_CONSUMO /* o build das fotos do consumo nao acompanha o estado */
/*******************************************************************************
 * Funcao: ler_estado
 * ----------------------------------------------------------------------------
 * Descricao : Copia o estado atual do sistema. Cada campo e uma leitura atomica
 *             de uma variavel que outra tarefa escreve.
 * Parametros: nenhum.
 * Retorno   : o estado a mostrar.
 ******************************************************************************/
static estado_tela_t ler_estado(void) {
	estado_tela_t estado;
	estado.nivel = deteccao_queda_nivel();
	estado.conectado = (g_id_conexao_ble != 0);
	estado.ajuda = (estado.nivel != QUEDA_NENHUMA) && g_ajuda_a_caminho;
	estado.falha = deteccao_queda_falha_sensor();
	return estado;
}

static bool iguais(const estado_tela_t *a, const estado_tela_t *b) {
	return a->nivel == b->nivel && a->conectado == b->conectado &&
		   a->ajuda == b->ajuda && a->falha == b->falha;
}
#endif /* ROTULO_CONSUMO */

/*******************************************************************************
 * Funcao: escrever
 * ----------------------------------------------------------------------------
 * Descricao : Escreve um texto centralizado num retangulo, quebrando por
 *             palavra. Com `cabe_numa_linha`, troca para a fonte menor se o
 *             texto nao couber na largura (usado nos titulos).
 ******************************************************************************/
static void escrever(const char *texto, int y0, int y1, const GUI_FONT *fonte,
					 const GUI_FONT *fonte_menor) {
	GUI_RECT area = {MARGEM, y0, LCD_GetXSize() - 1 - MARGEM, y1};
	GUI_SetFont(fonte);
	if (fonte_menor != NULL &&
		GUI_GetStringDistX(texto) > LCD_GetXSize() - 2 * MARGEM)
		GUI_SetFont(fonte_menor);
	GUI_DispStringInRectWrap(texto, &area, GUI_TA_HCENTER | GUI_TA_VCENTER,
							 GUI_WRAPMODE_WORD);
}

#ifndef ROTULO_CONSUMO
/*******************************************************************************
 * Funcao: desenhar
 * ----------------------------------------------------------------------------
 * Descricao : Monta a tela no buffer do emWin. Com alerta, o titulo vai numa
 *             faixa preta, para chamar a atencao de longe.
 * Parametros: estado - o que mostrar.
 * Retorno   : nenhum.
 ******************************************************************************/
static void desenhar(const estado_tela_t *estado) {
	const char *titulo;
	const char *corpo;
	const char *rodape;

	GUI_SetBkColor(GUI_WHITE);
	GUI_SetColor(GUI_BLACK);
	GUI_Clear();

	if (estado->nivel != QUEDA_NENHUMA || estado->falha) {
		if (estado->nivel == QUEDA_SOCORRO)
			titulo = "PEDIDO DE SOCORRO";
		else if (estado->nivel == QUEDA_ALTA_CONFIANCA)
			titulo = "QUEDA DETECTADA";
		else if (estado->nivel == QUEDA_POSSIVEL)
			titulo = "POSS" I_AGUDO_MAIUSC "VEL QUEDA";
		else
			titulo = "SENSOR COM DEFEITO";

		if (estado->nivel == QUEDA_NENHUMA) {
			/* So a falha do sensor: nao ha alerta para cancelar no botao. */
			corpo = "Quedas n" A_TIL "o est" A_TIL "o sendo detectadas.";
			rodape = "Avise um cuidador.\nO bot" A_TIL "o de socorro funciona.";
		} else {
			if (estado->ajuda)
				corpo = "Ajuda a caminho: um cuidador viu o alerta.";
			else if (estado->conectado)
				corpo = "Os cuidadores foram avisados.";
			else
				corpo = "Sem conex" A_TIL "o: o aviso sai quando o gateway voltar.";
			rodape = "Se estiver bem,\naperte o bot" A_TIL "o SW2.";
		}

		GUI_FillRect(0, 0, LCD_GetXSize() - 1, FAIXA_TITULO_Y1);
		GUI_SetColor(GUI_WHITE);
		GUI_SetTextMode(GUI_TM_TRANS);
		escrever(titulo, 0, FAIXA_TITULO_Y1, GUI_FONT_32B_1, GUI_FONT_24B_1);
		GUI_SetColor(GUI_BLACK);
	} else {
		titulo = "Monitorando";
		corpo = estado->conectado ? "Conectado ao gateway."
								  : "Sem conex" A_TIL "o com o gateway.";
		rodape = "Para pedir ajuda,\nsegure o SW2 por 3 s.";

		GUI_SetTextMode(GUI_TM_TRANS);
		escrever(titulo, 0, FAIXA_TITULO_Y1, GUI_FONT_32B_1, GUI_FONT_24B_1);
		GUI_DrawHLine(FAIXA_TITULO_Y1, MARGEM, LCD_GetXSize() - 1 - MARGEM);
	}

	escrever(corpo, CORPO_Y0, CORPO_Y1, GUI_FONT_20B_1, NULL);
	/* O rodape tem a quebra de linha escrita no texto: deixada a cargo do emWin,
	 * a quebra deixava uma palavra sozinha na segunda linha ("s.", "SW2."). */
	escrever(rodape, RODAPE_Y0, LCD_GetYSize() - 1, GUI_FONT_16B_1, NULL);
}
#endif /* ROTULO_CONSUMO */

#ifdef ROTULO_CONSUMO
/*******************************************************************************
 * Funcao: desenhar_rotulo_consumo
 * ----------------------------------------------------------------------------
 * Descricao : Monta uma placa fixa que identifica, nas fotos do multimetro, qual
 *             firmware estava sendo medido. Com ROTULO_CONSUMO = 2, o texto sai
 *             das proprias opcoes do build (com ou sem Deep Sleep), para nao
 *             haver rotulo trocado. Com 1, a placa e escrita antes de gravar o
 *             firmware anterior, que nao usa a tela: o E-INK guarda a imagem sem
 *             energia, e o rodape avisa isso.
 * Parametros: nenhum.
 * Retorno   : nenhum.
 ******************************************************************************/
static void desenhar_rotulo_consumo(void) {
#if ROTULO_CONSUMO == 1
	const char *corpo = "Firmware anterior\n(prot" O_AGUDO "tipo de 08/11)";
	const char *rodape = "Tela escrita antes de\ngravar o prot" O_AGUDO "tipo.";
#elif ROTULO_CONSUMO == 2
#ifdef SEM_DEEPSLEEP
	const char *corpo = "Firmware final\nsem Deep Sleep";
#else
	const char *corpo = "Firmware final\ncom Deep Sleep";
#endif
	const char *rodape = "Corrente do PSoC 6 medida\nno jumper J8 (PWR MON).";
#else
#error "ROTULO_CONSUMO deve ser 1 (firmware anterior) ou 2 (firmware final)"
#endif

	GUI_SetBkColor(GUI_WHITE);
	GUI_SetColor(GUI_BLACK);
	GUI_Clear();
	GUI_SetTextMode(GUI_TM_TRANS);
	escrever("Medi" C_CEDILHA A_TIL "o de consumo", 0, FAIXA_TITULO_Y1,
			 GUI_FONT_32B_1, GUI_FONT_24B_1);
	GUI_DrawHLine(FAIXA_TITULO_Y1, MARGEM, LCD_GetXSize() - 1 - MARGEM);
	escrever(corpo, CORPO_Y0, CORPO_Y1, GUI_FONT_20B_1, NULL);
	escrever(rodape, RODAPE_Y0, LCD_GetYSize() - 1, GUI_FONT_16B_1, NULL);
}
#endif /* ROTULO_CONSUMO */

/*******************************************************************************
 * Funcao: mostrar
 * ----------------------------------------------------------------------------
 * Descricao : Envia o buffer ao display com a atualizacao completa de 4
 *             estagios, que nao deixa fantasma da tela anterior. Bloqueia esta
 *             tarefa por 1 a 2 s e imprime a duracao, dado para a monografia.
 * Parametros: nenhum.
 * Retorno   : nenhum.
 ******************************************************************************/
static void mostrar(void) {
	uint8_t *quadro = (uint8_t *)LCD_GetDisplayBuffer();
	TickType_t inicio = xTaskGetTickCount();
	cy_rslt_t resultado = mtb_e2271cs021_show_frame(
		quadro_anterior, quadro, MTB_E2271CS021_FULL_4STAGE, true);
	TickType_t duracao = xTaskGetTickCount() - inicio;

	memcpy(quadro_anterior, quadro, sizeof(quadro_anterior));
	if (CY_RSLT_SUCCESS == resultado)
		printf("Tela atualizada (%lu ms)\r\n",
			   (unsigned long)(duracao * portTICK_PERIOD_MS));
	else
		printf("Falha ao atualizar a tela (0x%08lx)\r\n",
			   (unsigned long)resultado);
}

/*******************************************************************************
 * Funcao: iniciar_display
 * ----------------------------------------------------------------------------
 * Descricao : Liga o SPI (ate 20 MHz, modo 00) e o driver do E-INK.
 * Parametros: nenhum.
 * Retorno   : CY_RSLT_SUCCESS ou o erro do primeiro passo que falhou.
 ******************************************************************************/
static cy_rslt_t iniciar_display(void) {
	cy_rslt_t resultado =
		cyhal_spi_init(&spi_tela, pinos_tela.spi_mosi, pinos_tela.spi_miso,
					   pinos_tela.spi_sclk, NC, NULL, 8, CYHAL_SPI_MODE_00_MSB,
					   false);
	if (CY_RSLT_SUCCESS == resultado)
		resultado = cyhal_spi_set_frequency(&spi_tela, 20000000);
	if (CY_RSLT_SUCCESS == resultado)
		resultado = mtb_e2271cs021_init(&pinos_tela, &spi_tela);
	return resultado;
}

void tarefa_tela(void *arg) {
	(void)arg;

	cy_rslt_t resultado = iniciar_display();
	if (CY_RSLT_SUCCESS != resultado) {
		printf("A tela E-INK não respondeu (0x%08lx); seguindo sem ela\r\n",
			   (unsigned long)resultado);
		vTaskDelete(NULL);
	}

	GUI_Init();
	GUI_UC_SetEncodeUTF8();

#ifdef ROTULO_CONSUMO
	/* Build das fotos do consumo: desenha a placa uma vez e encerra a tarefa. O
	 * resto do firmware segue igual, e a tela parada nao gasta energia. */
	desenhar_rotulo_consumo();
	mostrar();
	vTaskDelete(NULL);
#else
	estado_tela_t mostrado = ler_estado();
	desenhar(&mostrado);
	mostrar();

	estado_tela_t visto = mostrado;
	TickType_t visto_desde = xTaskGetTickCount();

	for (;;) {
		vTaskDelay(pdMS_TO_TICKS(TELA_PERIODO_MS));

		estado_tela_t agora = ler_estado();
		if (!iguais(&agora, &visto)) {
			visto = agora;
			visto_desde = xTaskGetTickCount();
		}
		if (iguais(&visto, &mostrado))
			continue;

		/* So a conexao mudou: espera ela se firmar antes de piscar a tela. */
		bool so_conexao = visto.nivel == mostrado.nivel &&
						  visto.ajuda == mostrado.ajuda &&
						  visto.falha == mostrado.falha;
		if (so_conexao && (xTaskGetTickCount() - visto_desde) <
							  pdMS_TO_TICKS(TELA_ESPERA_CONEXAO_MS))
			continue;

		desenhar(&visto);
		mostrar();
		mostrado = visto;
	}
#endif /* ROTULO_CONSUMO */
}

#endif /* TELA */
