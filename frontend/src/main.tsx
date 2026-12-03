import { KeyboardEvent, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import "./style.css";

type Status = "pending" | "running" | "succeeded" | "failed";
type ImportFile = {
  path: string; filename: string; input_path: string | null; directions: string[];
  sheet: string | null; range: string | null; source_rows: number | null;
  stored_rows: number; error: string | null;
};
type Report = {
  files: ImportFile[];
  skipped_files: { path: string; reason: string }[];
  catalog_gaps: { name: string; direction: string; reason: string }[];
};
type ImportDetail = {
  import_id: string; status: Status; error: string | null; report: Report | null;
  started_at: string | null; finished_at: string | null; source_rows: number | null; stored_rows: number;
};
type HistoryEntry = { id: string; status: Status; created_at: string };
type Tab = "import" | "check";

const labels: Record<Status, string> = {
  pending: "В очереди", running: "Импортируется", succeeded: "Завершён", failed: "Ошибка",
};
const active = (status: Status) => status === "pending" || status === "running";
const number = new Intl.NumberFormat("ru-RU");
const formatCount = (value: number | null) => value === null ? "—" : number.format(value);
const formatDate = (value: string | null) => value ? new Date(value).toLocaleString("ru-RU") : "—";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, { ...init, signal: AbortSignal.timeout(12000) });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : "Ошибка запроса (HTTP " + response.status + ")");
  }
  return response.json();
}

function ImportReport({ run }: { run: ImportDetail }) {
  const report = run.report;
  if (!report) return null;
  return <>
    {run.status === "succeeded" && <p className="success" role="status">
      <strong>Перенос подтверждён в PostgreSQL.</strong>{" "}
      Сверены координаты и значения всех {formatCount(run.stored_rows)} строк из {report.files.length} файлов.
    </p>}
    <div className="table-scroll"><table aria-label="Сверка записей по файлам">
      <thead><tr>
        <th scope="col">Направление</th><th scope="col">Файл</th><th scope="col">Лист</th>
        <th scope="col" className="count">В источнике</th><th scope="col" className="count">В PostgreSQL</th>
        <th scope="col">Причина расхождения</th>
      </tr></thead>
      <tbody>{report.files.map(file => <tr key={file.path}>
        <td>{file.directions.join(" и ")}</td>
        <td title={file.input_path ?? file.path}>{file.filename}</td>
        <td>{file.sheet ?? "—"}{file.range && <small className="range">{file.range}</small>}</td>
        <td className="count">{formatCount(file.source_rows)}</td>
        <td className="count">{formatCount(file.stored_rows)}</td>
        <td>{file.error ?? (run.status === "failed" ? "Импорт запуска отменён" : "—")}</td>
      </tr>)}</tbody>
      <tfoot><tr><th scope="row" colSpan={3}>Итого</th>
        <td className="count">{formatCount(run.source_rows)}</td>
        <td className="count">{formatCount(run.stored_rows)}</td><td></td>
      </tr></tfoot>
    </table></div>
    {!!report.skipped_files.length && <div className="diagnostics">
      <h3>Пропущенные файлы</h3>
      <ul>{report.skipped_files.map(file => <li key={file.path}><strong>{file.path}</strong> · {file.reason}</li>)}</ul>
    </div>}
    {!!report.catalog_gaps.length && <div className="diagnostics">
      <h3>Известные пробелы по каталогу</h3>
      <ul>{report.catalog_gaps.map(gap => <li key={gap.name}><strong>{gap.name}</strong> · {gap.direction}. {gap.reason}.</li>)}</ul>
    </div>}
  </>;
}

function App() {
  const [tab, setTab] = useState<Tab>("import");
  const [history, setHistory] = useState<HistoryEntry[] | null>(null);
  const [importId, setImportId] = useState(new URLSearchParams(location.search).get("run") || "");
  const [detail, setDetail] = useState<ImportDetail | null>(null);
  const [launchError, setLaunchError] = useState("");
  const [runError, setRunError] = useState("");
  const [historyError, setHistoryError] = useState("");
  const [sending, setSending] = useState(false);
  const [historyRevision, refreshHistory] = useState(0);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    let closed = false;
    request<{ items: HistoryEntry[] }>("/api/v1/runs?process_id=case3&limit=20").then(data => {
      if (closed) return;
      setHistory(data.items);
      setHistoryError("");
    }).catch(error => { if (!closed) setHistoryError(error.message); });
    return () => { closed = true; };
  }, [historyRevision]);

  useEffect(() => {
    if (!importId) return;
    let closed = false;
    let timer: ReturnType<typeof setTimeout>;
    let wasActive = false;
    async function poll() {
      try {
        const run = await request<ImportDetail>("/api/imports/" + encodeURIComponent(importId));
        if (closed) return;
        setDetail(run);
        setRunError("");
        if (active(run.status)) {
          wasActive = true;
          timer = setTimeout(poll, 600);
        } else {
          refreshHistory(value => value + 1);
        }
      } catch (error) {
        if (closed) return;
        setRunError(error instanceof Error ? error.message : "Не удалось открыть импорт");
        if (wasActive) timer = setTimeout(poll, 1500);
      }
    }
    void poll();
    return () => { closed = true; clearTimeout(timer); };
  }, [importId, retry]);

  function openRun(id: string) {
    if (id === importId) return;
    setDetail(null);
    setRunError("");
    setImportId(id);
    const url = new URL(location.href);
    url.searchParams.set("run", id);
    window.history.replaceState(null, "", url);
  }

  async function launch() {
    setSending(true);
    setLaunchError("");
    try {
      const result = await request<{ import_id: string }>("/api/imports", { method: "POST" });
      openRun(result.import_id);
      refreshHistory(value => value + 1);
    } catch (error) {
      setLaunchError(error instanceof Error ? error.message : "Не удалось запустить импорт");
    } finally {
      setSending(false);
    }
  }

  function onTabKey(event: KeyboardEvent<HTMLButtonElement>) {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const target = event.key === "Home" ? "import" : event.key === "End" ? "check" : tab === "import" ? "check" : "import";
    setTab(target);
    document.getElementById("tab-" + target)?.focus();
  }

  return <main>
    <h1>Оркестратор процессов рыночного риска</h1>
    <div className="tabs" role="tablist" aria-label="Работа с данными">
      <button id="tab-import" role="tab" aria-selected={tab === "import"} aria-controls="panel-import"
        tabIndex={tab === "import" ? 0 : -1} onClick={() => setTab("import")} onKeyDown={onTabKey}>Импорт данных</button>
      <button id="tab-check" role="tab" aria-selected={tab === "check"} aria-controls="panel-check"
        tabIndex={tab === "check" ? 0 : -1} onClick={() => setTab("check")} onKeyDown={onTabKey}>Проверка корректности данных</button>
    </div>
    <div id="panel-import" role="tabpanel" aria-labelledby="tab-import" hidden={tab !== "import"}>
      <section aria-labelledby="launch-title">
        <div className="heading">
          <div>
            <h2 id="launch-title">Новый импорт</h2>
            <p className="muted">Полный комплект кейса 3 · Лимиты и пруденциальный рыночный риск</p>
          </div>
          <button className="primary" type="button" disabled={sending || (!!importId && !runError && (!detail || active(detail.status)))}
            onClick={() => void launch()}>{sending ? "Запускаем…" : "Импортировать"}</button>
        </div>
        {launchError && <p role="alert" className="error">{launchError}</p>}
      </section>

      {importId && <section aria-labelledby="result-title">
        <div className="heading"><h2 id="result-title">Результат импорта</h2>
          {detail && <strong className={"status " + detail.status} role="status">{labels[detail.status]}</strong>}
        </div>
        <p className="uuid">{importId}</p>
        {runError && <p role="alert" className="error">{runError}{" "}
          <button className="link" onClick={() => setRetry(value => value + 1)}>Повторить запрос</button></p>}
        {!detail && !runError && <p role="status">Загружаем результат…</p>}
        {detail && <>
          <dl className="timing">
            <div><dt>Начало</dt><dd>{formatDate(detail.started_at)}</dd></div>
            <div><dt>Завершение</dt><dd>{formatDate(detail.finished_at)}</dd></div>
          </dl>
          {detail.error && <p role="alert" className="error">{detail.error} Сохранено строк: {formatCount(detail.stored_rows)}.</p>}
          <ImportReport run={detail} />
        </>}
      </section>}

      <section aria-labelledby="history-title">
        <div className="heading"><h2 id="history-title">Последние импорты</h2>
          <button onClick={() => refreshHistory(value => value + 1)}>Обновить</button>
        </div>
        {historyError && <p role="alert" className="error">{historyError}</p>}
        {!history && !historyError && <p role="status">Загружаем историю…</p>}
        {history?.length === 0 && <p>Импортов пока нет.</p>}
        {!!history?.length && <div className="table-scroll"><table>
          <thead><tr><th scope="col">Идентификатор</th><th scope="col">Дата запуска</th><th scope="col">Статус</th></tr></thead>
          <tbody>{history.map(run => <tr key={run.id}>
            <td><button className="link uuid" onClick={() => openRun(run.id)}>{run.id}</button></td>
            <td>{formatDate(run.created_at)}</td>
            <td>{labels[run.status]}</td>
          </tr>)}</tbody>
        </table></div>}
      </section>
    </div>
    <div id="panel-check" role="tabpanel" aria-labelledby="tab-check" hidden={tab !== "check"}>
      <section><p>Проверка корректности данных будет доступна на следующем этапе</p></section>
    </div>
  </main>;
}

createRoot(document.getElementById("root")!).render(<App />);
