"""
Arquivo   : validacao_cruzada.py
Descricao : Mede a generalizacao do algoritmo sem que os ensaios de teste influenciem
            nenhuma escolha. A escolha dos parametros vira uma regra automatica, aplicada
            sempre so aos voluntarios de escolha:
              1) limiares (queda livre, duracao, impacto e gatilho de impacto) na grade de
                 replay_sisfall.varrer, sem o criterio de postura: maior sensibilidade +
                 especificidade no nivel de alta confianca (o mesmo criterio que levou aos
                 limiares do firmware);
              2) com esses limiares, o angulo minimo de postura na grade de postura.py,
                 pelo mesmo criterio.
            Empates ficam com a primeira combinacao da grade.

            Duas avaliacoes:
              - holdout limpo: a regra roda nos voluntarios impares e e testada uma unica
                vez nos pares (compara com a Tabela 2 da monografia);
              - validacao cruzada deixando um voluntario de fora (38 rodadas): em cada
                rodada a regra roda nos outros 37 e e testada no que ficou de fora; os
                resultados das 38 rodadas sao somados.

            O atraso de 2 amostras ate a primeira leitura (atraso_gatilho) e o mesmo da
            tabela final (figuras.py).

Execucao  : python replay/validacao_cruzada.py <pasta com SisFall.zip>
Saidas    : resultados/validacao_cruzada.csv (metricas) e
            resultados/validacao_cruzada_rodadas.csv (parametros escolhidos por rodada).
"""

import itertools
import sys
from pathlib import Path

import numpy as np

from replay_sisfall import PADRAO, RESULTADOS, avaliar_conjunto, carregar_ensaios, compilar_nucleo, salvar_csv, wilson

ATRASO = 2
GRADE = list(
    itertools.product(
        (None, 3000, 4000, 6000),  # gatilho de impacto (None = so queda livre)
        (60, 70, 80, 90, 100, 110, 120, 125),  # limiar de queda livre (x 7,81 mg)
        (5, 6, 7),  # amostras seguidas abaixo do limiar
        (2000, 2500, 3000, 3500, 4000, 5000, 6000),  # limiar de impacto da analise (mg)
    )
)
ANGULOS = (0, 10, 20, 30, 40, 45, 50, 60, 70, 80)


def parametros(combinacao, angulo=0):
    """Monta o dicionario de parametros do nucleo para uma combinacao da grade."""
    highg, lowg, amostras, impacto = combinacao
    return dict(
        PADRAO,
        highg_mg=highg,
        lowg_thres=lowg,
        lowg_amostras=amostras,
        limiar_impacto_mg=impacto,
        angulo_minimo_graus=angulo,
        atraso_gatilho=ATRASO,
    )


def niveis(nucleo, ensaios, p):
    """Nivel alcancado em cada ensaio, na ordem da lista."""
    return np.array([l["nivel"] for l in avaliar_conjunto(nucleo, ensaios, p)], dtype=np.int8)


def youden(nivel, queda, mascara, minimo=2):
    """Sensibilidade + especificidade do nivel dado, so nos ensaios da mascara."""
    alarme = nivel >= minimo
    q, a = queda & mascara, ~queda & mascara
    return alarme[q].mean() + (~alarme[a]).mean()


def contar(nivel, queda, minimo):
    """VP, FN, FP e VN do nivel dado."""
    alarme = nivel >= minimo
    return (int((alarme & queda).sum()), int((~alarme & queda).sum()),
            int((alarme & ~queda).sum()), int((~alarme & ~queda).sum()))


def linha_metricas(avaliacao, minimo, vp, fn, fp, vn):
    """Linha do CSV de metricas, com intervalo de Wilson."""
    s, e = wilson(vp, vp + fn), wilson(vn, vn + fp)
    return {
        "avaliacao": avaliacao, "nivel_minimo": minimo, "VP": vp, "FN": fn, "FP": fp, "VN": vn,
        "sensibilidade": round(vp / (vp + fn), 3), "sens_ic95": f"{s[0]:.3f}-{s[1]:.3f}",
        "especificidade": round(vn / (vn + fp), 3), "espec_ic95": f"{e[0]:.3f}-{e[1]:.3f}",
    }


def main():
    nucleo = compilar_nucleo()
    ensaios = carregar_ensaios(Path(sys.argv[1]))
    sujeitos = np.array([c.split("_")[1] for c, _ in ensaios])
    queda = np.array([c.startswith("F") for c, _ in ensaios])
    impar = np.array([int(s[2:]) % 2 == 1 for s in sujeitos])
    print(f"{len(ensaios)} ensaios, {len(set(sujeitos))} voluntarios, {len(GRADE)} combinacoes")

    # Nivel de cada ensaio em cada combinacao, sem postura (etapa 1 da regra).
    sem_postura = np.empty((len(GRADE), len(ensaios)), dtype=np.int8)
    for i, c in enumerate(GRADE):
        sem_postura[i] = niveis(nucleo, ensaios, parametros(c))
        if i % 50 == 0:
            print(f"  grade {i}/{len(GRADE)}", flush=True)

    com_postura = {}  # combinacao -> niveis por angulo (etapa 2), calculado sob demanda

    def escolher(mascara):
        """Aplica a regra so aos ensaios da mascara; devolve (combinacao, angulo)."""
        notas = [youden(sem_postura[i], queda, mascara) for i in range(len(GRADE))]
        indice = int(np.argmax(notas))  # primeiro maximo, como max() na ordem da grade
        if indice not in com_postura:
            com_postura[indice] = np.stack([niveis(nucleo, ensaios, parametros(GRADE[indice], a)) for a in ANGULOS])
        angulo = int(np.argmax([youden(n, queda, mascara) for n in com_postura[indice]]))
        return indice, angulo

    def descrever(indice, angulo):
        highg, lowg, amostras, impacto = GRADE[indice]
        return {"gatilho_impacto_mg": highg or 0, "queda_livre": lowg, "amostras": amostras,
                "impacto_mg": impacto, "angulo_graus": ANGULOS[angulo]}

    metricas, rodadas = [], []

    # Holdout limpo: escolhe nos impares, testa uma vez nos pares.
    indice, angulo = escolher(impar)
    escolha = descrever(indice, angulo)
    print("Holdout, escolhidos nos impares:", escolha)
    rodadas.append({"rodada": "holdout (impares -> pares)", **escolha})
    for minimo in (1, 2):
        n = com_postura[indice][angulo]
        metricas.append(linha_metricas("holdout", minimo, *contar(n[~impar], queda[~impar], minimo)))

    # Validacao cruzada deixando um voluntario de fora.
    resultado = np.empty(len(ensaios), dtype=np.int8)
    for s in sorted(set(sujeitos)):
        fora = sujeitos == s
        indice, angulo = escolher(~fora)
        resultado[fora] = com_postura[indice][angulo][fora]
        rodadas.append({"rodada": s, **descrever(indice, angulo)})
    for minimo in (1, 2):
        metricas.append(linha_metricas("validacao cruzada (um voluntario de fora)", minimo, *contar(resultado, queda, minimo)))
    # Recorte da validacao cruzada nos mesmos ensaios do teste (voluntarios pares).
    for minimo in (1, 2):
        metricas.append(linha_metricas("validacao cruzada, so voluntarios pares", minimo,
                                       *contar(resultado[~impar], queda[~impar], minimo)))

    salvar_csv(RESULTADOS / "validacao_cruzada.csv", metricas)
    salvar_csv(RESULTADOS / "validacao_cruzada_rodadas.csv", rodadas)
    for m in metricas:
        print(m)
    combos = {}
    for r in rodadas[1:]:
        chave = tuple(r[k] for k in ("gatilho_impacto_mg", "queda_livre", "amostras", "impacto_mg", "angulo_graus"))
        combos[chave] = combos.get(chave, 0) + 1
    print("Parametros escolhidos nas 38 rodadas (impacto, queda livre, amostras, limiar, angulo): rodadas")
    for chave, n in sorted(combos.items(), key=lambda x: -x[1]):
        print(" ", chave, n)


if __name__ == "__main__":
    main()
