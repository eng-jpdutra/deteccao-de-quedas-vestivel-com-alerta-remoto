"""
Arquivo   : replay_sisfall.py
Descricao : Avalia o algoritmo do firmware sobre o SisFall, sem voluntarios. O nucleo
            de decisao e o mesmo nucleo_queda.c da placa, compilado para o PC. So o
            gatilho de queda-livre, que na placa e feito em hardware pelo BMI160, e
            emulado aqui. Gera as tabelas do capitulo de resultados.

Execucao  : python replay/replay_sisfall.py <pasta com SisFall.zip>

Limites a declarar na monografia:
  - quedas simuladas por jovens (mais um idoso); nao vale como desempenho em idosos;
  - sensor MMA8451Q fixado na cintura, diferente do BMI160 e da fixacao deste projeto;
  - sem o filtro interno do BMI160 (BW normal, AVG4);
  - a contagem interna do motor low-g nao e documentada: daí N de 5 a 7 amostras.
"""

import csv
import ctypes
import math
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import numpy as np

PASTA = Path(__file__).resolve().parent
RESULTADOS = PASTA / "resultados"

# Escala do canal MMA8451Q: 14 bits em +-8 g -> 1024 LSB por g.
LSB_POR_G = 1024
TAXA_HZ = 200
LSB_LOWG_MG = 7.81  # passo do registrador low_thres do BMI160

# Valores de partida do firmware, antes do replay; o ponto de comparacao.
PADRAO = {
    "lowg_thres": 60,
    "lowg_amostras": 6,  # low_dur 10 = 27,5 ms -> 6 amostras a 200 Hz
    "limiar_impacto_mg": 2500,
    "tolerancia_parado_mg": 200,
    "parado_ms": 2000,
    "janela_ms": 4000,
    "angulo_minimo_graus": 0,  # 0 = sem o criterio de postura, como na partida
    "postura_fim_ms": 1000,  # fim da janela em que estar deitado confirma a queda
}

# Postura de antes da queda, como na placa: a tarefa de queda le uma amostra por
# segundo (no despertar da prova de vida), guarda as ultimas 4 e, no gatilho, usa
# a media das que tem pelo menos 1 s. Durante uma analise ela nao le.
POSTURA_PERIODO = TAXA_HZ  # uma leitura por segundo
POSTURA_GUARDADAS = 4
POSTURA_IDADE_MINIMA = TAXA_HZ  # 1 s
POSTURA_IDADE_MAXIMA = 30 * TAXA_HZ  # 30 s (POSTURA_IDADE_MAXIMA_MS)

# O sujeito vem da pasta: a base traz arquivos de SA15 nomeados como SE15.
NOME_ARQUIVO = re.compile(r"(S[AE]\d\d)/([DF]\d\d)_S[AE]\d\d_R(\d\d)\.txt$")


def compilar_nucleo():
    """Compila o nucleo do firmware para o PC, usando o zig do pacote ziglang."""
    saida = PASTA / "nucleo_queda.dll"
    fontes = [PASTA.parent / "firmware" / "src" / "nucleo_queda.c", PASTA / "ponte_replay.c"]
    if not saida.exists() or any(f.stat().st_mtime > saida.stat().st_mtime for f in fontes):
        subprocess.run(
            [sys.executable, "-m", "ziglang", "cc", "-shared", "-O2", "-o", str(saida), *map(str, fontes)],
            check=True,
        )
    biblioteca = ctypes.CDLL(str(saida))
    biblioteca.analisar_bloco.restype = ctypes.c_int
    return biblioteca


def referencia_postura(xyz, inicio, ocupado):
    """
    Media das leituras de 1 Hz que a placa teria guardado no instante do gatilho:
    as ultimas POSTURA_GUARDADAS feitas fora de uma analise, das quais valem as que
    tem pelo menos 1 s. Devolve tres zeros (sem referencia) se nenhuma serve.
    """
    leituras = [i for i in range(0, inicio + 1, POSTURA_PERIODO) if not ocupado[i]]
    validas = [
        i for i in leituras[-POSTURA_GUARDADAS:] if POSTURA_IDADE_MINIMA <= inicio - i <= POSTURA_IDADE_MAXIMA
    ]
    if not validas:
        return (ctypes.c_float * 3)(0.0, 0.0, 0.0)
    media = xyz[validas].astype(np.float64).mean(axis=0)
    return (ctypes.c_float * 3)(*media)


def carregar_ensaios(pasta):
    """
    Le o canal MMA8451Q (as tres ultimas colunas) de cada ensaio do zip, sem extrair
    nada para o disco. Guarda em cache, pois interpretar 4505 arquivos demora.
    """
    cache = pasta / "mma8451q.npz"
    if cache.exists():
        with np.load(cache, allow_pickle=False) as dados:
            return [(str(c), dados[c]) for c in dados.files]

    ensaios = {}
    with zipfile.ZipFile(pasta / "SisFall.zip") as pacote:
        for nome in pacote.namelist():
            casou = NOME_ARQUIVO.search(nome)
            if not casou:
                continue
            texto = pacote.read(nome).decode("ascii").replace(";", " ").replace(",", " ")
            valores = np.array(texto.split(), dtype=np.int16).reshape(-1, 9)
            sujeito, atividade, repeticao = casou.groups()
            ensaios[f"{atividade}_{sujeito}_{repeticao}"] = valores[:, 6:9].copy()
    np.savez_compressed(cache, **ensaios)
    return list(ensaios.items())


def gatilhos(xyz, lowg_thres, lowg_amostras, highg_mg=None):
    """
    Emula a interrupcao low-g: dispara na amostra em que a soma |x|+|y|+|z| completa
    N amostras seguidas abaixo do limiar, e so rearma quando a soma volta a subir.
    Com highg_mg, soma o gatilho de impacto do BMI160, que age em cada eixo. Devolve
    os indices dos disparos.
    """
    absoluto = np.abs(xyz.astype(np.int32))
    soma_mg = absoluto.sum(axis=1) * 1000.0 / LSB_POR_G
    abaixo = soma_mg < lowg_thres * LSB_LOWG_MG
    janela = np.convolve(abaixo, np.ones(lowg_amostras, dtype=np.int32), mode="full")[: len(abaixo)]
    condicao = janela == lowg_amostras
    if highg_mg is not None:
        condicao = condicao | (absoluto.max(axis=1) * 1000.0 / LSB_POR_G > highg_mg)
    return np.flatnonzero(condicao & ~np.concatenate(([False], condicao[:-1])))


def avaliar_ensaio(nucleo, xyz, p):
    """
    Reproduz um ensaio como na placa: cada gatilho abre uma analise, e um gatilho que
    chega durante a analise fica pendente e abre outra logo que ela termina. O alerta
    nao rebaixa, entao o resultado e o maior nivel alcancado.
    """
    disparos = gatilhos(xyz, p["lowg_thres"], p["lowg_amostras"], p.get("highg_mg"))
    # Na placa, a primeira leitura vem depois da interrupcao; o pico pode ja ter passado.
    disparos = disparos[disparos + p.get("atraso_gatilho", 0) < len(xyz)] + p.get("atraso_gatilho", 0)
    amostras_em_analise = 0
    amostras_parado = p["parado_ms"] * TAXA_HZ // 1000
    amostras_janela = p["janela_ms"] * TAXA_HZ // 1000
    consumidas, pico, angulo = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
    ocupado = np.zeros(len(xyz) + 1, dtype=bool)  # amostras dentro de uma analise

    nivel_final, pico_final, angulo_final = 0, 0, -1
    inicio = int(disparos[0]) if len(disparos) else None
    while inicio is not None:
        bloco = xyz[inicio:]
        nivel = nucleo.analisar_bloco(
            bloco.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)),
            len(bloco),
            p["limiar_impacto_mg"],
            p["tolerancia_parado_mg"],
            amostras_parado,
            amostras_janela,
            LSB_POR_G,
            p.get("angulo_minimo_graus", 0),
            p.get("postura_fim_ms", 1000) * TAXA_HZ // 1000,
            referencia_postura(xyz, inicio, ocupado),
            ctypes.byref(consumidas),
            ctypes.byref(pico),
            ctypes.byref(angulo),
        )
        nivel_final = max(nivel_final, nivel)
        pico_final = max(pico_final, pico.value)
        if angulo.value >= 0:
            angulo_final = angulo.value
        amostras_em_analise += consumidas.value
        ocupado[inicio : inicio + consumidas.value] = True
        if nivel_final == 2:
            break
        # Na placa, os disparos durante a analise viram UMA notificacao pendente.
        fim = inicio + consumidas.value
        pendente = np.any((disparos > inicio) & (disparos < fim))
        seguintes = disparos[disparos >= fim]
        if pendente and fim < len(xyz):
            inicio = fim
        else:
            inicio = int(seguintes[0]) if len(seguintes) else None
    return nivel_final, pico_final, len(disparos), amostras_em_analise, angulo_final


def wilson(acertos, total, z=1.96):
    """Intervalo de confianca de Wilson (95%), adequado a amostras pequenas."""
    if total == 0:
        return (float("nan"), float("nan"))
    p = acertos / total
    denominador = 1 + z * z / total
    centro = (p + z * z / (2 * total)) / denominador
    margem = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominador
    return (max(0.0, centro - margem), min(1.0, centro + margem))


def avaliar_conjunto(nucleo, ensaios, p):
    """Avalia todos os ensaios e devolve uma linha por ensaio."""
    linhas = []
    for chave, xyz in ensaios:
        atividade, sujeito, repeticao = chave.split("_")
        nivel, pico, n_disparos, em_analise, angulo = avaliar_ensaio(nucleo, xyz, p)
        linhas.append(
            {
                "atividade": atividade,
                "sujeito": sujeito,
                "repeticao": repeticao,
                "queda": atividade.startswith("F"),
                "nivel": nivel,
                "pico_mg": pico,
                "disparos": n_disparos,
                "amostras": len(xyz),
                "em_analise": em_analise,
                "angulo": angulo,
            }
        )
    return linhas


def fracao_acordado(linhas, atividades):
    """Fracao do tempo em analise de 200 Hz nas atividades dadas: custo do gatilho."""
    grupo = [l for l in linhas if l["atividade"] in atividades]
    return sum(l["em_analise"] for l in grupo) / sum(l["amostras"] for l in grupo)


def metricas(linhas, nivel_minimo=1):
    """Calcula a matriz de confusao, as metricas e seus intervalos de confianca."""
    vp = sum(l["queda"] and l["nivel"] >= nivel_minimo for l in linhas)
    fn = sum(l["queda"] and l["nivel"] < nivel_minimo for l in linhas)
    fp = sum(not l["queda"] and l["nivel"] >= nivel_minimo for l in linhas)
    vn = sum(not l["queda"] and l["nivel"] < nivel_minimo for l in linhas)
    sens = vp / (vp + fn) if vp + fn else float("nan")
    espec = vn / (vn + fp) if vn + fp else float("nan")
    prec = vp / (vp + fp) if vp + fp else float("nan")
    return {
        "VP": vp, "FN": fn, "FP": fp, "VN": vn,
        "sensibilidade": sens, "sens_ic": wilson(vp, vp + fn),
        "especificidade": espec, "espec_ic": wilson(vn, vn + fp),
        "precisao": prec,
    }


def por_tipo(linhas):
    """Taxa de disparo e de gatilho por atividade: mostra quais quedas passam batido."""
    tabela = []
    for atividade in sorted({l["atividade"] for l in linhas}):
        grupo = [l for l in linhas if l["atividade"] == atividade]
        alarmes = sum(l["nivel"] >= 1 for l in grupo)
        ic = wilson(alarmes, len(grupo))
        tabela.append(
            {
                "atividade": atividade,
                "ensaios": len(grupo),
                "com_gatilho": sum(l["disparos"] > 0 for l in grupo),
                "alarmes": alarmes,
                "alta_confianca": sum(l["nivel"] == 2 for l in grupo),
                "taxa": alarmes / len(grupo),
                "ic_inf": ic[0],
                "ic_sup": ic[1],
                "pico_mediano_mg": int(np.median([l["pico_mg"] for l in grupo])),
            }
        )
    return tabela


def varrer(nucleo, ensaios):
    """Varre limiares em torno dos atuais, para a curva e a escolha dos parametros."""
    resultado = []
    # 125 x 7,81 mg = 976 mg: acima disso a soma dos eixos em repouso ja dispararia.
    for highg_mg in (None, 3000, 4000, 6000):
        for lowg_thres in (60, 70, 80, 90, 100, 110, 120, 125):
            for lowg_amostras in (5, 6, 7):
                for limiar in (2000, 2500, 3000, 3500, 4000, 5000, 6000):
                    p = dict(
                        PADRAO,
                        lowg_thres=lowg_thres,
                        lowg_amostras=lowg_amostras,
                        limiar_impacto_mg=limiar,
                        highg_mg=highg_mg,
                    )
                    linhas = avaliar_conjunto(nucleo, ensaios, p)
                    m1, m2 = metricas(linhas, 1), metricas(linhas, 2)
                    resultado.append(
                        {
                            "highg_mg": highg_mg or 0,
                            "lowg_thres": lowg_thres,
                            "lowg_amostras": lowg_amostras,
                            "limiar_impacto_mg": limiar,
                            "sens_n1": m1["sensibilidade"],
                            "espec_n1": m1["especificidade"],
                            "prec_n1": m1["precisao"],
                            "sens_n2": m2["sensibilidade"],
                            "espec_n2": m2["especificidade"],
                            "prec_n2": m2["precisao"],
                            "VP_n1": m1["VP"], "FN_n1": m1["FN"], "FP_n1": m1["FP"], "VN_n1": m1["VN"],
                            "VP_n2": m2["VP"], "FN_n2": m2["FN"], "FP_n2": m2["FP"], "VN_n2": m2["VN"],
                            "acordado_caminhada": fracao_acordado(linhas, {"D01", "D02"}),
                            "acordado_adl": fracao_acordado(linhas, {f"D{i:02d}" for i in range(1, 20)}),
                        }
                    )
    return resultado


def salvar_csv(caminho, linhas):
    """Grava uma lista de dicionarios em CSV."""
    with open(caminho, "w", newline="", encoding="utf-8") as arquivo:
        escritor = csv.DictWriter(arquivo, fieldnames=list(linhas[0]))
        escritor.writeheader()
        escritor.writerows(linhas)


def formatar(m):
    """Resume metricas em uma linha legivel."""
    return (
        f"VP={m['VP']} FN={m['FN']} FP={m['FP']} VN={m['VN']} | "
        f"sens={m['sensibilidade']:.3f} [{m['sens_ic'][0]:.3f}-{m['sens_ic'][1]:.3f}] | "
        f"espec={m['especificidade']:.3f} [{m['espec_ic'][0]:.3f}-{m['espec_ic'][1]:.3f}] | "
        f"prec={m['precisao']:.3f}"
    )


def separar_por_sujeito(ensaios):
    """Divide por sujeito (metade para escolher limiares, metade para testar)."""
    def indice(chave):
        return int(chave.split("_")[1][2:])

    escolha = [e for e in ensaios if indice(e[0]) % 2 == 1]
    teste = [e for e in ensaios if indice(e[0]) % 2 == 0]
    return escolha, teste


def main():
    pasta = Path(sys.argv[1])
    RESULTADOS.mkdir(exist_ok=True)
    nucleo = compilar_nucleo()
    ensaios = carregar_ensaios(pasta)
    print(f"Ensaios carregados: {len(ensaios)}")

    atual = avaliar_conjunto(nucleo, ensaios, PADRAO)
    salvar_csv(RESULTADOS / "ensaios_parametros_atuais.csv", atual)
    salvar_csv(RESULTADOS / "por_tipo_parametros_atuais.csv", por_tipo(atual))
    print("Parametros atuais, nivel >= 1:", formatar(metricas(atual, 1)))
    print("Parametros atuais, nivel == 2:", formatar(metricas(atual, 2)))

    escolha, teste = separar_por_sujeito(ensaios)
    varredura = varrer(nucleo, escolha)
    salvar_csv(RESULTADOS / "varredura_sujeitos_impares.csv", varredura)
    print(f"Varredura: {len(varredura)} combinacoes em {len(escolha)} ensaios")

    so_lowg = [v for v in varredura if v["highg_mg"] == 0]
    candidatos = {
        "so low-g, nivel 1": max(so_lowg, key=lambda v: v["sens_n1"] + v["espec_n1"]),
        "so low-g, nivel 2": max(so_lowg, key=lambda v: v["sens_n2"] + v["espec_n2"]),
        "low-g + high-g, nivel 1": max(varredura, key=lambda v: v["sens_n1"] + v["espec_n1"]),
        "low-g + high-g, nivel 2": max(varredura, key=lambda v: v["sens_n2"] + v["espec_n2"]),
    }

    print("\nAtual, nos sujeitos pares (teste):")
    linhas = avaliar_conjunto(nucleo, teste, PADRAO)
    print("  nivel>=1:", formatar(metricas(linhas, 1)))
    print("  nivel==2:", formatar(metricas(linhas, 2)))
    print(f"  acordado: caminhada {fracao_acordado(linhas, {'D01', 'D02'}):.1%}")

    for nome, v in candidatos.items():
        p = dict(
            PADRAO,
            lowg_thres=v["lowg_thres"],
            lowg_amostras=v["lowg_amostras"],
            limiar_impacto_mg=v["limiar_impacto_mg"],
            highg_mg=v["highg_mg"] or None,
        )
        linhas = avaliar_conjunto(nucleo, teste, p)
        print(f"\n{nome}: low={v['lowg_thres']} N={v['lowg_amostras']} impacto={v['limiar_impacto_mg']} high={v['highg_mg']}")
        print("  nivel>=1:", formatar(metricas(linhas, 1)))
        print("  nivel==2:", formatar(metricas(linhas, 2)))
        print(f"  acordado: caminhada {fracao_acordado(linhas, {'D01', 'D02'}):.1%}")
        salvar_csv(RESULTADOS / f"por_tipo_{nome.replace(' ', '_').replace(',', '').replace('+', 'mais')}.csv", por_tipo(linhas))


if __name__ == "__main__":
    main()
