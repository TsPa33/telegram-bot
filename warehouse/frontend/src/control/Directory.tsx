import { useState } from "react";
import { Box } from "lucide-react";
import { planName, states, type Row, type Staff } from "./api";
import {
  directoryBack,
  directoryQuery,
  filterKeys,
  nextDirectoryHref,
  profileHref,
  type Route,
} from "./model";
import {
  Badge,
  Empty,
  Feedback,
  Freshness,
  PageHeader,
  PeriodBadge,
  useLoad,
  useRevision,
} from "./shared";

export function managerName(id: string | null, staff: Staff, options: Staff[]) {
  return !id
    ? "Не призначено"
    : id === staff.id
      ? staff.username
      : options.find((s) => s.id === id)?.username || "Призначено";
}

function KindBadge({ company }: { company: Row }) {
  if (company.account_kind === "test")
    return <Badge>Підтверджений тестовий</Badge>;
  if (company.account_kind === "demo") return <Badge>Демонстраційний</Badge>;
  return null;
}

function ClientCollection({
  items,
  query,
}: {
  items: Row[];
  query: URLSearchParams;
}) {
  const manage = query.get("manage");
  const section =
    manage === "garage" || manage === "finance" ? manage : "overview";
  return (
    <>
      <table className="cc-client-table">
        <thead>
          <tr>
            <th>Клієнт / компанія</th>
            <th>Основний контакт</th>
            <th>Тариф</th>
            <th>Статус</th>
            <th>Авто у квоті</th>
            <th>Активні працівники</th>
            <th>Дії</th>
          </tr>
        </thead>
        <tbody>
          {items.map((c) => (
            <tr key={c.id} data-client={c.id}>
              <td>
                <a
                  className="cc-company-link"
                  href={profileHref(c.id, "overview", query)}
                >
                  <span className="cc-company-logo">
                    <Box size={17} />
                  </span>
                  {c.display_name}
                </a>
                <KindBadge company={c} />
              </td>
              <td>
                {c.owner_name || "Немає даних"}
                {c.owner_email && <small>{c.owner_email}</small>}
                {c.owner_phone && <small>{c.owner_phone}</small>}
              </td>
              <td>{planName(c)}</td>
              <td>
                <PeriodBadge company={c} />
              </td>
              <td>{c.usage?.vehicles ?? "—"}</td>
              <td>{c.usage?.employees ?? "—"}</td>
              <td>
                <a
                  className="cc-button cc-client-manage"
                  href={profileHref(c.id, section, query)}
                >
                  Управління
                </a>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="cc-client-cards cc-responsive-cards">
        {items.map((c) => (
          <article className="cc-client-card" key={c.id}>
            <h3>
              <a href={profileHref(c.id, "overview", query)}>
                {c.display_name}
              </a>
            </h3>
            <div className="cc-tagline">
              <PeriodBadge company={c} />
              <KindBadge company={c} />
            </div>
            <div className="cc-card-data">
              <div>
                <small>Основний контакт</small>
                {c.owner_name || "Немає даних"}
                <small>{c.owner_email}</small>
              </div>
              <div>
                <small>Тариф</small>
                {planName(c)}
              </div>
              <div>
                <small>Авто у квоті</small>
                {c.usage?.vehicles ?? "—"}
              </div>
              <div>
                <small>Активні працівники</small>
                {c.usage?.employees ?? "—"}
              </div>
            </div>
            <a
              className="cc-button cc-client-manage"
              href={profileHref(c.id, section, query)}
            >
              Управління
            </a>
          </article>
        ))}
      </div>
    </>
  );
}

export default function Directory({
  route,
  staff,
  staffOptions,
  staffError,
  revision,
}: {
  route: Route;
  staff: Staff;
  staffOptions: Staff[];
  staffError: string;
  revision: number;
}) {
  const [localRevision, retry] = useRevision();
  const query = directoryQuery(route.query);
  const request = useLoad<Row>("/companies?" + query, revision + localRevision);
  const [draft, setDraft] = useState(() =>
    Object.fromEntries(
      filterKeys.map((key) => [key, route.query.get(key) || ""]),
    ),
  );
  const manage = route.query.get("manage");
  function change(key: string, value: string) {
    setDraft((previous) => ({ ...previous, [key]: value }));
  }
  function apply() {
    const next = new URLSearchParams();
    for (const key of filterKeys) if (draft[key]) next.set(key, draft[key]);
    if (manage) next.set("manage", manage);
    location.hash = directoryBack(next);
  }
  return (
    <>
      <PageHeader
        title="Клієнти"
        subtitle={
          manage === "garage"
            ? "Оберіть клієнта, щоб відкрити його гараж."
            : manage === "finance"
              ? "Оберіть клієнта, щоб переглянути його тариф."
              : undefined
        }
      />
      <form
        className="cc-filters"
        onSubmit={(e) => {
          e.preventDefault();
          apply();
        }}
      >
        <label className="cc-search">
          Пошук клієнта
          <input
            placeholder="Компанія, ім’я або email"
            maxLength={120}
            value={draft.q}
            onChange={(e) => change("q", e.target.value)}
          />
        </label>
        <label>
          Тариф
          <select
            value={draft.plan}
            onChange={(e) => change("plan", e.target.value)}
          >
            <option value="">Усі тарифи</option>
            <option value="standard">Standard</option>
            <option value="premium">Premium</option>
          </select>
        </label>
        <label>
          Тарифний період
          <select
            value={draft.status}
            onChange={(e) => change("status", e.target.value)}
          >
            <option value="">Усі статуси</option>
            {Object.entries(states).map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label>
          Акаунти
          <select
            aria-label="Акаунти"
            value={draft.kind || "client"}
            onChange={(e) => change("kind", e.target.value)}
          >
            <option value="client">Клієнтські</option>
            <option value="test">Підтверджені тестові</option>
            <option value="demo">Демонстраційні</option>
          </select>
        </label>
        <label>
          Сортування
          <select
            value={draft.sort || "name"}
            onChange={(e) => change("sort", e.target.value)}
          >
            <option value="name">За назвою</option>
            <option value="registered">За датою реєстрації ↑</option>
          </select>
        </label>
        <button className="cc-primary">Застосувати</button>
        <a
          className="cc-button"
          href={directoryBack(new URLSearchParams(manage ? { manage } : {}))}
        >
          Скинути
        </a>
        <details
          className="cc-directory-more"
          open={
            draft.focus ||
            draft.linking ||
            draft.manager ||
            draft.registered_from
              ? true
              : undefined
          }
        >
          <summary>Додаткові фільтри</summary>
          <div className="cc-actions">
            <label>
              Потребує уваги
              <select
                value={draft.focus}
                onChange={(e) => change("focus", e.target.value)}
              >
                <option value="">Усі клієнти</option>
                <option value="attention">Потребують перевірки</option>
                <option value="expiring">Підписка завершується</option>
              </select>
            </label>
            <label>
              Фінансовий зв’язок
              <select
                value={draft.linking}
                onChange={(e) => change("linking", e.target.value)}
              >
                <option value="">Усі</option>
                <option value="linked">Перевірений</option>
                <option value="unlinked">Не підтверджено</option>
                <option value="conflict">Потребує перевірки</option>
              </select>
            </label>
            {staff.can_assign && (
              <label>
                Менеджер
                <select
                  value={draft.manager}
                  onChange={(e) => change("manager", e.target.value)}
                >
                  <option value="">Усі</option>
                  {staffOptions.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.username}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label>
              Зареєстровано від
              <input
                type="date"
                value={draft.registered_from}
                onChange={(e) => change("registered_from", e.target.value)}
              />
            </label>
          </div>
        </details>
      </form>
      <Feedback
        error={
          staffError ? "Не вдалося завантажити менеджерів: " + staffError : ""
        }
      />
      <Feedback loading={request.loading} error={request.error} retry={retry} />
      {request.data && (
        <>
          <Freshness source={request.data.source} />
          <div className="cc-table-panel">
            {request.data.items.length ? (
              <ClientCollection
                items={request.data.items}
                query={route.query}
              />
            ) : (
              <Empty
                title={
                  query.get("kind") === "test" && !draft.q
                    ? "Підтверджених тестових акаунтів немає"
                    : "Клієнтів за цими умовами немає"
                }
              >
                Спробуйте інший пошук або змініть фільтри.
              </Empty>
            )}
          </div>
          <div className="cc-pagination">
            <span>На сторінці {request.data.items.length} із максимум 20</span>
            <div>
              {route.query.get("cursor") && (
                <a className="cc-button" href={nextDirectoryHref(route.query)}>
                  На початок
                </a>
              )}
              {request.data.next_cursor ? (
                <a
                  className="cc-button"
                  href={nextDirectoryHref(
                    route.query,
                    request.data.next_cursor,
                  )}
                >
                  Наступні →
                </a>
              ) : (
                <span className="cc-muted">Кінець вибірки</span>
              )}
            </div>
          </div>
        </>
      )}
    </>
  );
}
