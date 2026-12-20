"""
Arquivo   : classificador.py
Descricao : Estudo do item "classificador treinado no SisFall no lugar dos limiares".
            Treina uma arvore de decisao pequena (CART, criterio de Gini, feita aqui
            com numpy, sem bibliotecas de aprendizado de maquina) nos sujeitos impares
            e a testa nos pares, os mesmos da tabela final. Ela decide o PRIMEIRO
            alerta (possivel queda) olhando 1 s depois do impacto, e e comparada com:
              - a regra do firmware, que avisa ja no impacto;
              - a regra de postura sozinha, no mesmo instante de 1 s.

            Resultado (21/11/2026): a arvore tem o angulo de postura como primeiro
            corte e fica no mesmo patamar da regra de postura sozinha: um pouco mais
            especifica (99,5 % contra 98,0 %) e um pouco menos sensivel (83,2 % contra
            85,5 %). Por isso ela fica so aqui, como estudo, e o firmware usa a regra,
            mais simples de explicar e de testar. E esperar 1 s corta
            a maior parte dos alarmes falsos de possivel queda, mas perde quedas e
            atrasa o aviso: o firmware continua avisando no impacto.

            As caracteristicas sao calculadas em Python, a partir do mesmo gatilho
            emulado e da mesma postura de antes da queda do replay_sisfall.py.

Execucao  : python replay/classificador.py <pasta com SisFall.zip>
"""

import sys
from pathlib import Path

import numpy as np

from figuras import ESCOLHIDO
from replay_sisfall import (
    LSB_POR_G,
    RESULTADOS,
    TAXA_HZ,
    carregar_ensaios,
    gatilhos,
    referencia_postura,
    salvar_csv,
    separar_por_sujeito,
    wilson,
)

ESPERA_MS = 1000  # quanto a arvore olha depois do impacto
PROFUNDIDADE = 3
MINIMO_POR_FOLHA = 20
PESO_ATIVIDADES = 0.5  # peso das atividades do dia a dia no treino
ANGULO_REGRA = 45  # a regra de postura do firmware (ANGULO_POSTURA_GRAUS)
JANELA = 4000 * TAXA_HZ // 1000  # janela da analise, 4 s
FIM = 200 * TAXA_HZ // 1000  # ultimos 200 ms antes do instante da decisao
NOMES = (
    "pico_mg",  # maior magnitude entre o impacto e a decisao
    "minimo_mg",  # menor magnitude entre o gatilho e o impacto (queda-livre)
    "queda_livre_amostras",  # amostras abaixo de 600 mg entre o gatilho e o impacto
    "desvio_pos_impacto_mg",  # desvio-padrao da magnitude depois de 200 ms do impacto
    "postura_graus",  # mudanca de postura nos ultimos 200 ms (-1 = sem referencia)
    "magnitude_final_mg",  # media da magnitude nos ultimos 200 ms
    "gatilho_ao_impacto_amostras",
)


def angulo(a, b):
    """Angulo entre dois vetores, em graus; -1 se um deles for nulo."""
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na == 0 or nb == 0:
        return -1.0
    return float(np.degrees(np.arccos(np.clip(np.dot(a, b) / na / nb, -1.0, 1.0))))


def analises_com_impacto(xyz, espera):
    """
    Emula as analises de um ensaio, como no replay (gatilho com 10 ms de atraso, uma
    janela de 4 s por vez), e devolve as caracteristicas de cada uma que teve impacto,
    medidas `espera` amostras depois dele.
    """
    p = dict(ESCOLHIDO)
    magnitude = np.linalg.norm(xyz.astype(np.float64), axis=1) * 1000.0 / LSB_POR_G
    disparos = gatilhos(xyz, p["lowg_thres"], p["lowg_amostras"], p["highg_mg"]) + p["atraso_gatilho"]
    disparos = disparos[disparos < len(xyz)]
    ocupado = np.zeros(len(xyz) + 1, dtype=bool)
    livre_a_partir, resultado = -1, []
    for inicio in (int(d) for d in disparos):
        if inicio < livre_a_partir:
            continue  # chegou durante uma analise
        acima = np.flatnonzero(magnitude[inicio : inicio + JANELA] > p["limiar_impacto_mg"])
        referencia = np.array(referencia_postura(xyz, inicio, ocupado)[:])
        ocupado[inicio : inicio + JANELA] = True
        livre_a_partir = inicio + JANELA
        if not len(acima):
            continue
        impacto = inicio + int(acima[0])
        decisao = impacto + espera
        if decisao > len(xyz):
            continue
        depois = magnitude[min(impacto + FIM, decisao - 1) : decisao]
        final = xyz[decisao - FIM : decisao].astype(np.float64).mean(axis=0)
        resultado.append(
            [
                magnitude[impacto:decisao].max(),
                magnitude[inicio : impacto + 1].min(),
                int((magnitude[inicio : impacto + 1] < 600).sum()),
                depois.std(),
                angulo(referencia, final) if referencia.any() else -1.0,
                magnitude[decisao - FIM : decisao].mean(),
                impacto - inicio,
            ]
        )
    return resultado


def montar(ensaios, espera):
    """Caracteristicas de todas as analises com impacto, o rotulo e o ensaio de cada uma."""
    x, y, ensaio = [], [], []
    for k, (chave, xyz) in enumerate(ensaios):
        for caracteristicas in analises_com_impacto(xyz, espera):
            x.append(caracteristicas)
            y.append(chave.startswith("F"))
            ensaio.append(k)
    return np.array(x), np.array(y), np.array(ensaio)


def treinar(x, y, profundidade):
    """Arvore CART com Gini ponderado. Cada no e ("folha", p) ou ("no", eixo, corte, esq, dir)."""
    peso = np.where(y, 1.0, PESO_ATIVIDADES)

    def impureza(indices):
        w = peso[indices]
        p = (w * y[indices]).sum() / w.sum()
        return 2 * p * (1 - p) * w.sum()

    def no(indices, nivel):
        w = peso[indices]
        p = (w * y[indices]).sum() / w.sum()
        if nivel == profundidade or len(indices) < 2 * MINIMO_POR_FOLHA or p in (0.0, 1.0):
            return ("folha", float(p))
        melhor = None
        for eixo in range(x.shape[1]):
            for corte in np.unique(np.percentile(x[indices, eixo], np.linspace(2, 98, 40))):
                esquerda = indices[x[indices, eixo] <= corte]
                direita = indices[x[indices, eixo] > corte]
                if len(esquerda) < MINIMO_POR_FOLHA or len(direita) < MINIMO_POR_FOLHA:
                    continue
                custo = impureza(esquerda) + impureza(direita)
                if melhor is None or custo < melhor[0]:
                    melhor = (custo, eixo, float(corte), esquerda, direita)
        if melhor is None:
            return ("folha", float(p))
        _, eixo, corte, esquerda, direita = melhor
        return ("no", eixo, corte, no(esquerda, nivel + 1), no(direita, nivel + 1))

    return no(np.arange(len(y)), 0)


def prever(arvore, caracteristicas):
    """Probabilidade de queda que a arvore da a uma analise."""
    while arvore[0] == "no":
        arvore = arvore[3] if caracteristicas[arvore[1]] <= arvore[2] else arvore[4]
    return arvore[1]


def descrever(arvore, recuo=""):
    """A arvore em texto, para a monografia."""
    if arvore[0] == "folha":
        return [f"{recuo}-> probabilidade de queda {arvore[1]:.2f}"]
    linhas = [f"{recuo}se {NOMES[arvore[1]]} <= {arvore[2]:.1f}:"]
    linhas += descrever(arvore[3], recuo + "    ")
    linhas += [f"{recuo}senao:"]
    return linhas + descrever(arvore[4], recuo + "    ")


def metricas_por_ensaio(alarme, ensaios, nome):
    """Sensibilidade e especificidade por ensaio: um ensaio alarma se alguma analise alarmou."""
    queda = np.array([chave.startswith("F") for chave, _ in ensaios])
    vp, fn = int((alarme & queda).sum()), int((~alarme & queda).sum())
    fp, vn = int((alarme & ~queda).sum()), int((~alarme & ~queda).sum())
    s_ic, e_ic = wilson(vp, vp + fn), wilson(vn, vn + fp)
    return {
        "decisao": nome,
        "VP": vp, "FN": fn, "FP": fp, "VN": vn,
        "sensibilidade": round(vp / (vp + fn), 3),
        "sens_ic95": f"{s_ic[0]:.3f}-{s_ic[1]:.3f}",
        "especificidade": round(vn / (vn + fp), 3),
        "espec_ic95": f"{e_ic[0]:.3f}-{e_ic[1]:.3f}",
    }


def main():
    escolha, teste = separar_por_sujeito(carregar_ensaios(Path(sys.argv[1])))
    espera = ESPERA_MS * TAXA_HZ // 1000
    x_escolha, y_escolha, _ = montar(escolha, espera)
    x_teste, _, ensaio_teste = montar(teste, espera)
    print(f"Analises com impacto: {len(y_escolha)} na escolha, {len(ensaio_teste)} no teste")

    arvore = treinar(x_escolha, y_escolha, PROFUNDIDADE)
    texto = descrever(arvore)
    print("\n".join(texto))
    (RESULTADOS / "classificador_arvore.txt").write_text(
        f"Arvore de decisao (profundidade {PROFUNDIDADE}), {ESPERA_MS} ms depois do impacto,"
        " treinada nos sujeitos impares do SisFall\n\n" + "\n".join(texto) + "\n",
        encoding="utf-8",
    )

    def alarmes(regra):
        alarme = np.zeros(len(teste), dtype=bool)
        for caracteristicas, k in zip(x_teste, ensaio_teste):
            if regra(caracteristicas):
                alarme[k] = True
        return alarme

    linhas = [
        metricas_por_ensaio(alarmes(lambda c: True), teste, "regra do firmware, no impacto"),
        metricas_por_ensaio(
            alarmes(lambda c: c[4] < 0 or c[4] >= ANGULO_REGRA), teste, f"postura >= {ANGULO_REGRA} graus, 1 s depois"
        ),
        metricas_por_ensaio(alarmes(lambda c: prever(arvore, c) >= 0.5), teste, "arvore, 1 s depois"),
    ]
    for linha in linhas:
        print(linha)
    salvar_csv(RESULTADOS / "classificador_primeiro_alerta.csv", linhas)


if __name__ == "__main__":
    main()
