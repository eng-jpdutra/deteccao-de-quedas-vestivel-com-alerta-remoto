# Monta o pacote que vai para a VPS: so o codigo do gateway e os arquivos desta
# pasta. Ficam de fora, de proposito, o segredos.py, o banco, os logs e o cadastro
# da pessoa: sao dados deste computador, e a VPS cria os dela.
#
# Uso: .\implantacao\empacotar.ps1        (gera detector-servidor.zip na raiz)
$raiz = Split-Path $PSScriptRoot -Parent
$temp = Join-Path ([IO.Path]::GetTempPath()) ("detector-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory "$temp\gateway", "$temp\implantacao" | Out-Null

Get-ChildItem "$raiz\gateway\*" -File -Include *.py, *.html, requirements.txt |
    Where-Object { $_.Name -notin 'segredos.py', 'secrets.py' -and $_.Name -notlike 'test_*' } |
    Copy-Item -Destination "$temp\gateway"
Copy-Item "$raiz\implantacao\instalar.sh", "$raiz\implantacao\Caddyfile", "$raiz\implantacao\detector-servidor.service" "$temp\implantacao"

# Os scripts do Linux nao podem levar fim de linha do Windows.
foreach ($arquivo in Get-ChildItem "$temp\implantacao") {
    $texto = [IO.File]::ReadAllText($arquivo.FullName) -replace "`r`n", "`n"
    [IO.File]::WriteAllText($arquivo.FullName, $texto, (New-Object Text.UTF8Encoding $false))
}

$zip = Join-Path $raiz 'detector-servidor.zip'
if (Test-Path $zip) { Remove-Item $zip }
# O Compress-Archive do Windows PowerShell grava os caminhos com barra invertida,
# que o unzip do Linux so aceita com aviso; aqui eles vao com a barra normal.
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
$pacote = [IO.Compression.ZipFile]::Open($zip, 'Create')
foreach ($arquivo in Get-ChildItem $temp -Recurse -File) {
    $nome = $arquivo.FullName.Substring($temp.Length + 1) -replace '\\', '/'
    [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($pacote, $arquivo.FullName, $nome) | Out-Null
}
$pacote.Dispose()
Remove-Item $temp -Recurse -Force
"Pacote: $zip"
(Get-ChildItem $zip).Length.ToString('N0') + ' bytes'
