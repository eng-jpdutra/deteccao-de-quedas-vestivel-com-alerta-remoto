"""
Arquivo   : robustez.py
Descricao : Confere se os limiares escolhidos sobrevivem a condicoes que a emulacao
            ideal ignora: atraso ate a primeira leitura depois do gatilho e um filtro
            parecido com o do BMI160. Se o resultado so existir no caso ideal, os
            limiares nao servem para a placa.

Execucao  : python replay/robustez.py <pasta com SisFall.zip>
"""

import sys
from pathlib import Path

import numpy as np

from replay_sisfall import (
    PADRAO,
    avaliar_conjunto,
    carregar_ensaios,
    compilar_nucleo,
    formatar,
    fracao_acordado,
    metricas,
    separar_por_sujeito,
)

ESCOLHIDO = dict(PADRAO, lowg_thres=70, lowg_amostras=5, limiar_impacto_mg=3500, highg_mg=3000)
COM_POSTURA = dict(ESCOLHIDO, angulo_minimo_graus=45)  # ver postura.py


def media_movel(xyz, n=2):
    """Aproxima a suavizacao do filtro do sensor com media de n amostras a 200 Hz."""
    nucleo = np.ones(n) / n
    filtrado = np.stack([np.convolve(xyz[:, i], nucleo, mode="same") for i in range(3)], axis=1)
    return np.rint(filtrado).astype(np.int16)


def main():
    nucleo = compilar_nucleo()
    _, teste = separar_por_sujeito(carregar_ensaios(Path(sys.argv[1])))
    print(f"Ensaios de teste (sujeitos pares): {len(teste)}")

    filtrados = [(c, media_movel(x)) for c, x in teste]
    casos = []
    for rotulo, base in (("", ESCOLHIDO), (", com postura", COM_POSTURA)):
        casos.append((f"ideal{rotulo}", teste, base))
        for atraso in (1, 2, 3):
            casos.append((f"1a leitura {atraso * 5} ms apos o gatilho{rotulo}", teste, dict(base, atraso_gatilho=atraso)))
        casos.append((f"com filtro{rotulo}", filtrados, base))
        casos.append((f"com filtro e 10 ms{rotulo}", filtrados, dict(base, atraso_gatilho=2)))

    for nome, ensaios, p in casos:
        linhas = avaliar_conjunto(nucleo, ensaios, p)
        print(f"\n{nome}")
        print("  nivel>=1:", formatar(metricas(linhas, 1)))
        print("  nivel==2:", formatar(metricas(linhas, 2)))
        print(f"  acordado na caminhada: {fracao_acordado(linhas, {'D01', 'D02'}):.1%}")


if __name__ == "__main__":
    main()
