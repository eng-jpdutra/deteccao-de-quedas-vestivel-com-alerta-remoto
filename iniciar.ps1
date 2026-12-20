# Liga o detector de quedas no computador da casa: o mesmo que abrir o iniciar.bat.
#
# O QUE FAZ, na ordem:
#   1. acha o Python 3 (se faltar, oferece instalar pelo winget);
#   2. na primeira vez, cria um ambiente proprio (.venv) e instala as bibliotecas
#      do gateway/requirements.txt; depois, so reinstala se esse arquivo mudar;
#   3. confere o gateway/segredos.py e o Bluetooth;
#   4. poe o servidor da VPS no estado certo para o modo escolhido;
#   5. abre a ponte (ou o gateway) e o painel no navegador.
#
# POR QUE EXISTE: ligar o sistema exigia lembrar varios comandos e uma ordem. O
# gateway.py e o servidor da VPS nao podem rodar juntos, porque disputam o mesmo
# bot do Telegram, e esquecer o servidor desligado deixava os cuidadores sem o
# aviso de "casa sem contato". Com o script, qualquer computador com Bluetooth
# e Windows vira o "computador da casa".
#
# Uso: .\iniciar.ps1                  pergunta o modo
#      .\iniciar.ps1 -Modo nuvem      ponte.py aqui e servidor na VPS (uso normal)
#      .\iniciar.ps1 -Modo local      so o gateway.py, para a bancada: desliga o
#                                     servidor da VPS e o religa ao sair (Ctrl+C)
#      -SemNavegador                  nao abre o painel
#
# Para ligar ou desligar o servidor da VPS, o script usa a chave SSH em
# ~\.ssh\detector_vps. Num computador sem ela, o modo nuvem funciona do mesmo
# jeito (o servidor fica sempre ligado); so o modo local exige a chave.
param(
    [ValidateSet('', 'nuvem', 'local')][string]$Modo = '',
    [switch]$SemNavegador
)

$raiz = $PSScriptRoot
$pastaGateway = Join-Path $raiz 'gateway'
$pastaVenv = Join-Path $raiz '.venv'
$pythonVenv = Join-Path $pastaVenv 'Scripts\python.exe'
$chaveVps = Join-Path $HOME '.ssh\detector_vps'

# O PowerShell 5.1 pode tentar TLS antigo; o Caddy da VPS exige 1.2 ou mais novo.
[Net.ServicePointManager]::SecurityProtocol =
    [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

function Write-Etapa([string]$texto) { Write-Host "`n== $texto" -ForegroundColor Cyan }
function Write-Certo([string]$texto) { Write-Host "   $texto" -ForegroundColor Green }
function Write-Aviso([string]$texto) { Write-Host "   $texto" -ForegroundColor Yellow }
function Stop-ComErro([string]$texto) {
    Write-Host "`n   $texto" -ForegroundColor Red
    exit 1
}

# Acha um Python 3 de verdade. O "python" de WindowsApps e so um atalho para a
# Microsoft Store e nao serve. Devolve o comando e os argumentos iniciais.
function Find-Python {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 -c "import sys" *> $null
        if ($LASTEXITCODE -eq 0) { return , @('py', '-3') }
    }
    $comando = Get-Command python -ErrorAction SilentlyContinue
    if ($comando -and $comando.Source -notlike '*WindowsApps*') { return , @($comando.Source) }
    return $null
}

# Le uma constante de texto do settings.py, como URL_SERVIDOR = "https://...".
function Read-Configuracao([string]$nome) {
    $texto = Get-Content (Join-Path $pastaGateway 'settings.py') -Raw
    if ($texto -match "(?m)^$nome\s*=\s*[`"']?([^`"'\s#]+)") { return $Matches[1] }
    return $null
}

# Roda um comando na VPS pela chave SSH. Devolve $true se deu certo.
function Invoke-Vps([string]$comando) {
    if (-not (Test-Path $chaveVps)) { return $false }
    if (-not (Get-Command ssh -ErrorAction SilentlyContinue)) { return $false }
    & ssh -i $chaveVps -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new `
        "root@$hostVps" $comando | Out-Host
    return ($LASTEXITCODE -eq 0)
}

# O servidor responde pela internet? A pagina de login so abre com ele no ar
# (com o servico parado, o Caddy devolve 502).
function Test-Servidor {
    try {
        $resposta = Invoke-WebRequest "$urlServidor/login" -UseBasicParsing -TimeoutSec 10
        return ($resposta.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Start-ServidorVps {
    if (-not (Invoke-Vps 'systemctl start detector-servidor')) { return $false }
    for ($tentativa = 0; $tentativa -lt 10; $tentativa++) {
        Start-Sleep -Seconds 2
        if (Test-Servidor) { return $true }
    }
    return $false
}

$Host.UI.RawUI.WindowTitle = 'Detector de quedas'
Write-Host 'Detector de quedas: computador da casa' -ForegroundColor White

# --- Modo ---
if ($Modo -eq '') {
    Write-Host ''
    Write-Host '  1) Nuvem: ponte neste computador e servidor na VPS (uso normal)'
    Write-Host '  2) Local: so este computador, sem a VPS (bancada e medicoes)'
    $escolha = Read-Host '  Escolha [1]'
    $Modo = if ($escolha.Trim() -eq '2') { 'local' } else { 'nuvem' }
}
$programa = if ($Modo -eq 'nuvem') { 'ponte.py' } else { 'gateway.py' }

# --- Ja ha uma ponte ou um gateway aberto? Dois disputariam a placa. ---
$abertos = Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'py.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match '(ponte|gateway)\.py' }
if ($abertos) {
    Stop-ComErro ("Ja ha uma ponte ou um gateway aberto neste computador (processo " +
        (($abertos | ForEach-Object ProcessId) -join ', ') + "). Feche-o antes, com Ctrl+C na janela dele.")
}

# --- 1. Python ---
Write-Etapa 'Python'
if (Test-Path $pythonVenv) {
    Write-Certo ('Ambiente pronto: ' + (& $pythonVenv --version))
} else {
    $python = Find-Python
    if (-not $python) {
        Write-Aviso 'Python 3 nao encontrado neste computador.'
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            $resposta = Read-Host '   Instalar agora pelo winget (Python 3.14, so para este usuario)? [s/N]'
            if ($resposta -match '^[sS]') {
                & winget install -e --id Python.Python.3.14 --scope user `
                    --accept-package-agreements --accept-source-agreements
                Write-Aviso 'Se a instalacao terminou bem, feche esta janela e abra o iniciar.bat de novo.'
                exit 0
            }
        }
        Stop-ComErro ('Instale o Python 3 por https://www.python.org/downloads/ , marcando ' +
            '"Add python.exe to PATH", e abra o iniciar.bat de novo.')
    }
    Write-Etapa 'Criando o ambiente do Python em .venv (so na primeira vez)'
    $argumentos = @($python | Select-Object -Skip 1)
    & $python[0] @argumentos -m venv $pastaVenv
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $pythonVenv)) { Stop-ComErro 'Nao consegui criar o .venv.' }
    Write-Certo (& $pythonVenv --version)
}

# --- 2. Bibliotecas: reinstala so quando o requirements.txt muda ---
$requisitos = Join-Path $pastaGateway 'requirements.txt'
$marca = Join-Path $pastaVenv 'requisitos.sha256'
$impressao = (Get-FileHash $requisitos -Algorithm SHA256).Hash
$instalada = if (Test-Path $marca) { (Get-Content $marca -Raw).Trim() } else { '' }
if ($instalada -ne $impressao) {
    Write-Etapa 'Instalando as bibliotecas (precisa de internet; leva um minuto)'
    & $pythonVenv -m pip install --disable-pip-version-check --quiet -r $requisitos
    if ($LASTEXITCODE -ne 0) { Stop-ComErro 'A instalacao das bibliotecas falhou. Confira a internet e tente de novo.' }
    Set-Content $marca $impressao -Encoding Ascii
    Write-Certo 'Bibliotecas instaladas.'
}

# --- 3. Segredos e Bluetooth ---
Write-Etapa 'Configuracao'
$arquivoSegredos = Join-Path $pastaGateway 'segredos.py'
if (-not (Test-Path $arquivoSegredos)) {
    Stop-ComErro ('Falta o gateway\segredos.py. Ele fica fora do git, de proposito: copie o do ' +
        'notebook para a pasta gateway deste computador (por pendrive, nao por e-mail).')
}
$segredos = Get-Content $arquivoSegredos -Raw
$segredoNecessario = if ($Modo -eq 'nuvem') { 'TOKEN_PONTE' } else { 'TOKEN' }
if ($segredos -notmatch "(?m)^\s*$segredoNecessario\s*=") {
    Stop-ComErro "O gateway\segredos.py nao tem o $segredoNecessario, que o modo $Modo precisa."
}
Write-Certo "segredos.py com o $segredoNecessario."

$radios = @(Get-PnpDevice -Class Bluetooth -Status OK -ErrorAction SilentlyContinue)
if ($radios.Count -eq 0) {
    Write-Aviso 'Nenhum Bluetooth ativo encontrado. Ligue o adaptador USB e confira se o Bluetooth'
    Write-Aviso 'esta ligado em Configuracoes > Bluetooth e dispositivos.'
} else {
    Write-Certo 'Bluetooth presente. Se aparecer "Bluetooth radio is not powered on", ligue-o nas Configuracoes.'
}

# --- 4. Servidor da VPS ---
$urlServidor = Read-Configuracao 'URL_SERVIDOR'
if (-not $urlServidor) { Stop-ComErro 'Nao achei o URL_SERVIDOR no gateway\settings.py.' }
$hostVps = ([Uri]$urlServidor).Host
# Nome do sslip.io ("203-0-113-9.sslip.io"): o SSH vai direto ao IP, ja conhecido.
if ($hostVps -match '^(\d+)-(\d+)-(\d+)-(\d+)\.sslip\.io$') {
    $hostVps = "$($Matches[1]).$($Matches[2]).$($Matches[3]).$($Matches[4])"
}

if ($Modo -eq 'nuvem') {
    Write-Etapa "Servidor na nuvem ($urlServidor)"
    if (Test-Servidor) {
        Write-Certo 'No ar.'
    } elseif (Test-Path $chaveVps) {
        Write-Aviso 'Fora do ar. Ligando pela chave SSH...'
        if (Start-ServidorVps) { Write-Certo 'Ligado.' }
        else { Write-Aviso 'Nao respondeu. A ponte guarda os eventos e os entrega quando ele voltar.' }
    } else {
        Write-Aviso 'Nao respondeu, e este computador nao tem a chave da VPS para liga-lo.'
        Write-Aviso 'A ponte guarda os eventos e os entrega quando ele voltar. Confira a internet.'
    }
    $painel = $urlServidor
} else {
    Write-Etapa 'Desligando o servidor da nuvem (ele e o gateway local disputariam o bot do Telegram)'
    if (-not (Test-Path $chaveVps)) {
        Stop-ComErro "Este computador nao tem a chave da VPS ($chaveVps). Sem ela, use o modo nuvem."
    }
    if (-not (Invoke-Vps 'systemctl stop detector-servidor')) {
        Stop-ComErro 'Nao consegui desligar o servidor da VPS. Confira a internet, ou use o modo nuvem.'
    }
    Write-Certo 'Desligado. Ele sera religado quando o gateway fechar.'
    $porta = Read-Configuracao 'PORTA_PAINEL'
    $painel = "http://127.0.0.1:$(if ($porta) { $porta } else { 5000 })"
}

# --- 5. Ponte ou gateway ---
if (-not $SemNavegador) {
    # Espera o programa subir: o painel local so existe depois que o gateway abre.
    Start-Process powershell -WindowStyle Hidden -ArgumentList @(
        '-NoProfile', '-Command', "Start-Sleep -Seconds 5; Start-Process '$painel'")
}
Write-Etapa "Abrindo o $programa. Painel: $painel"
Write-Host '   Para encerrar: Ctrl+C nesta janela.' -ForegroundColor White
Write-Host ''

try {
    & $pythonVenv (Join-Path $pastaGateway $programa)
} finally {
    # Roda tambem no Ctrl+C. Fechar a janela no X pula esta parte: nesse caso, o
    # proximo inicio no modo nuvem religa o servidor.
    if ($Modo -eq 'local') {
        Write-Etapa 'Religando o servidor da nuvem'
        if (Start-ServidorVps) {
            Write-Certo 'Ligado.'
        } else {
            Write-Aviso 'Nao consegui. Religue com:'
            Write-Aviso "ssh -i ~/.ssh/detector_vps root@$hostVps systemctl start detector-servidor"
        }
    }
}
