"""
Arquivo   : postura.py
Descricao : Escolhe o angulo minimo de mudanca de postura para a alta confianca
            (firmware/src/deteccao_queda.h, ANGULO_POSTURA_GRAUS). Mostra quanto a
            postura muda nas quedas e nas atividades do dia a dia que chegavam a alta
            confianca, e varre o angulo nos sujeitos impares (os de escolha). O teste,
            nos sujeitos pares, fica na tabela final (figuras.py).

            A postura de antes da queda e emulada como na placa: uma leitura por
            segundo fora das analises, e a media das que tem pelo menos 1 s no
            instante do gatilho (replay_sisfall.referencia_postura).

Execucao  : python replay/postura.py <pasta com SisFall.zip>
"""

import sys
from pathlib import Path

import numpy as np

from figuras import ESCOLHIDO
from replay_sisfall import RESULTADOS, avaliar_conjunto, carregar_ensaios, compilar_nucleo, metricas, salvar_csv, separar_por_sujeito

ANGULOS = (0, 10, 20, 30, 40, 45, 50, 60, 70, 80)


def main():
    nucleo = compilar_nucleo()
    escolha, _ = separar_por_sujeito(carregar_ensaios(Path(sys.argv[1])))
    print(f"Ensaios de escolha (sujeitos impares): {len(escolha)}")

    # Criterio desligado: o angulo e medido, mas nao decide nada.
    linhas = avaliar_conjunto(nucleo, escolha, ESCOLHIDO)
    for grupo, queda in (("quedas", True), ("atividades do dia a dia", False)):
        angulos = np.array([l["angulo"] for l in linhas if l["queda"] == queda and l["nivel"] == 2 and l["angulo"] >= 0])
        p = [int(v) for v in np.percentile(angulos, [10, 25, 50, 75, 90]).round()]
        print(f"Mudanca de postura nas {grupo} em alta confianca ({len(angulos)}): percentis 10/25/50/75/90 = {p} graus")

    varredura = []
    for angulo in ANGULOS:
        m1, m2 = (metricas(avaliar_conjunto(nucleo, escolha, dict(ESCOLHIDO, angulo_minimo_graus=angulo)), n) for n in (1, 2))
        varredura.append(
            {
                "angulo_minimo_graus": angulo,
                "sens_n2": round(m2["sensibilidade"], 3),
                "espec_n2": round(m2["especificidade"], 3),
                "VP_n2": m2["VP"], "FN_n2": m2["FN"], "FP_n2": m2["FP"], "VN_n2": m2["VN"],
                "sens_n1": round(m1["sensibilidade"], 3),
                "espec_n1": round(m1["especificidade"], 3),
            }
        )
        print(varredura[-1])
    salvar_csv(RESULTADOS / "varredura_postura_sujeitos_impares.csv", varredura)


if __name__ == "__main__":
    main()
