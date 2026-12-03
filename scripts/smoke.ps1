param(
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

function Assert-Import($Run) {
    Assert-That ($Run.status -eq 'succeeded') "Сбой импорта $($Run.import_id) — $($Run.error)"
    Assert-That ($Run.source_rows -eq 14936 -and $Run.stored_rows -eq 14936) 'Не совпал итог по строкам'
    Assert-That ($Run.report.files.Count -eq 14) 'Не совпало число источников'
    Assert-That (@($Run.report.files | Where-Object { $_.filename.EndsWith('.csv') }).Count -eq 13) 'Ожидалось 13 CSV'
    Assert-That (@($Run.report.files | Where-Object { $_.sheet -eq 'dsv' -and $_.stored_rows -eq 54 }).Count -eq 1) 'Не совпал результат по XLSX'
    Assert-That (@($Run.report.files | Where-Object { $_.filename -like 'calypso_vtb_securities_positions_*' -and $_.stored_rows -eq 1948 }).Count -eq 1) 'Не совпал результат по общим позициям'
    Assert-That (@($Run.report.files | Where-Object { $_.filename -like 'calypso_trade_*' }).Count -eq 2) 'Ожидались обе выгрузки сделок'
    Assert-That (@($Run.report.files | Where-Object { $_.filename -like 'calypso_mrm_qrm_pao_check_livetrades_*' }).Count -eq 2) 'Ожидались обе выгрузки контрольного отчёта'
    Assert-That (@($Run.report.skipped_files | Where-Object { $_.path -like '*Книга1.xlsx' }).Count -eq 1) 'Каталог отсутствует в списке пропусков'
    $id = [guid]$Run.import_id
    $sql = "SELECT f.path, coalesce(f.sheet, ''), count(r.row_number) FROM imported_files f LEFT JOIN imported_rows r ON (r.run_id, r.path) = (f.run_id, f.path) WHERE f.run_id = '$id' GROUP BY f.path, f.sheet;"
    $actual = @($sql | docker compose -p $Project exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atq -v ON_ERROR_STOP=1')
    Assert-That ($LASTEXITCODE -eq 0 -and $actual.Count -eq 14) 'SQL-запрос не подтвердил состав источников'
    foreach ($file in $Run.report.files) {
        Assert-That ($file.source_rows -eq $file.stored_rows) "Количество строк отличается в $($file.path)"
        Assert-That ($actual -contains "$($file.path)|$($file.sheet)|$($file.stored_rows)") "SQL-сверка не совпала для $($file.path)"
    }
}

$health = Invoke-RestMethod "$BaseUrl/health"
Assert-That ($health.database -eq 'available') 'PostgreSQL недоступен'
$ids = @()
for ($i = 0; $i -lt 2; $i++) {
    $response = Invoke-WebRequest $api -Method Post
    Assert-That ($response.StatusCode -eq 202) 'Ожидался HTTP 202'
    $id = [guid](($response.Content | ConvertFrom-Json).import_id)
    $ids += $id
    Assert-Import (Wait-Import $id)
    Write-Output "PASS $id (14 936 строк в PostgreSQL)"
}
Assert-That ($ids[0] -ne $ids[1]) 'Новый импорт получил прежний UUID'
Assert-Import (Wait-Import $ids[0])

$unknown = Invoke-WebRequest "$api/00000000-0000-0000-0000-000000000000" -SkipHttpErrorCheck
Assert-That ($unknown.StatusCode -eq 404) 'Ожидался HTTP 404'
