# Compila ou grava o firmware pela linha de comando, com as ferramentas do
# ModusToolbox. A aplicacao fica em firmware/ e as bibliotecas em mtb_shared/.
# O caminho do repositorio nao pode ter espacos: o make do ModusToolbox quebra.
#
# Uso: .\firmware.ps1 build | program
#      -Medicao 1          build de teste com a instrumentacao (2 = com log bruto)
#      -SemDeepSleep       build de teste que proibe o Deep Sleep, para comparar
#      -SemWatchdog        build sem watchdog, para depurar com breakpoints
#      -TesteWatchdog      build de teste que simula um travamento 30 s apos o boot
#      -TesteTravaQueda    build de teste que bloqueia a tarefa de queda 30 s apos o boot
#      -TesteSensor        build de teste que simula o BMI160 mudo de 30 s a 90 s apos o boot
#      -TesteSemMovimento  build de teste que avisa o detector parado depois de 2 min (e nao 1 h)
#      -TesteFalha         build de teste que provoca uma falha de hardware 30 s apos o boot (caixa-preta)
#      -TesteWatchdogLimite 1  alimenta o watchdog 30 s apos o boot no valor critico do contador
#                              (1 = funcao corrigida, a placa segue; 2 = funcao da HAL, a placa reinicia)
#      -SemCaixaPreta      build de comparacao sem a caixa-preta (como era antes dela)
#      -SemTickless        build de diagnostico sem o modo tickless do FreeRTOS (sem Deep Sleep)
#      -Tela              liga a tela de status no E-INK (firmware/src/tela.c)
#      -RotuloConsumo 1|2 placa fixa na tela para as fotos do consumo (liga a tela):
#                         1 = firmware anterior, 2 = firmware final
param(
    [ValidateSet('build', 'program')][string]$Acao = 'build',
    [ValidateSet(0, 1, 2)][int]$Medicao = 0,
    [switch]$SemDeepSleep,
    [switch]$SemWatchdog,
    [switch]$TesteWatchdog,
    [switch]$TesteTravaQueda,
    [switch]$TesteSensor,
    [switch]$TesteSemMovimento,
    [switch]$TesteFalha,
    [ValidateSet(0, 1, 2)][int]$TesteWatchdogLimite = 0,
    [switch]$SemCaixaPreta,
    [switch]$SemTickless,
    [switch]$Tela,
    [ValidateSet(0, 1, 2)][int]$RotuloConsumo = 0
)

$opcoes = "MEDICAO=$Medicao"
if ($SemDeepSleep) { $opcoes += ' SEM_DEEPSLEEP=1' }
if ($SemWatchdog) { $opcoes += ' SEM_WATCHDOG=1' }
if ($TesteWatchdog) { $opcoes += ' TESTE_WATCHDOG=1' }
if ($TesteTravaQueda) { $opcoes += ' TESTE_TRAVA_QUEDA=1' }
if ($TesteSensor) { $opcoes += ' TESTE_SENSOR=1' }
if ($TesteSemMovimento) { $opcoes += ' TESTE_SEM_MOVIMENTO=1' }
if ($TesteFalha) { $opcoes += ' TESTE_FALHA=1' }
if ($TesteWatchdogLimite -gt 0) { $opcoes += " TESTE_WDT_LIMITE=$TesteWatchdogLimite" }
if ($SemCaixaPreta) { $opcoes += ' SEM_CAIXA_PRETA=1' }
if ($SemTickless) { $opcoes += ' SEM_TICKLESS=1' }
# Sempre explicito: sem -Tela, grava sem a tela, mesmo com TELA?=1 no Makefile
# (aquela chave e para o Eclipse).
if ($Tela -or $RotuloConsumo -gt 0) { $opcoes += ' TELA=1' } else { $opcoes += ' TELA=0' }
if ($RotuloConsumo -gt 0) { $opcoes += " ROTULO_CONSUMO=$RotuloConsumo" }

$aplicacao = Join-Path $PSScriptRoot 'firmware'
if ($aplicacao -match ' ') {
    Write-Error "O caminho '$aplicacao' tem espacos, e o make do ModusToolbox nao os aceita. Mova o repositorio."
    exit 1
}
$ferramentas = 'C:/Infineon/Tools/ModusToolbox/tools_3.8'
$env:CY_TOOLS_PATHS = $ferramentas
$bash = "$ferramentas/modus-shell/bin/bash.exe"
$pasta = (& $bash --login -c "cygpath -u '$($aplicacao -replace '\\', '/')'").Trim()
& $bash --login -c "cd '$pasta' && make $Acao -j8 $opcoes"
exit $LASTEXITCODE
