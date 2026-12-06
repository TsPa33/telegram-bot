import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type Row, type Staff } from "./api";
import { Empty, Feedback, PageHeader } from "./shared";
import "./data-studio.css";
import {ClientVehiclesPanel} from "./ClientVehiclesPanel";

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

const TIERS: Record<string, string> = {
  P0: "точкові запити цін (Price Worker, поза чергою)", P1: "авто клієнтів: дані зібрано, обробка результатів",
  P2: "авто клієнтів: каталог не зібрано або неповний", P3: "авто клієнтів: каталог застарів", P4: "загальна черга за абеткою",
};
const CONDITIONS: Record<string, string> = { used: "б/в", used_defect: "б/в з дефектом", new_original: "новий оригінал", new_analogue: "новий аналог", unknown: "стан не вказано" };
const percent = (a?: number, b?: number) => (a !== undefined && b ? `${Math.round((a * 100) / b)}%` : "—");
const tabs = [
  ["overview", "Огляд"], ["queue", "Черга"], ["clients", "Авто клієнтів"], ["results", "Результати"], ["packages", "Пакети"],
  ["charts", "Динаміка"], ["base", "Інформаційна база"], ["server", "Сервер"], ["history", "Історія"],
] as const;

function Tile({ name, value, sub }: { name: string; value: string; sub?: string }) {
  return <div className="ds-tile"><dt>{name}</dt><dd>{value}</dd>{sub && <p className="ds-sub">{sub}</p>}</div>;
}

function Summary({ parser, warehouse, evidence }: { parser: Row; warehouse: Row | undefined; evidence: Row }) {
  const s: Row = parser.state || {}, c: Row = s.counters || {}, q: Row = s.queue?.queue || {}, d: Row = s.demand || {}, e: Row = s.evidence || {};
  const w: Row = warehouse?.state || {}, comps: Row[] = w.comparisons || [];
  const offers = comps.reduce((a, r) => a + (r.offers || 0), 0), recognised = comps.reduce((a, r) => a + (r.recognised || 0), 0);
  const newTypes = comps.reduce((a, r) => a + (r.new_types?.length || 0), 0), newOem = comps.reduce((a, r) => a + (r.new_oem_codes || 0), 0);
  const priced = comps.reduce((a, r) => a + (r.with_price || 0), 0);
  const done = (q.completed || 0) + (q.partial || 0) + (q.limited || 0), all = Object.values(q).reduce((a: number, v) => a + (Number(v) || 0), 0);
  return (
    <section className="cc-panel" aria-label="Зведення">
      <div className="cc-panel-body">
        <dl className="ds-tiles">
          <Tile name="Парсер" value={parser.online ? "на зв'язку" : "немає зв'язку"} sub={`оновлено ${when(parser.last_seen)}`} />
          <Tile name="Пропозиції в базі" value={number(c.offers)} sub={`OEM ${number(c.oem)} · з ціною ${number(c.prices)}`} />
          <Tile name="Каталоги зібрано" value={`${number(done)} з ${number(all)}`} sub={`у черзі ${number(q.queued || 0)} · помилок ${number(q.failed || 0)}`} />
          <Tile name="Черга P1/P2/P3" value={`${number(d.P1 ?? 0)} / ${number(d.P2 ?? 0)} / ${number(d.P3 ?? 0)}`} sub={`каталогів авто клієнтів: ${number(d.catalogues ?? 0)}`} />
          <Tile name="Передано пакетів" value={number(e.sent_count ?? 0)} sub={`каталогів ${number(e.catalogues ?? 0)} · ${when(e.at)}`} />
          <Tile name="Warehouse" value={warehouse ? (warehouse.online ? "синхронізовано" : "немає зв'язку") : "ще не звітував"} sub={`пропозицій ${number(w.offers ?? 0)} · ${when(w.synced_at)}`} />
          <Tile name="Нормалізовано" value={percent(recognised, offers)} sub={`${number(recognised)} з ${number(offers)} пропозицій авто клієнтів`} />
          <Tile name="Нові типи / OEM / ціни" value={`${number(newTypes)} / ${number(newOem)} / ${number(priced)}`} sub="кандидати, коди без підтвердження, пропозиції з ціною" />
          <Tile name="Пакетів у хабі" value={number((evidence.catalogues || []).length)} sub={`авто клієнтів у попиті: ${number((evidence.demand || []).reduce((a: number, v: Row) => a + v.vehicles, 0))}`} />
        </dl>
      </div>
    </section>
  );
}

function Queue({ agent, state, manage, refresh }: { agent: string; state: Row; manage: boolean; refresh: () => void }) {
  const list = useCommand(agent, () => undefined), [filter, setFilter] = useState({ q: "", status: "" });
  const rows: Row[] = list.result?.result?.rows || [];
  useEffect(() => { void list.send("queue.list", { limit: 200 }, true); }, [agent]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <>
      <section className="cc-panel" aria-label="Черга каталогів">
        <div className="cc-panel-head"><h2>Черга каталогів</h2><p>P0 — точкові запити цін, завжди першими. Далі авто клієнтів (P1–P3), потім загальна черга за абеткою (P4). Однаковий каталог обробляється один раз.</p></div>
        <div className="cc-panel-body">
          <form className="ds-row" onSubmit={(e) => { e.preventDefault(); void list.send("queue.list", { ...filter, limit: 600 }, true); }}>
            <label>Марка або модель <input value={filter.q} onChange={(e) => setFilter({ ...filter, q: e.target.value })} placeholder="volvo xc60" /></label>
            <label>Стан <select value={filter.status} onChange={(e) => setFilter({ ...filter, status: e.target.value })}><option value="">усі</option>{["queued", "running", "paused", "partial", "completed", "limited", "failed"].map((k) => <option key={k} value={k}>{STATES[k]}</option>)}</select></label>
            <button className="cc-button cc-primary" disabled={!!list.busy}>Показати</button>
          </form>
          {list.message && !rows.length && <p role="status">{list.message}</p>}
          {!!rows.length && (
            <div className="cc-table-panel ds-scroll"><table><thead><tr><th>№</th><th>Каталог</th><th>Пріоритет</th><th>Причина</th><th>Стан</th><th>Зібрано</th><th>Сторінок</th><th>Пропозицій</th><th>OEM</th><th>Ціни</th></tr></thead>
              <tbody>{rows.map((r) => <tr key={r.id}><td>{r.id}</td><td>{r.manufacturer} {r.model} {r.generation}</td><td title={TIERS[r.tier]}>{r.tier}{r.vehicles ? ` · авто ${r.vehicles}` : ""}</td><td>{r.reason}</td>
                <td>{STATES[r.status] || r.status}{r.error ? ` · ${r.error}` : ""}</td><td>{when(r.collected_at)}</td><td>{number(r.pages)}</td><td>{number(r.offers)}</td><td>{number(r.oem)}</td><td>{number(r.prices)}</td></tr>)}</tbody></table></div>
          )}
        </div>
      </section>
      <Control agent={agent} state={state} manage={manage} refresh={refresh} />
    </>
  );
}

function Clients({ evidence, warehouse, pick }: { evidence: Row; warehouse: Row | undefined; pick: (r: Row) => void }) {
  const comps: Row[] = warehouse?.state?.comparisons || [], [q, setQ] = useState("");
  const key = (r: Row) => `${r.manufacturer}|${r.model}|${r.year ?? ""}`;
  const byKey = new Map(comps.map((r) => [key(r), r]));
  const rows: Row[] = (evidence.demand || []).filter((r: Row) => `${r.manufacturer} ${r.model}`.toLowerCase().includes(q.toLowerCase()));
  return (
    <section className="cc-panel" aria-label="Авто клієнтів">
      <div className="cc-panel-head"><h2>Авто клієнтів</h2><p>Лише марка, модель, рік і кількість авто. Без VIN, клієнтів і складу. Покоління розрізняються за роками каталогу.</p></div>
      <div className="cc-panel-body">
        <label className="ds-row">Пошук за маркою або моделлю <input value={q} onChange={(e) => setQ(e.target.value)} /></label>
        {!rows.length ? <Empty title="Попиту ще немає">Warehouse передає перелік авто під час синхронізації.</Empty> : (
          <div className="cc-table-panel ds-scroll"><table><thead><tr><th>Авто</th><th>Рік</th><th>Кількість</th><th>Каталог джерела</th><th>Пропозицій</th><th>Нормалізовано</th><th>Типів з пропозиціями</th><th>Нових типів</th><th>Нових OEM</th><th></th></tr></thead>
            <tbody>{rows.map((r) => { const c = byKey.get(key(r)); return (
              <tr key={key(r)}><td>{r.manufacturer} {r.model}</td><td>{r.year ?? "—"}</td><td>{number(r.vehicles)}</td>
                <td>{c?.catalogues?.length ? c.catalogues.map((k: Row) => `${k.catalogue} (${k.years?.join("–")}, ${STATES[k.collection] || k.collection})`).join("; ") : "немає даних"}</td>
                <td>{number(c?.offers)}</td><td>{percent(c?.recognised, c?.offers)}</td><td>{c ? `${number(c.types_with_offers)} з ${number(c.catalogue_types)}` : "—"}</td>
                <td>{number(c?.new_types?.length)}</td><td>{number(c?.new_oem_codes)}</td>
                <td>{c && <button type="button" className="cc-button" onClick={() => pick(c)}>Результати</button>}</td></tr>); })}</tbody></table></div>
        )}
      </div>
    </section>
  );
}

function Results({ warehouse, chosen, pick }: { warehouse: Row | undefined; chosen: Row | null; pick: (r: Row) => void }) {
  const comps: Row[] = warehouse?.state?.comparisons || [];
  const current = chosen || comps[0];
  if (!current) return <div className="cc-table-panel"><Empty title="Порівнянь ще немає">Вони з'являться, коли Warehouse застосує пакети для авто клієнтів.</Empty></div>;
  return (
    <section className="cc-panel" aria-label="Aleto і CarPot">
      <div className="cc-panel-head"><h2>Aleto і CarPot: {current.manufacturer} {current.model} {current.year ?? ""}</h2>
        <p>OEM з оголошень — ринкові докази, для модифікації не підтверджені. Ціни показано окремо за станом, без спільної медіани.</p></div>
      <div className="cc-panel-body">
        <label className="ds-row">Авто <select value={comps.indexOf(current)} onChange={(e) => pick(comps[Number(e.target.value)])}>{comps.map((r, i) => <option key={i} value={i}>{r.manufacturer} {r.model} {r.year ?? ""}</option>)}</select></label>
        <dl className="ds-tiles">
          <Tile name="Пропозицій" value={number(current.offers)} sub={`з OEM ${number(current.with_oem)} · з ціною ${number(current.with_price)}`} />
          <Tile name="Нормалізовано" value={percent(current.recognised, current.offers)} sub={Object.entries(current.basis || {}).map(([k, v]) => `${k}: ${v}`).join(", ")} />
          <Tile name="Каталог CarPot" value={current.catalogue_published ? `${number(current.catalogue_types)} типів` : "не опубліковано"} sub={`з пропозиціями: ${number(current.types_with_offers)}`} />
          <Tile name="Нові OEM-коди" value={number(current.new_oem_codes)} sub="для типів каталогу, ще не підтверджені" />
        </dl>
        <h3>Нові позиції для плану розбору ({number(current.new_types?.length)})</h3>
        {current.new_types?.length ? <ul className="ds-chips">{current.new_types.map((t: Row) => <li key={t.canonical_type_id} title={t.evidence === "market_candidate" ? "кандидат із ринкових оголошень" : "перевірений тип поза каталогом"}>{t.name_uk}{t.evidence === "market_candidate" ? " · кандидат" : ""}</li>)}</ul> : <p>Нових позицій немає.</p>}
        <h3>Типи з пропозиціями</h3>
        <div className="cc-table-panel ds-scroll"><table><thead><tr><th>Тип</th><th>У каталозі</th><th>Пропозицій</th><th>З OEM</th><th>Нових OEM</th><th>Ціни за станом, грн</th></tr></thead>
          <tbody>{(current.types || []).map((t: Row) => <tr key={t.canonical_type_id}><td>{t.name_uk}</td><td>{t.in_catalogue ? "так" : "ні"}</td><td>{number(t.offers)}</td><td>{number(t.oem_offers)}</td><td>{number(t.new_oem)}</td>
            <td>{Object.entries(t.prices || {}).map(([k, v]: [string, any]) => `${CONDITIONS[k] || k}: ${number(v.median)} (${number(v.low)}–${number(v.high)}, ${v.offers})`).join("; ") || "—"}</td></tr>)}</tbody></table></div>
      </div>
    </section>
  );
}

function Packages({ parser, warehouse, evidence, manage, refresh }: { parser: string; warehouse: Row | undefined; evidence: Row; manage: boolean; refresh: () => void }) {
  const prepare = useCommand(parser, refresh), apply = useCommand("warehouse", refresh);
  const applied = new Map(((warehouse?.state?.catalogues || []) as Row[]).map((b) => [b.catalogue, b]));
  const rows: Row[] = evidence.catalogues || [];
  return (
    <section className="cc-panel" aria-label="Пакети синхронізації">
      <div className="cc-panel-head"><h2>Пакети синхронізації</h2><p>Після кожного парсингу агент сам готує пакет каталогу, а Warehouse сам його застосовує (кожні 5 хв). Кнопки запускають це негайно.</p></div>
      <div className="cc-panel-body">
        {manage && (
          <div className="cc-actions ds-actions">
            <button type="button" className="cc-button" disabled={!!prepare.busy} onClick={() => prepare.send("evidence.send", {}, true)}>Підготувати пакети</button>
            <button type="button" className="cc-button cc-primary" disabled={!!apply.busy} onClick={() => apply.send("warehouse.sync", {}, true)}>Перевірити й застосувати</button>
          </div>
        )}
        {prepare.message && <p role="status">Пакети: {prepare.message}{prepare.result?.result?.sent_count !== undefined ? ` · передано ${prepare.result.result.sent_count}, без змін ${prepare.result.result.unchanged}` : ""}</p>}
        {apply.message && <p role="status">Warehouse: {apply.message}{apply.result?.result?.sync ? ` · частин ${apply.result.result.sync.evidence?.parts ?? 0}, пропозицій ${apply.result.result.sync.evidence?.offers ?? 0}` : ""}</p>}
        {!rows.length ? <Empty title="Пакетів ще немає">Агент передає їх після вимірювання раз на годину або за кнопкою.</Empty> : (
          <div className="cc-table-panel ds-scroll"><table><thead><tr><th>Каталог</th><th>Авто</th><th>Роки</th><th>Збір</th><th>Пропозицій</th><th>Частини в хабі</th><th>Warehouse</th><th>Передано</th></tr></thead>
            <tbody>{rows.map((r) => { const w = applied.get(r.catalogue); const complete = r.received === r.parts; return (
              <tr key={r.catalogue}><td>{r.catalogue}</td><td>{r.manufacturer} {r.model} {r.generation}</td><td>{r.year_from ?? "?"}–{r.year_to ?? "?"}</td><td>{STATES[r.status] || r.status || "—"}</td>
                <td>{number(r.offers)}</td><td className={complete ? "" : "ds-warn"}>{r.received} з {r.parts}{complete ? " · перевірено" : " · неповний"}</td>
                <td>{w ? `${w.state === "applied" ? "застосовано" : w.state === "receiving" ? `приймається ${w.received}/${w.parts}` : w.state} · ${when(w.applied_at)}` : "ще не прочитано"}</td><td>{when(r.created_at)}</td></tr>); })}</tbody></table></div>
        )}
      </div>
    </section>
  );
}

function History({ agents }: { agents: string[] }) {
  const [rows, setRows] = useState<Row[]>([]), [error, setError] = useState("");
  const load = useCallback(() => {
    Promise.all(agents.map((a) => api(`/data-studio/agents/${a}/commands?limit=50`).then((r) => (r.commands || []).map((c: Row) => ({ ...c, agent: a })))))
      .then((all) => { setRows(all.flat().sort((a, b) => String(b.issued_at).localeCompare(String(a.issued_at)))); setError(""); }).catch((e) => setError(e.message));
  }, [agents.join(",")]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load(); }, [load]);
  return (
    <section className="cc-panel" aria-label="Історія">
      <div className="cc-panel-head"><h2>Історія дій</h2><p>Команди агенту Debian і Warehouse: хто, коли, з яким результатом.</p></div>
      <div className="cc-panel-body">
        <Feedback error={error} retry={load} />
        {rows.length ? <div className="cc-table-panel ds-scroll"><table><thead><tr><th>Час</th><th>Куди</th><th>Команда</th><th>Хто</th><th>Стан</th><th>Завершено</th></tr></thead>
          <tbody>{rows.map((c) => <tr key={c.id}><td>{when(c.issued_at)}</td><td>{c.agent}</td><td>{c.type}</td><td>{c.issued_by}</td><td>{STATES[c.state] || c.state}{c.error ? ` · ${c.error}` : ""}</td><td>{when(c.finished_at)}</td></tr>)}</tbody></table></div> : <p>Дій ще не було.</p>}
      </div>
    </section>
  );
}

export default function DataStudio({ staff, revision }: { staff: Staff; revision: number }) {
  const [data, setData] = useState<Row | null>(null), [evidence, setEvidence] = useState<Row>({}), [error, setError] = useState(""), [loading, setLoading] = useState(true);
  const [tab, setTab] = useState<string>("overview"), [chosen, setChosen] = useState<Row | null>(null);
  const load = useCallback(() => {
    api("/data-studio").then((r) => { setData(r); setError(""); }).catch((e) => setError(e.message)).finally(() => setLoading(false));
    api("/data-studio/evidence").then(setEvidence).catch(() => undefined);
  }, []);
  useEffect(() => { load(); const t = window.setInterval(load, 15_000); return () => window.clearInterval(t); }, [load, revision]);
  const manage = ["Owner", "Administrator"].includes(staff.role);
  const agents: Row[] = data?.agents || [];
  const first = useMemo(() => agents.find((a) => a.id !== "warehouse"), [agents]);
  const warehouse = useMemo(() => agents.find((a) => a.id === "warehouse"), [agents]);
  const pick = (r: Row) => { setChosen(r); setTab("results"); };
  return (
    <>
      <PageHeader title="Data Studio" subtitle="Парсер, нормалізація, каталоги й ціни" action={<button type="button" className="cc-button" onClick={load}>Оновити</button>} />
      <Feedback loading={loading && !data} error={error} retry={load} />
      {data && !first && <div className="cc-table-panel"><Empty title="Сервер парсингу ще не звертався">Агент Debian з'явиться тут після першого звернення до Data Studio.</Empty></div>}
      {first && (
        <div className="ds-layout">
          <Summary parser={first} warehouse={warehouse} evidence={evidence} />
          <div role="tablist" aria-label="Розділи Data Studio" className="ds-tabs">
            {tabs.map(([k, name]) => <button key={k} type="button" role="tab" aria-selected={tab === k} className={"cc-button" + (tab === k ? " cc-primary" : "")} onClick={() => setTab(k)}>{name}</button>)}
          </div>
          {tab === "overview" && <Clients evidence={evidence} warehouse={warehouse} pick={pick} />}
          {tab === "overview" && <Packages parser={first.id} warehouse={warehouse} evidence={evidence} manage={manage} refresh={load} />}
          {tab === "queue" && <Queue agent={first.id} state={first.state} manage={manage} refresh={load} />}
          {tab === "clients" && <><ClientVehiclesPanel agent={first.id}/><Clients evidence={evidence} warehouse={warehouse} pick={pick} /></>}
          {tab === "results" && <Results warehouse={warehouse} chosen={chosen} pick={setChosen} />}
          {tab === "packages" && <Packages parser={first.id} warehouse={warehouse} evidence={evidence} manage={manage} refresh={load} />}
          {tab === "charts" && <Dashboard agent={first.id} />}
          {tab === "base" && <Search agent={first.id} manage={manage} />}
          {tab === "server" && <Monitor entry={first} queueState={data?.price_queue || {}} refresh={load} manage={manage} />}
          {tab === "history" && <History agents={[first.id, ...(warehouse ? ["warehouse"] : [])]} />}
        </div>
      )}
    </>
  );
}
