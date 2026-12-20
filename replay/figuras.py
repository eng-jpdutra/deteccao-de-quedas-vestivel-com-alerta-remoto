"""
Arquivo   : figuras.py
Descricao : Gera as figuras e a tabela final do replay para a monografia: limiares
            de partida contra escolhidos, e os escolhidos com o criterio de postura
            (postura.py), nos sujeitos que nao entraram na escolha.

Execucao  : python replay/figuras.py <pasta com SisFall.zip>
"""

import csv
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from replay_sisfall import (
    PADRAO,
    RESULTADOS,
    avaliar_conjunto,
    carregar_ensaios,
    compilar_nucleo,
    fracao_acordado,
    metricas,
    separar_por_sujeito,
    wilson,
)

ESCOLHIDO = dict(PADRAO, lowg_thres=70, lowg_amostras=5, limiar_impacto_mg=3500, highg_mg=3000, atraso_gatilho=2)
PARTIDA = dict(PADRAO, atraso_gatilho=2)
# Escolhidos mais a postura: alta confianca so com a postura mudada 45 graus
# (firmware/src/deteccao_queda.h, ANGULO_POSTURA_GRAUS).
COM_POSTURA = dict(ESCOLHIDO, angulo_minimo_graus=45)

AZUL, LARANJA = "#2a78d6", "#eb6834"
TEXTO, TEXTO_2, GRADE, FUNDO = "#0b0b0b", "#52514e", "#e4e3df", "#ffffff"


def estilo(ax):
    """Aplica grade discreta e eixos recessivos."""
    ax.set_facecolor(FUNDO)
    ax.grid(color=GRADE, linewidth=0.8)
    ax.set_axisbelow(True)
    for lado in ("top", "right", "left", "bottom"):
        ax.spines[lado].set_visible(False)
    ax.tick_params(colors=TEXTO_2, length=0)


def figura_compromisso():
    """Mostra o compromisso sensibilidade x falsos alarmes de cada combinacao testada."""
    with open(RESULTADOS / "varredura_sujeitos_impares.csv", encoding="utf-8") as f:
        varredura = list(csv.DictReader(f))
    fig, ax = plt.subplots(figsize=(6.3, 4.2), dpi=200, facecolor=FUNDO)
    estilo(ax)
    grupos = [("Só low-g", AZUL, lambda v: v["highg_mg"] == "0"), ("Low-g + high-g", LARANJA, lambda v: v["highg_mg"] != "0")]
    for nome, cor, filtro in grupos:
        pontos = [v for v in varredura if filtro(v)]
        ax.scatter(
            [100 * (1 - float(v["espec_n2"])) for v in pontos],
            [100 * float(v["sens_n2"]) for v in pontos],
            s=12, color=cor, alpha=0.55, linewidths=0, label=nome,
        )
    for rotulo, low, n, imp, high, tx, ty in (
        ("Limiares de partida", "60", "6", "2500", "0", 11.5, 12),
        ("Limiares escolhidos", "70", "5", "3500", "3000", 0.6, 92),
    ):
        v = next(
            v for v in varredura
            if (v["lowg_thres"], v["lowg_amostras"], v["limiar_impacto_mg"], v["highg_mg"]) == (low, n, imp, high)
        )
        x, y = 100 * (1 - float(v["espec_n2"])), 100 * float(v["sens_n2"])
        ax.scatter([x], [y], s=70, facecolor="none", edgecolor=TEXTO, linewidth=1.5, zorder=5)
        ax.annotate(
            rotulo, (x, y), xytext=(tx, ty), color=TEXTO, fontsize=9,
            arrowprops={"arrowstyle": "-", "color": TEXTO_2, "linewidth": 0.8, "shrinkB": 5},
        )
    ax.set_xlabel("Falsos alarmes em atividades diárias (%)", color=TEXTO_2, fontsize=9)
    ax.set_ylabel("Quedas detectadas com alta confiança (%)", color=TEXTO_2, fontsize=9)
    ax.set_xlim(0, 20)
    ax.set_ylim(0, 100)
    ax.legend(frameon=False, loc="upper right", fontsize=9, labelcolor=TEXTO_2)
    fig.tight_layout()
    fig.savefig(RESULTADOS / "figura_compromisso.png")
    plt.close(fig)


def figura_por_tipo(partida, escolhido):
    """Compara a deteccao por tipo de queda, para mostrar quem o gatilho deixava passar."""
    tipos = sorted({l["atividade"] for l in partida if l["queda"]}, reverse=True)

    def taxa(linhas, tipo):
        grupo = [l for l in linhas if l["atividade"] == tipo]
        return 100 * sum(l["nivel"] >= 1 for l in grupo) / len(grupo)

    fig, ax = plt.subplots(figsize=(6.3, 5.2), dpi=200, facecolor=FUNDO)
    estilo(ax)
    ax.grid(axis="y", visible=False)
    altura = 0.36
    posicoes = range(len(tipos))
    ax.barh([p + altura / 2 + 0.01 for p in posicoes], [taxa(escolhido, t) for t in tipos], altura, color=LARANJA, label="Limiares escolhidos")
    ax.barh([p - altura / 2 - 0.01 for p in posicoes], [taxa(partida, t) for t in tipos], altura, color=AZUL, label="Limiares de partida")
    ax.set_yticks(list(posicoes), tipos)
    ax.set_xlim(0, 100)
    ax.set_xlabel("Ensaios com alarme, possível queda ou acima (%)", color=TEXTO_2, fontsize=9)
    ax.legend(frameon=False, loc="upper center", bbox_to_anchor=(0.5, 1.07), ncol=2, fontsize=9, labelcolor=TEXTO_2)
    fig.tight_layout()
    fig.savefig(RESULTADOS / "figura_por_tipo.png")
    plt.close(fig)


def tabela_final(partida, escolhido, com_postura):
    """Grava a tabela final, com intervalos de confianca, nos dois niveis de alerta."""
    linhas_csv = []
    configuracoes = (("partida", partida), ("escolhido", escolhido), ("com_postura", com_postura))
    for nome, linhas in configuracoes:
        for nivel in (1, 2):
            m = metricas(linhas, nivel)
            linhas_csv.append(
                {
                    "limiares": nome,
                    "nivel_minimo": nivel,
                    "VP": m["VP"], "FN": m["FN"], "FP": m["FP"], "VN": m["VN"],
                    "sensibilidade": round(m["sensibilidade"], 3),
                    "sens_ic95": f"{m['sens_ic'][0]:.3f}-{m['sens_ic'][1]:.3f}",
                    "especificidade": round(m["especificidade"], 3),
                    "espec_ic95": f"{m['espec_ic'][0]:.3f}-{m['espec_ic'][1]:.3f}",
                    "precisao": round(m["precisao"], 3),
                    "acordado_caminhada": round(fracao_acordado(linhas, {"D01", "D02"}), 3),
                }
            )
            print(linhas_csv[-1])
    with open(RESULTADOS / "tabela_final.csv", "w", newline="", encoding="utf-8") as f:
        escritor = csv.DictWriter(f, fieldnames=list(linhas_csv[0]))
        escritor.writeheader()
        escritor.writerows(linhas_csv)

    for nome, linhas in configuracoes:
        with open(RESULTADOS / f"atividades_diarias_{nome}.csv", "w", newline="", encoding="utf-8") as f:
            escritor = csv.writer(f)
            escritor.writerow(["atividade", "ensaios", "falso_nivel1", "falso_nivel2", "taxa_n1_ic95"])
            for a in sorted({l["atividade"] for l in linhas if not l["queda"]}):
                g = [l for l in linhas if l["atividade"] == a]
                n1 = sum(l["nivel"] >= 1 for l in g)
                ic = wilson(n1, len(g))
                escritor.writerow([a, len(g), n1, sum(l["nivel"] == 2 for l in g), f"{ic[0]:.3f}-{ic[1]:.3f}"])
                if nome != "partida":
                    print(a, len(g), "n1", n1, "n2", sum(l["nivel"] == 2 for l in g))


def main():
    nucleo = compilar_nucleo()
    _, teste = separar_por_sujeito(carregar_ensaios(Path(sys.argv[1])))
    partida = avaliar_conjunto(nucleo, teste, PARTIDA)
    escolhido = avaliar_conjunto(nucleo, teste, ESCOLHIDO)
    com_postura = avaliar_conjunto(nucleo, teste, COM_POSTURA)
    tabela_final(partida, escolhido, com_postura)
    figura_compromisso()
    figura_por_tipo(partida, escolhido)


if __name__ == "__main__":
    main()
