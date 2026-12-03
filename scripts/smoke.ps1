param(
    [Parameter(Mandatory)][string]$DataDir,
    [string]$BaseUrl = "http://127.0.0.1:8080",
    [string]$Project = "market-risk"
)
$ErrorActionPreference = 'Stop'
$api = "$BaseUrl/api/imports"

function Assert-That($Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

function Wait-Import([guid]$Id) {
    for ($i = 0; $i -lt 100; $i++) {
        $run = Invoke-RestMethod "$api/$Id"
        if ($run.status -in @('succeeded', 'failed')) { return $run }
        Start-Sleep -Milliseconds 300
    }
    throw "Импорт $Id не завершился"
}

function Assert-Import($Run, $Target, [int]$ExpectedRows) {
    Assert-That ($Run.status -eq 'succeeded') "Сбой импорта $($Run.import_id) — $($Run.error)"
    Assert-That ($Run.process_id -eq $Target.id) 'Не совпало направление'
    Assert-That ($Run.source_rows -eq $ExpectedRows -and $Run.stored_rows -eq $ExpectedRows) 'Не совпал итог по строкам'
    Assert-That ($Run.report.files.Count -eq $Target.required_files.Count) 'Не совпало число источников'
    $id = [guid]$Run.import_id
    $sql = "SELECT f.path, coalesce(f.sheet, ''), count(r.row_number) FROM imported_files f LEFT JOIN imported_rows r ON (r.run_id, r.path) = (f.run_id, f.path) WHERE f.run_id = '$id' GROUP BY f.path, f.sheet;"
    $actual = @($sql | docker compose -p $Project exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atq -v ON_ERROR_STOP=1')
    Assert-That ($LASTEXITCODE -eq 0 -and $actual.Count -eq $Target.required_files.Count) 'SQL-запрос не подтвердил состав источников'
    foreach ($file in $Run.report.files) {
        Assert-That ($file.filename -cin $Target.required_files -and $file.input_path -ceq $file.filename) "Неожиданный файл $($file.path)"
        Assert-That ($file.source_rows -eq $file.stored_rows) "Количество строк отличается в $($file.path)"
        Assert-That ($actual -contains "$($file.path)|$($file.sheet)|$($file.stored_rows)") "SQL-сверка не совпала для $($file.path)"
    }
    $remaining = "SELECT count(*) FROM import_uploads WHERE run_id = '$id';" |
        docker compose -p $Project exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atq -v ON_ERROR_STOP=1'
    Assert-That ($LASTEXITCODE -eq 0 -and $remaining -eq '0') 'Промежуточные файлы остались в PostgreSQL'
}

$health = Invoke-RestMethod "$BaseUrl/health"
Assert-That ($health.database -eq 'available') 'PostgreSQL недоступен'
$targets = Invoke-RestMethod "$api/targets"
Assert-That ($targets.Count -eq 3) 'Ожидались три направления'
$curl = (Get-Command curl -CommandType Application).Source
$expected = @{limits = @(7, 8785); prudential = @(8, 8099); case3 = @(14, 14936)}
$dataFiles = Get-ChildItem -LiteralPath $DataDir -File -Recurse
$ids = @{}
foreach ($target in $targets) {
    Assert-That ($expected.ContainsKey($target.id) -and $target.required_files.Count -eq $expected[$target.id][0]) 'Неверный манифест'
    $files = foreach ($name in $target.required_files) {
        $candidates = @($dataFiles | Where-Object {$_.Name -ceq $name})
        Assert-That ($candidates.Count -eq 1) "Тест ожидает ровно один файл $name"
        $candidates[0]
    }
    $form = @('--form', "target=$($target.id)")
    foreach ($file in $files) {
        $form += @('--form', ('files=@"{0}"' -f ($file.FullName -replace '\\', '/')))
    }
    $response = @(& $curl --silent --show-error --write-out '\n%{http_code}' @form $api)
    Assert-That ($LASTEXITCODE -eq 0 -and $response[-1] -eq '202') "Ожидался HTTP 202: $response"
    $id = [guid](($response[0] | ConvertFrom-Json).import_id)
    $ids[$target.id] = $id
    Assert-Import (Wait-Import $id) $target $expected[$target.id][1]
    Write-Output "PASS $($target.id) $id ($($expected[$target.id][1]) строк в PostgreSQL)"
}
$history = Invoke-RestMethod $api
foreach ($id in $ids.Values) {
    Assert-That ($history.id -contains [string]$id) "Запуск $id недоступен в истории"
}
Assert-That (@($ids.Values | Sort-Object -Unique).Count -eq $targets.Count) 'Запуски получили один UUID'

$incomplete = Invoke-WebRequest $api -Method Post -Form @{target = 'limits'} -SkipHttpErrorCheck
Assert-That ($incomplete.StatusCode -eq 422) 'Неполный комплект должен получить HTTP 422'
$validation = ($incomplete.Content | ConvertFrom-Json).detail
Assert-That ($validation -like '*calypso_repo_trades_202610271218.csv*') 'В ошибке отсутствует имя обязательного файла'

$unknown = Invoke-WebRequest "$api/00000000-0000-0000-0000-000000000000" -SkipHttpErrorCheck
Assert-That ($unknown.StatusCode -eq 404) 'Ожидался HTTP 404'
