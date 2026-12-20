"""
Arquivo   : analisar_log.py
Descricao : Transforma o log do terminal serial do build de medicao (firmware.ps1
            -Medicao 1 ou 2) nas tabelas do capitulo de resultados: latencia ate a
            tarefa de queda, jitter da amostragem de 200 Hz, tempo da notificacao BLE
            e pilha. Com MEDICAO=2, grava tambem cada analise em CSV, em mg.

Execucao  : python medicao/analisar_log.py <log.txt> [--clock 100000000] [--saida pasta]

Salve o log pelo Tera Term em File > Log. O clock efetivo aparece na linha [MED].
O log pode ter a opcao Timestamp do Tera Term ligada: o horario no comeco de cada
linha e descartado.
Uma linha [CLK] muito abaixo de clock/1000 indica que o CYCCNT para durante o sono;
nesse caso os tempos que cruzam o sono estao subestimados e isso precisa ser declarado.
"""

import argparse
import csv
import re
from pathlib import Path

LSB_POR_G = 4096
PERIODO_ESPERADO_US = 5000.0
# Horario que o Tera Term poe no comeco da linha com a opcao Timestamp, em qualquer
# dos formatos dele: "[Sat Nov 14 10:30:00.123 2026] ", "[2026-11-14 10:30:00.123] "
# ou "[00:00:01.234] ". O ":" separa o horario das etiquetas do firmware, como [E1].
HORARIO_TERA_TERM = re.compile(r"^\[[^\]]*\d:\d\d[^\]]*\]\s*")


def numeros(campos, descartados):
    """
    Converte os campos de uma linha em inteiros. Um campo com caractere estranho
    (ruido na serial, como "5036o") e descartado e contado, em vez de derrubar a
    analise inteira: um valor a menos nao muda a estatistica, um valor errado mudaria.
    """
    valores = []
    for campo in campos:
        if campo.isdigit():
            valores.append(int(campo))
        else:
            descartados.append(campo)
    return valores


def percentil(valores, p):
    """Percentil por posicao mais proxima, sem interpolar medicoes."""
    ordenados = sorted(valores)
    return ordenados[min(len(ordenados) - 1, int(p / 100 * len(ordenados)))]


def resumir(nome, valores_us):
    """Imprime uma linha de resumo; sempre como pior caso observado, nao como limite."""
    if not valores_us:
        print(f"{nome}: sem dados")
        return
    print(
        f"{nome}: n={len(valores_us)} min={min(valores_us):.1f} us "
        f"mediana={percentil(valores_us, 50):.1f} us p99={percentil(valores_us, 99):.1f} us "
        f"maximo observado={max(valores_us):.1f} us"
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("log", type=Path)
    parser.add_argument("--clock", type=int, default=None, help="Hz; padrao: o da linha [MED]")
    parser.add_argument("--saida", type=Path, default=None)
    args = parser.parse_args()

    texto = args.log.read_text(encoding="utf-8", errors="replace")
    casou = re.search(r"\[MED\].*clock (\d+) Hz", texto)
    clock = args.clock or (int(casou.group(1)) if casou else None)
    if clock is None:
        raise SystemExit("Clock nao encontrado no log; informe --clock.")
    por_us = clock / 1e6

    e1, e1_tarefa, e1_amostra, e2, ble, relogio = [], [], [], [], [], []
    pilha = {}
    analises, atual = [], []
    descartados = []
    linhas_e2_descartadas = 0
    for linha in texto.splitlines():
        linha = HORARIO_TERA_TERM.sub("", linha, count=1)
        if linha.startswith("[E1]"):
            e1 += [v / por_us for v in numeros(linha.split()[1:], descartados)]
        elif linha.startswith("[E1L]"):
            m = re.search(r"tarefa=(\d+) primeira_amostra=(\d+)", linha)
            if m:
                e1_tarefa.append(int(m.group(1)) / por_us)
                e1_amostra.append(int(m.group(2)) / por_us)
        elif linha.startswith("[E2]"):
            # O primeiro valor de cada analise e 0: nao ha periodo antes da 1a amostra.
            # Linha misturada com outra mensagem da placa ("[E2] 503 recebido pelo
            # gateway"): o numero antes da mistura tambem sai cortado, entao a linha
            # inteira fica de fora.
            campos = linha.split()[1:]
            if all(c.isdigit() for c in campos):
                e2 += [int(v) / por_us for v in campos if int(v) > 0]
            else:
                linhas_e2_descartadas += 1
        elif linha.startswith("[BLE]"):
            ciclos = numeros(linha.split("=")[1:2], descartados)
            if ciclos and ciclos[0]:
                ble.append(ciclos[0] / por_us)
        elif linha.startswith("[CLK]"):
            relogio += numeros(linha.split("=")[1:2], descartados)
        elif linha.startswith("[PILHA]"):
            m = re.match(r"\[PILHA\] (.+) prio=(\d+) livre_min_palavras=(\d+)", linha)
            if m:
                nome = m.group(1)
                livre = int(m.group(3))
                pilha[nome] = (int(m.group(2)), min(livre, pilha.get(nome, (0, livre))[1]))
        elif linha.startswith("[BRUTO]"):
            atual.append(tuple(int(v) for v in linha.split()[1:5]))
        elif linha.startswith("[FIM]") and atual:
            analises.append(atual)
            atual = []

    print(f"Clock usado: {clock} Hz")
    if descartados:
        print(f"Valores corrompidos na serial, descartados: {len(descartados)} ({', '.join(descartados[:5])})")
    if linhas_e2_descartadas:
        print(f"Linhas [E2] misturadas com outra mensagem, descartadas: {linhas_e2_descartadas}")
    if relogio:
        print(f"[CLK] ciclos por tick: min={min(relogio)} max={max(relogio)} (esperado ~{clock // 1000})")
    resumir("E1 ISR do botao -> tarefa", e1)
    resumir("E1 ISR do low-g -> tarefa", e1_tarefa)
    resumir("E1 ISR do low-g -> 1a amostra", e1_amostra)
    resumir("E2 periodo entre amostras", e2)
    if e2:
        atrasadas = sum(v > PERIODO_ESPERADO_US * 1.1 for v in e2)
        print(f"E2 periodos acima de 5,5 ms: {atrasadas} de {len(e2)}")
    resumir("Notificacao BLE dentro da analise", ble)

    if pilha:
        print("\nMinimo de pilha livre observado nesta campanha (palavras de 4 bytes):")
        for nome, (prioridade, livre) in sorted(pilha.items(), key=lambda i: -i[1][0]):
            print(f"  {nome:<20} prio={prioridade:<2} livre={livre}")

    if analises and args.saida:
        args.saida.mkdir(parents=True, exist_ok=True)
        for numero, analise in enumerate(analises, 1):
            with open(args.saida / f"analise_{numero:03d}.csv", "w", newline="", encoding="utf-8") as f:
                escritor = csv.writer(f)
                escritor.writerow(["t_ms", "x_mg", "y_mg", "z_mg", "magnitude_mg"])
                for i, x, y, z in analise:
                    mg = [v * 1000 / LSB_POR_G for v in (x, y, z)]
                    escritor.writerow([i * 5, *(round(v, 1) for v in mg), round(sum(v * v for v in mg) ** 0.5, 1)])
        print(f"\n{len(analises)} analises gravadas em {args.saida}")


if __name__ == "__main__":
    main()
