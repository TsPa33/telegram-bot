import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type Row, type Staff } from "./api";
import { Empty, Feedback, PageHeader } from "./shared";
import "./data-studio.css";

/** Data Studio: the Debian parser, the price queue and the information base, for the platform administration only.
 * Charts are small multiples, one measure per panel on its own axis: the counters differ by three orders of magnitude. */

type Hour = { hour: string; source: "measured" | "history" } & Record<string, number | string>;
const SERIES: { key: string; name: string; hint: string }[] = [
  { key: "offers", name: "Пропозиції", hint: "унікальні артикули джерела" },
  { key: "oem", name: "OEM-номери", hint: "різні номери в пропозиціях" },
  { key: "prices", name: "Збережені ціни", hint: "артикули з історією ціни" },
  { key: "price_history", name: "Історія цін", hint: "усі спостереження ціни" },
  { key: "pages", name: "Оброблені сторінки", hint: "різні сторінки каталогу" },
  { key: "catalogues_done", name: "Завершені каталоги", hint: "completed, partial, limited" },
  { key: "errors", name: "Помилки агента", hint: "з моменту запуску агента" },
];
const PERIODS = [
  { key: "1", name: "Доба", hours: 24 },
  { key: "7", name: "7 днів", hours: 168 },
  { key: "30", name: "30 днів", hours: 720 },
  { key: "90", name: "90 днів", hours: 2160 },
  { key: "all", name: "Увесь час", hours: 0 },
];
const STATES: Record<string, string> = {
  queued: "у черзі", running: "виконується", completed: "завершено", partial: "частково", limited: "обмежено",
  failed: "помилка", cancelled: "скасовано", paused: "призупинено", taken: "передано агенту", done: "виконано",
  rejected: "відхилено", expired: "не виконано вчасно",
};
const number = (v: unknown) => (typeof v === "number" ? v.toLocaleString("uk-UA") : "—");
const bytes = (v?: number | null) => (v ? (v / 1024 ** 3).toLocaleString("uk-UA", { maximumFractionDigits: 1 }) + " ГБ" : "—");
const when = (v?: string | null) => (v ? new Date(v).toLocaleString("uk-UA", { timeZone: "Europe/Kyiv" }) : "—");

function Spark({ rows, series, name }: { rows: Hour[]; series: string; name: string }) {
  const [hover, setHover] = useState<number | null>(null);
  const points = rows.filter((r) => typeof r[series] === "number");
  const W = 320, H = 96, P = 6;
  if (points.length < 2) return <p className="ds-spark-empty">Ще немає двох вимірів за період</p>;
  const values = points.map((r) => r[series] as number), min = Math.min(...values), max = Math.max(...values);
  const x = (i: number) => P + (i * (W - 2 * P)) / (points.length - 1);
  const y = (v: number) => H - P - (max === min ? (H - 2 * P) / 2 : ((v - min) * (H - 2 * P)) / (max - min));
  const path = points.map((r, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(r[series] as number).toFixed(1)}`).join("");
  const at = hover === null ? null : points[hover];
  function move(e: React.PointerEvent<SVGSVGElement>) {
    const box = e.currentTarget.getBoundingClientRect();
    const i = Math.round((((e.clientX - box.left) / box.width) * W - P) / ((W - 2 * P) / (points.length - 1)));
    setHover(Math.max(0, Math.min(points.length - 1, i)));
  }
  return (
    <div className="ds-spark">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${name}: від ${number(values[0])} до ${number(values[values.length - 1])}`}
           onPointerMove={move} onPointerLeave={() => setHover(null)}>
        <line x1={P} x2={W - P} y1={H - P} y2={H - P} className="ds-axis" />
        <path d={path} className="ds-line" />
        {points.map((r, i) => r.source === "history" ? null : <circle key={i} cx={x(i)} cy={y(r[series] as number)} r={points.length < 40 ? 3 : 0} className="ds-dot" />)}
        {at && <line x1={x(hover!)} x2={x(hover!)} y1={P} y2={H - P} className="ds-cross" />}
        {at && <circle cx={x(hover!)} cy={y(at[series] as number)} r={4} className="ds-dot ds-dot-hover" />}
      </svg>
      {at && <p className="ds-tooltip" role="status">{when(String(at.hour))}: <strong>{number(at[series])}</strong>{at.source === "history" ? " · з історії бази" : " · виміряно"}</p>}
    </div>
  );
}

function Dashboard({ agent }: { agent: string }) {
  const [period, setPeriod] = useState("7"), [shown, setShown] = useState<string[]>(SERIES.map((s) => s.key));
  const [rows, setRows] = useState<Hour[]>([]), [error, setError] = useState(""), [table, setTable] = useState(false);
  const load = useCallback(() => {
    const hours = PERIODS.find((p) => p.key === period)!.hours;
    const since = hours ? new Date(Date.now() - hours * 3600e3).toISOString().slice(0, 13) + ":00:00Z" : "";
    api(`/data-studio/agents/${agent}/metrics?since=${encodeURIComponent(since)}`).then((r) => { setRows(r.hours || []); setError(""); }).catch((e) => setError(e.message));
  }, [agent, period]);
  useEffect(() => { load(); const t = window.setInterval(load, 60_000); return () => window.clearInterval(t); }, [load]);
  const last = rows[rows.length - 1];
  return (
    <section className="cc-panel" aria-label="Динаміка бази">
      <div className="cc-panel-head"><h2>Динаміка бази</h2><p>Години до першого звіту агента взято з дат самої бази; решту виміряно. Значень, яких база не датує, немає.</p></div>
      <div className="cc-panel-body">
        <div className="ds-filters">
          <div role="group" aria-label="Період">{PERIODS.map((p) => <button key={p.key} type="button" className={"cc-button" + (p.key === period ? " cc-primary" : "")} aria-pressed={p.key === period} onClick={() => setPeriod(p.key)}>{p.name}</button>)}</div>
          <div role="group" aria-label="Показники" className="ds-toggles">{SERIES.map((s) => <label key={s.key}><input type="checkbox" checked={shown.includes(s.key)} onChange={(e) => setShown(e.target.checked ? [...shown, s.key] : shown.filter((k) => k !== s.key))} /> {s.name}</label>)}</div>
          <label className="ds-table-switch"><input type="checkbox" checked={table} onChange={(e) => setTable(e.target.checked)} /> Таблицею</label>
        </div>
        <Feedback error={error} retry={load} />
        {!rows.length && !error && <Empty title="Ще немає показників">Вони з'являться після першого звіту агента Debian.</Empty>}
        {!!rows.length && !table && (
          <div className="ds-grid">
            {SERIES.filter((s) => shown.includes(s.key)).map((s) => {
              const values = rows.filter((r) => typeof r[s.key] === "number");
              const first = values[0]?.[s.key] as number | undefined, now = values[values.length - 1]?.[s.key] as number | undefined;
              return (
                <article key={s.key} className="ds-metric">
                  <h3>{s.name}</h3>
                  <p className="ds-value">{number(now)}</p>
                  <p className="ds-sub">{first !== undefined && now !== undefined ? `ріст за період: ${now - first >= 0 ? "+" : ""}${number(now - first)}` : s.hint}</p>
                  <Spark rows={rows} series={s.key} name={s.name} />
                  <p className="ds-sub">Оновлено: {when(String(values[values.length - 1]?.hour || ""))}</p>
                </article>
              );
            })}
          </div>
        )}
        {!!rows.length && table && (
          <div className="cc-table-panel ds-scroll"><table><thead><tr><th>Година</th><th>Джерело</th>{SERIES.filter((s) => shown.includes(s.key)).map((s) => <th key={s.key}>{s.name}</th>)}</tr></thead>
            <tbody>{rows.slice(-500).reverse().map((r) => <tr key={r.hour}><td>{when(String(r.hour))}</td><td>{r.source === "history" ? "історія" : "вимір"}</td>{SERIES.filter((s) => shown.includes(s.key)).map((s) => <td key={s.key}>{number(r[s.key])}</td>)}</tr>)}</tbody></table></div>
        )}
        {last && <p className="ds-sub">Останній запис: {when(String(last.hour))}</p>}
      </div>
    </section>
  );
}

function useCommand(agent: string, refresh: () => void) {
  const [busy, setBusy] = useState(""), [message, setMessage] = useState(""), [result, setResult] = useState<Row | null>(null);
  const timer = useRef(0);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  async function send(type: string, args: Row = {}, wait = false) {
    setBusy(type); setMessage(""); setResult(null);
    try {
      const made = await api(`/data-studio/agents/${agent}/commands`, "POST", { type, args });
      setMessage("Команду передано. Агент виконає її під час наступного звернення.");
      let tries = 0;
      const poll = async () => {
        const found = (await api(`/data-studio/agents/${agent}/commands?limit=1&id=${made.id}`)).commands?.[0];
        if (found && !["queued", "taken"].includes(found.state)) { setResult(found); setBusy(""); setMessage(`Стан: ${STATES[found.state] || found.state}${found.error ? " · " + found.error : ""}`); refresh(); return; }
        if (++tries < 40) timer.current = window.setTimeout(poll, 3000); else { setBusy(""); setMessage("Агент ще не відповів. Перевірте журнал команд пізніше."); }
      };
      if (wait || type.startsWith("queue")) timer.current = window.setTimeout(poll, 2000); else setBusy("");
    } catch (e) { setBusy(""); setMessage(e instanceof Error ? e.message : "Команду не передано"); }
  }
  return { busy, message, result, send };
}

function Control({ agent, state, manage, refresh }: { agent: string; state: Row; manage: boolean; refresh: () => void }) {
  const { busy, message, send } = useCommand(agent, refresh);
  const queue: Row = state?.queue?.queue || {}, running: Row | null = state?.queue?.running, blocked = state?.queue?.blocked;
  const [order, setOrder] = useState(state?.queue?.order || "alphabet"), [prio, setPrio] = useState({ id: "", value: "10" }), [urls, setUrls] = useState("");
  function start() {
    if (window.confirm("Запустити масовий парсинг черги каталогів? Це рішення власника. Темп не більше 1 200 сторінок на годину, пауза 3 с між запитами.")) void send("queue.start");
  }
  return (
    <section className="cc-panel" aria-label="Керування парсером">
      <div className="cc-panel-head"><h2>Парсер Aleto</h2><p>Черга каталогів на Debian. Збережений стан не втрачається: призупинений каталог продовжується з місця зупинки.</p></div>
      <div className="cc-panel-body">
        <dl className="cc-keyvalues ds-kv">
          {Object.entries(STATES).filter(([k]) => k in queue).map(([k, v]) => <div key={k}><dt>{v}</dt><dd>{number(queue[k])}</dd></div>)}
          <div><dt>Порядок</dt><dd>{state?.queue?.order || "—"}</dd></div>
        </dl>
        {running && <p role="status">Зараз: <strong>{running.manufacturer} {running.model} {running.generation}</strong> · сторінок {number(running.pages)} · пропозицій {number(running.offers)} · з {when(running.started_at)}</p>}
        {blocked && <p role="alert" className="ds-blocked">Джерело відмовило: {String(blocked)}. Черга стоїть до явного «Продовжити». Обходу обмежень немає.</p>}
        {manage ? (
          <>
            <div className="cc-actions ds-actions">
              <button type="button" className="cc-button cc-primary" disabled={!!busy} onClick={start}>Запустити</button>
              <button type="button" className="cc-button" disabled={!!busy} onClick={() => send("queue.pause")}>Пауза</button>
              <button type="button" className="cc-button" disabled={!!busy} onClick={() => send("queue.resume")}>Продовжити</button>
              <button type="button" className="cc-button" disabled={!!busy || !queue.failed} onClick={() => send("queue.retry")}>Повторити невдалі ({number(queue.failed || 0)})</button>
            </div>
            <div className="ds-row">
              <label>Порядок черги <select value={order} onChange={(e) => setOrder(e.target.value)}>{["alphabet", "selected", "priority", "new", "stale"].map((o) => <option key={o}>{o}</option>)}</select></label>
              <button type="button" className="cc-button" disabled={!!busy} onClick={() => send("queue.order", { order })}>Застосувати</button>
              <label>Каталог № <input inputMode="numeric" value={prio.id} onChange={(e) => setPrio({ ...prio, id: e.target.value })} size={5} /></label>
              <label>пріоритет <input inputMode="numeric" value={prio.value} onChange={(e) => setPrio({ ...prio, value: e.target.value })} size={4} /></label>
              <button type="button" className="cc-button" disabled={!!busy || !/^\d+$/.test(prio.id)} onClick={() => send("queue.priority", { id: Number(prio.id), priority: Number(prio.value) || 0 })}>Змінити</button>
            </div>
            <div className="ds-row">
              <label className="ds-wide">Додати каталоги (адреси з довідника, по одній у рядку)<textarea rows={2} value={urls} onChange={(e) => setUrls(e.target.value)} /></label>
              <button type="button" className="cc-button" disabled={!!busy || !urls.trim()} onClick={() => send("queue.enqueue", { urls: urls.split(/\s+/).filter(Boolean) })}>Додати в чергу</button>
            </div>
          </>
        ) : <p>Керувати чергою може власник або адміністратор.</p>}
        {message && <p role="status">{message}</p>}
      </div>
    </section>
  );
}

function Search({ agent, manage }: { agent: string; manage: boolean }) {
  const base = useCommand(agent, () => undefined), point = useCommand(agent, () => undefined);
  const [q, setQ] = useState({ q: "", manufacturer: "", model: "", condition: "" }), [p, setP] = useState({ oem: "", name: "", external: false });
  const rows: Row[] = base.result?.result?.rows || [];
  function exportCsv() {
    const head = ["article", "name", "oem", "condition", "manufacturer", "model", "category", "price_uah", "price_usd", "observed_at", "url"];
    const csv = [head.join(";"), ...rows.map((r) => head.map((k) => `"${String(r[k] ?? "").replace(/"/g, '""')}"`).join(";"))].join("\n");
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob(["﻿" + csv], { type: "text/csv" }));
    link.download = `data-studio-${q.q}.csv`;
    link.click();
  }
  return (
    <section className="cc-panel" aria-label="Інформаційна база">
      <div className="cc-panel-head"><h2>Інформаційна база</h2><p>Пошук у базі парсера за OEM, назвою або артикулом. Джерело й посилання бачить лише адміністрація.</p></div>
      <div className="cc-panel-body">
        <form className="ds-row" onSubmit={(e) => { e.preventDefault(); void base.send("base.search", q, true); }}>
          <label>OEM, назва або артикул <input value={q.q} onChange={(e) => setQ({ ...q, q: e.target.value })} required minLength={3} /></label>
          <label>Марка <input value={q.manufacturer} onChange={(e) => setQ({ ...q, manufacturer: e.target.value })} size={10} /></label>
          <label>Модель <input value={q.model} onChange={(e) => setQ({ ...q, model: e.target.value })} size={10} /></label>
          <label>Стан <select value={q.condition} onChange={(e) => setQ({ ...q, condition: e.target.value })}><option value="">будь-який</option><option value="Б/В">Б/В</option><option value="Новий оригінал">Новий оригінал</option><option value="Новий аналог">Новий аналог</option><option value="дефект">дефект</option></select></label>
          <button className="cc-button cc-primary" disabled={!!base.busy}>Шукати</button>
          {!!rows.length && <button type="button" className="cc-button" onClick={exportCsv}>Експорт CSV</button>}
        </form>
        {base.message && <p role="status">{base.message}</p>}
        {!!rows.length && (
          <div className="cc-table-panel ds-scroll"><table><thead><tr><th>Назва</th><th>OEM</th><th>Стан</th><th>Авто</th><th>Ціна</th><th>Дата</th><th>Історія</th><th>Джерело</th></tr></thead>
            <tbody>{rows.map((r) => <tr key={r.article}><td>{r.name}</td><td>{r.oem}</td><td>{r.condition}</td><td>{r.manufacturer} {r.model}</td><td>{r.price_uah ? `${r.price_uah} грн` : "—"}{r.price_usd ? ` · $${r.price_usd}` : ""}</td><td>{when(r.observed_at)}</td>
              <td>{(r.history || []).slice(0, 4).map((h: Row) => `${h.price} ${h.currency} (${String(h.observed_at).slice(0, 10)})`).join("; ")}</td><td>{r.url ? <a href={r.url} target="_blank" rel="noopener noreferrer">{r.article}</a> : r.article}</td></tr>)}</tbody></table></div>
        )}
        {manage && (
          <form className="ds-row" onSubmit={(e) => { e.preventDefault(); void point.send("point_search", { oem: [p.oem.trim()], name: p.name || "деталь", external: p.external }, true); }}>
            <label>Точковий пошук ціни: OEM <input value={p.oem} onChange={(e) => setP({ ...p, oem: e.target.value })} required minLength={3} /></label>
            <label>Назва <input value={p.name} onChange={(e) => setP({ ...p, name: e.target.value })} /></label>
            <label><input type="checkbox" checked={p.external} onChange={(e) => setP({ ...p, external: e.target.checked })} /> дозволити до 3 сторінок джерела</label>
            <button className="cc-button" disabled={!!point.busy}>Знайти ціну</button>
          </form>
        )}
        {point.message && <p role="status">{point.message}</p>}
        {(point.result?.result?.rows || []).map((r: Row) => <p key={r.oem}>OEM {r.oem}: знайдено {number(r.found)}, прийнято {number(r.accepted)}, орієнтир {r.recommended ?? "—"} {r.currency || ""} · сторінок джерела {number(r.external_pages || 0)}</p>)}
      </div>
    </section>
  );
}

function Monitor({ entry, queueState, refresh, manage }: { entry: Row; queueState: Row; refresh: () => void; manage: boolean }) {
  const s: Row = entry.state || {}, sys: Row = s.system || {}, { busy, message, send } = useCommand(entry.id, refresh);
  const [log, setLog] = useState<Row[]>([]);
  useEffect(() => { api(`/data-studio/agents/${entry.id}/commands?limit=20`).then((r) => setLog(r.commands || [])).catch(() => undefined); }, [entry.id, entry.last_seen]);
  return (
    <section className="cc-panel" aria-label="Стан сервера">
      <div className="cc-panel-head"><h2>Сервер {entry.id}</h2><p>{entry.online ? "На зв'язку" : "Немає зв'язку"} · останній зв'язок {when(entry.last_seen)} · агент {s.version || "—"}</p></div>
      <div className="cc-panel-body">
        <dl className="cc-keyvalues ds-kv">
          <div><dt>Навантаження CPU</dt><dd>{sys.load ? `${sys.load[0].toFixed(2)} / ${sys.cpu_count} ядер` : "—"}</dd></div>
          <div><dt>Пам'ять вільна</dt><dd>{bytes(sys.memory_available)} з {bytes(sys.memory_total)}</dd></div>
          {Object.entries(sys.disks || {}).map(([k, d]: [string, any]) => <div key={k}><dt>Диск {k} ({d.path})</dt><dd>{d.error ? "недоступний" : `вільно ${bytes(d.free)} з ${bytes(d.total)}`}</dd></div>)}
          <div><dt>База парсера</dt><dd>{bytes(s.database_bytes)}</dd></div>
          <div><dt>Остання копія</dt><dd>{sys.last_backup ? `${when(sys.last_backup.at)} · ${bytes(sys.last_backup.size)}` : "немає"}</dd></div>
          {Object.entries(s.units || {}).map(([u, v]) => <div key={u}><dt>{u}</dt><dd>{String(v)}</dd></div>)}
          <div><dt>Price Worker</dt><dd>{queueState.worker_online ? "на зв'язку" : "немає зв'язку"} · чекають: точкові {number(queueState.waiting?.point ?? 0)}, масові {number(queueState.waiting?.bulk ?? 0)}</dd></div>
          <div><dt>Завдання цін за годину</dt><dd>{Object.entries(queueState.last_hour || {}).map(([k, v]) => `${STATES[k] || k}: ${v}`).join(", ") || "немає"}</dd></div>
        </dl>
        {!!(s.errors || []).length && (
          <>
            <h3>Помилки агента</h3>
            <ul>{s.errors.slice(-10).map((e: Row, i: number) => <li key={i}>{when(e.at)} · {e.command || ""} {e.error}</li>)}</ul>
            {manage && <button type="button" className="cc-button" disabled={!!busy} onClick={() => send("errors.clear")}>Очистити помилки</button>}
            {message && <p role="status">{message}</p>}
          </>
        )}
        <h3>Журнал команд</h3>
        {log.length ? <div className="cc-table-panel ds-scroll"><table><thead><tr><th>Час</th><th>Команда</th><th>Хто</th><th>Стан</th></tr></thead><tbody>{log.map((c) => <tr key={c.id}><td>{when(c.issued_at)}</td><td>{c.type}</td><td>{c.issued_by}</td><td>{STATES[c.state] || c.state}{c.error ? ` · ${c.error}` : ""}</td></tr>)}</tbody></table></div> : <p>Команд ще не було.</p>}
      </div>
    </section>
  );
}

export default function DataStudio({ staff, revision }: { staff: Staff; revision: number }) {
  const [data, setData] = useState<Row | null>(null), [error, setError] = useState(""), [loading, setLoading] = useState(true);
  const load = useCallback(() => {
    api("/data-studio").then((r) => { setData(r); setError(""); }).catch((e) => setError(e.message)).finally(() => setLoading(false));
  }, []);
  useEffect(() => { load(); const t = window.setInterval(load, 15_000); return () => window.clearInterval(t); }, [load, revision]);
  const manage = ["Owner", "Administrator"].includes(staff.role);
  const agents: Row[] = data?.agents || [];
  const first = useMemo(() => agents[0], [agents]);
  return (
    <>
      <PageHeader title="Data Studio" subtitle="Парсер, ціни та інформаційна база" action={<button type="button" className="cc-button" onClick={load}>Оновити</button>} />
      <Feedback loading={loading && !data} error={error} retry={load} />
      {data && !first && <div className="cc-table-panel"><Empty title="Сервер парсингу ще не звертався">Агент Debian з'явиться тут після першого звернення до Data Studio.</Empty></div>}
      {first && (
        <div className="ds-layout">
          <Dashboard agent={first.id} />
          <Control agent={first.id} state={first.state} manage={manage} refresh={load} />
          <Search agent={first.id} manage={manage} />
          <Monitor entry={first} queueState={data?.price_queue || {}} refresh={load} manage={manage} />
          <section className="cc-panel" aria-label="Порівняння з каталогом">
            <div className="cc-panel-head"><h2>Порівняння та синхронізація</h2><p>Заповнення конструктивного каталогу й заповнення бази цін — два окремі процеси. Нормалізація назв не блокує ціну за точним OEM.</p></div>
            <div className="cc-panel-body"><p>Пакети синхронізації з попереднім переглядом ще переносяться з Catalogue Studio. До того вони готуються й застосовуються в Catalogue Studio, як раніше.</p></div>
          </section>
        </div>
      )}
    </>
  );
}
