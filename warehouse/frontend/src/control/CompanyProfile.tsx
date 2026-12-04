import { useEffect, useRef, useState } from "react";
import { AlertTriangle, Box, Plus, StickyNote } from "lucide-react";
import {
  api,
  date,
  money,
  planName,
  reasonName,
  type Row,
  type Staff,
} from "./api";
import {
  directoryBack,
  profileHref,
  sections,
  taskStatuses,
  type Section,
} from "./model";
import { ActivityLog } from "./Platform";
import BillingOperations from "./BillingOperations";
import {
  WarehouseAccount,
  WarehouseInventory,
  WarehouseVin,
} from "./WarehouseOperations";
import {
  Badge,
  Empty,
  Feedback,
  PageHeader,
  Panel,
  PeriodBadge,
  useLoad,
  useRevision,
} from "./shared";
import { managerName } from "./Directory";
import { TaskComposer } from "./Tasks";
const titles: Record<Section, string> = {
  overview: "Огляд",
  garage: "Гараж",
  stock: "Склад",
  finance: "Тарифи та платежі",
  people: "Команда",
  vin: "VIN та ліміти",
  history: "Історія",
  products: "Продукти",
  activity: "Активність",
  notes: "Нотатки",
  access: "Управління доступом",
  profile: "Редагування профілю",
};
const actions: { title: string; section: Section; anchor?: string }[] = [
  { title: "Гараж клієнта", section: "garage" },
  { title: "Склад клієнта", section: "stock" },
  { title: "Змінити тариф", section: "finance", anchor: "plan" },
  { title: "Додати слоти", section: "finance", anchor: "slots" },
  { title: "Управління працівниками", section: "people" },
  { title: "VIN-ліміти", section: "vin" },
  { title: "Управління доступом", section: "access" },
  { title: "Редагувати профіль", section: "profile" },
];

function availableSlots(company: Row) {
  const capacity = company.access_incomplete
    ? null
    : company.access?.vehicle_capacity;
  const used = company.usage?.vehicles;
  return typeof capacity === "number" && typeof used === "number"
    ? Math.max(0, capacity - used)
    : "—";
}

function Unavailable({ children }: { children: React.ReactNode }) {
  return (
    <div className="cc-integration-message">
      <strong>Операція недоступна</strong>
      <p>{children}</p>
    </div>
  );
}

function Tariff({
  company,
  staff,
  focus,
  onProjection,
}: {
  company: Row;
  staff: Staff;
  focus: string | null;
  onProjection: (value: Row) => void;
}) {
  const access = company.access_incomplete ? {} : company.access || {};
  return (
    <>
      <Panel title="Тариф та доступні слоти">
        <dl className="cc-keyvalues cc-panel-body">
          <dt>Тариф</dt>
          <dd>{planName(company)}</dd>
          <dt>Статус</dt>
          <dd>
            <PeriodBadge company={company} />
          </dd>
          <dt>Початок підписки</dt>
          <dd>{date(access.period_start)}</dd>
          <dt>Завершення підписки</dt>
          <dd>{date(access.period_end)}</dd>
          <dt>Вільні слоти для авто</dt>
          <dd>{availableSlots(company)}</dd>
        </dl>
        <Quota company={company} />
        {!company.billing_admin && (
          <Unavailable>
            {focus === "slots"
              ? "Додавання слотів"
              : focus === "plan"
                ? "Зміна тарифу"
                : "Призначення й продовження тарифу, додавання слотів та пробний період"}
            {" потребує адміністративного підключення Billing."}
          </Unavailable>
        )}
      </Panel>
      {company.billing_admin && (
        <BillingOperations
          id={company.id}
          focus={focus}
          onProjection={onProjection}
        />
      )}
      {staff.can_finance ? (
        <Finance key={company.id} id={company.id} />
      ) : (
        <Panel title="Платежі">
          <Empty title="Перегляд оплат недоступний вашій ролі" />
        </Panel>
      )}
    </>
  );
}
function Quota({ company: c }: { company: Row }) {
  const rows = [
    {
      label: "Тарифна місткість автомобілів",
      used: c.usage?.vehicles,
      limit: c.access_incomplete ? null : c.access?.vehicle_capacity,
      note: "Квотні одиниці, а не всі автомобілі в історії",
    },
    {
      label: "Активні працівники",
      used: c.usage?.employees,
      limit: c.access_incomplete ? null : c.access?.employee_seats,
      note: "Без власника · лише активні облікові записи",
    },
  ];
  return (
    <div className="cc-panel-body">
      {rows.map((r) => {
        const known = typeof r.used === "number" && typeof r.limit === "number",
          over = known && r.used > r.limit,
          width = known
            ? r.limit > 0
              ? Math.min(100, (r.used / r.limit) * 100)
              : r.used > 0
                ? 100
                : 0
            : 0;
        return (
          <div className={"cc-quota " + (over ? "over" : "")} key={r.label}>
            <h3>{r.label}</h3>
            <strong>
              {r.used ?? "—"} <span>/ {r.limit ?? "—"}</span>
            </strong>
            <div className="cc-quota-track" aria-hidden="true">
              <div style={{ width: width + "%" }} />
            </div>
            <small>{r.note}</small>
            {over && <small>Понад ліміт на {r.used - r.limit}</small>}
          </div>
        );
      })}
      <p className="cc-quota-help">
        <AlertTriangle size={16} />
        <span>
          Квоту займають неархівні авто та донори із залишками або резервом,
          зокрема архівні. Кожен донор враховується один раз.
        </span>
      </p>
      <p className="cc-caption">
        Чинні додаткові пакети входять у дозволену місткість. Перевищення не є
        доказом несплати.
      </p>
    </div>
  );
}
function BusinessActivity({ company: c }: { company: Row }) {
  return (
    <Panel
      title="Бізнес-активність"
      subtitle="Час останньої складської операції"
    >
      {c.business_activity_at ? (
        <div className="cc-panel-body">
          <strong>{date(c.business_activity_at)}</strong>
          <p>Детальну стрічку подій не підключено.</p>
        </div>
      ) : (
        <Empty title="Операцію не зафіксовано">
          Відсутність запису не доводить, що клієнт неактивний.
        </Empty>
      )}
      <p className="cc-panel-foot">
        {c.business_activity_coverage === "warehouse stock operations only"
          ? "Покриття: складські операції Warehouse."
          : "Покриття бізнес-активності неповне."}{" "}
        Останній вхід показано окремо в розділі працівників.
      </p>
    </Panel>
  );
}
function People({ company }: { company: Row }) {
  const roles: Record<string, string> = {
    DIRECTOR: "Власник",
    MANAGER: "Адміністратор",
    WORKER: "Працівник",
  };
  return (
    <Panel
      title="Власник і працівники"
      subtitle="Власник не займає місце працівника"
    >
      {Array.isArray(company.people) && company.people.length ? (
        <>
          <table className="cc-team-table">
            <thead>
              <tr>
                <th>Учасник</th>
                <th>Роль</th>
                <th>Стан облікового запису</th>
                <th>Останній вхід</th>
              </tr>
            </thead>
            <tbody>
              {company.people.map((p: Row) => (
                <tr key={p.id}>
                  <td>
                    {p.name || "Ім’я недоступне"}
                    <small>{p.email}</small>
                  </td>
                  <td>{roles[p.role] || p.role}</td>
                  <td>
                    <Badge tone={p.active ? "good" : "neutral"}>
                      {p.active ? "Активний" : "Вимкнений"}
                    </Badge>
                  </td>
                  <td>{date(p.last_login_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="cc-team-cards">
            {company.people.map((p: Row) => (
              <article className="cc-client-card" key={p.id}>
                <h3>{p.name || "Ім’я недоступне"}</h3>
                <p className="cc-wrap">{p.email}</p>
                <div className="cc-card-data">
                  <div>
                    <small>Роль</small>
                    {roles[p.role] || p.role}
                  </div>
                  <div>
                    <small>Останній вхід</small>
                    {date(p.last_login_at)}
                  </div>
                </div>
                <div className="cc-tagline">
                  <Badge tone={p.active ? "good" : "neutral"}>
                    {p.active ? "Активний" : "Вимкнений"}
                  </Badge>
                </div>
              </article>
            ))}
          </div>
        </>
      ) : (
        <Empty title="Дані про працівників недоступні" />
      )}
      <p className="cc-panel-foot">
        Зміна ролі, запрошення та відновлення доступу очікують адміністративного
        підключення Warehouse.
      </p>
    </Panel>
  );
}
function Notes({ id }: { id: string }) {
  const [revision, refresh] = useRevision(),
    request = useLoad<Row[]>(
      "/companies/" + encodeURIComponent(id) + "/notes",
      revision,
    ),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  return (
    <Panel
      title="Внутрішні нотатки"
      subtitle="Лише для команди · не надсилаються клієнту"
    >
      <div className="cc-panel-body">
        <Feedback
          loading={request.loading}
          error={request.error}
          retry={refresh}
        />
        {request.data &&
          (request.data.length ? (
            request.data.map((n) => (
              <article className="cc-note" key={n.id}>
                <p>{n.text}</p>
                <small>{date(n.created_at)}</small>
              </article>
            ))
          ) : (
            <Empty title="Нотаток поки немає" />
          ))}
        <form
          className="cc-form"
          onSubmit={async (e) => {
            e.preventDefault();
            const form = e.currentTarget,
              text = new FormData(form).get("text");
            setBusy(true);
            setError("");
            try {
              await api(
                "/companies/" + encodeURIComponent(id) + "/notes",
                "POST",
                { text },
              );
              form.reset();
              refresh();
            } catch (e) {
              setError((e as Error).message);
            } finally {
              setBusy(false);
            }
          }}
        >
          <label>
            Нова нотатка
            <textarea name="text" required maxLength={4000} />
          </label>
          <Feedback error={error} />
          <button className="cc-primary" disabled={busy}>
            {busy ? "Зберігаємо…" : "Зберегти нотатку"}
          </button>
        </form>
      </div>
    </Panel>
  );
}
function Finance({ id }: { id: string }) {
  const [value, setValue] = useState<Row | null>(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  return (
    <Panel title="Історія оплат">
      <div className="cc-panel-body">
        <button
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            setError("");
            setValue(null);
            try {
              setValue(
                await api("/companies/" + encodeURIComponent(id) + "/finance"),
              );
            } catch (e) {
              setError((e as Error).message);
            } finally {
              setBusy(false);
            }
          }}
        >
          Завантажити історію оплат
        </button>
        <Feedback loading={busy} error={error} />
        {!value && !busy && !error && (
          <Empty title="Історію оплат ще не завантажено">
            Чинний тарифний період не доводить оплату. Для перевірки
            скористайтеся наявним дозволеним джерелом.
          </Empty>
        )}
        {value &&
          (value.state === "fresh" ? (
            <>
              <p>
                Останні доступні записи · {value.environment}. Підсумки з
                неповної історії не обчислюються.
              </p>
              {Object.entries({
                invoices: "Рахунки",
                paid_periods: "Оплачені періоди",
                payments: "Підтверджені платежі",
                reversals: "Повернення",
                reviews: "Потребують звірки",
              }).map(([key, label]) => (
                <section className="cc-finance-section" key={key}>
                  <h3>{label}</h3>
                  {value[key]?.length ? (
                    value[key].map((r: Row) => (
                      <article className="cc-finance-record" key={r.id}>
                        <strong>{r.status || r.reason || "Запис"}</strong>
                        {!["reviews", "paid_periods"].includes(key) && (
                          <span>{money(r)}</span>
                        )}
                        <small>
                          {date(
                            r.created_at || r.starts_at || r.effective_from,
                          )}
                          {(r.ends_at || r.effective_until) &&
                            " → " + date(r.ends_at || r.effective_until)}
                        </small>
                      </article>
                    ))
                  ) : (
                    <p>У доступній вибірці записів немає.</p>
                  )}
                </section>
              ))}
            </>
          ) : (
            <Empty title="Фінансове джерело недоступне">
              {reasonName[value.reason] ||
                "Дані не підтверджено. Невідомі значення не замінюються нулями."}
            </Empty>
          ))}
      </div>
    </Panel>
  );
}
function Assignment({
  company,
  staffOptions,
  error: staffError,
  onSaved,
}: {
  company: Row;
  staffOptions: Staff[];
  error: string;
  onSaved: () => void;
}) {
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  return (
    <Panel title="Призначення менеджера або доступу">
      <div className="cc-panel-body">
        <Feedback error={staffError} />
        <form
          className="cc-form"
          onSubmit={async (e) => {
            e.preventDefault();
            setBusy(true);
            setError("");
            setNotice("");
            const staff_id = new FormData(e.currentTarget).get("staff_id");
            try {
              await api(
                "/companies/" + encodeURIComponent(company.id) + "/assign",
                "POST",
                { staff_id },
              );
              setNotice("Призначення збережено");
              onSaved();
            } catch (e) {
              setError((e as Error).message);
            } finally {
              setBusy(false);
            }
          }}
        >
          <label>
            Співробітник
            <select
              name="staff_id"
              defaultValue={company.manager_id || ""}
              required
            >
              <option value="" disabled>
                Оберіть співробітника
              </option>
              {staffOptions
                .filter(
                  (s) => s.active && ["Manager", "Support"].includes(s.role),
                )
                .map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.username} ·{" "}
                    {s.role === "Manager" ? "Менеджер" : "Підтримка"}
                  </option>
                ))}
            </select>
          </label>
          <p className="cc-caption">
            Менеджер замінює відповідального; підтримка отримує доступ до
            контексту компанії.
          </p>
          <button
            disabled={
              busy ||
              !staffOptions.some(
                (s) => s.active && ["Manager", "Support"].includes(s.role),
              )
            }
          >
            Призначити
          </button>
          <Feedback error={error} />
          {notice && <p role="status">{notice}</p>}
        </form>
      </div>
    </Panel>
  );
}
function CompanyTasks({ id, revision }: { id: string; revision: number }) {
  const [localRevision, retry] = useRevision();
  const tasks = useLoad<Row[]>(
    "/tasks?" + new URLSearchParams({ company_id: id }),
    revision + localRevision,
  );
  return (
    <Panel
      title="Завдання за клієнтом"
      action={
        <a href={"#/queue?" + new URLSearchParams({ company: id })}>
          Відкрити завдання →
        </a>
      }
    >
      <Feedback error={tasks.error} loading={tasks.loading} retry={retry} />
      {tasks.data &&
        (tasks.data.length ? (
          <div className="cc-panel-body cc-audit-list">
            {tasks.data.slice(0, 4).map((task) => (
              <article key={task.id}>
                <div>
                  <strong>{task.next_action}</strong>
                  <small>{task.assignee_name}</small>
                </div>
                <Badge>{taskStatuses[task.status] || "Стан невідомий"}</Badge>
              </article>
            ))}
          </div>
        ) : (
          <Empty title="Завдань поки немає" />
        ))}
    </Panel>
  );
}

export default function CompanyProfile({
  id,
  section,
  query,
  staff,
  staffOptions,
  staffError,
  revision,
}: {
  id: string;
  section: Section;
  query: URLSearchParams;
  staff: Staff;
  staffOptions: Staff[];
  staffError: string;
  revision: number;
}) {
  const [localRevision, reload] = useRevision();
  const request = useLoad<Row>(
    "/companies/" + encodeURIComponent(id),
    revision + localRevision,
  );
  const [taskOpen, setTaskOpen] = useState(false);
  const [taskNotice, setTaskNotice] = useState("");
  const [stockVehicle, setStockVehicle] = useState<Row>();
  const [projection, setProjection] = useState<Row>();
  const [taskRevision, refreshTasks] = useRevision();
  const tabs = useRef<HTMLElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const from = new URLSearchParams(query.get("from") || "");
  const href = (next: Section, action?: string) => {
    const location = profileHref(id, next, from);
    return action
      ? location +
          (location.includes("?") ? "&" : "?") +
          new URLSearchParams({ action })
      : location;
  };
  useEffect(() => {
    if (request.data && document.activeElement === document.body)
      heading.current?.focus({ preventScroll: true });
    const selected = tabs.current?.querySelector<HTMLElement>(
      "[aria-current=page]",
    );
    if (selected && tabs.current) {
      const el = tabs.current;
      el.scrollLeft = selected.offsetLeft - el.offsetLeft - 12;
    }
  }, [section, request.data]);

  const company =
    request.data &&
    (projection
      ? { ...request.data, ...projection, access_incomplete: false }
      : request.data);
  return (
    <>
      <a className="cc-back" href={directoryBack(from)}>
        ← До списку клієнтів
      </a>
      <Feedback
        loading={request.loading}
        error={request.error}
        retry={reload}
      />
      {!company && <PageHeader title="Профіль клієнта" />}
      {taskNotice && (
        <p role="status">
          {taskNotice} <a href="#/queue">Відкрити завдання →</a>
        </p>
      )}
      {company && (
        <>
          <div className="cc-profile-head">
            <span className="cc-company-logo large">
              <Box size={23} />
            </span>
            <div>
              <h1 ref={heading} tabIndex={-1}>
                {company.display_name}
              </h1>
              <p>
                {[company.owner_name, company.owner_email, company.owner_phone]
                  .filter(Boolean)
                  .join(" · ") || "Немає контактних даних"}
              </p>
            </div>
            <div className="cc-actions">
              <a className="cc-button" href={href("notes")}>
                <StickyNote size={16} /> Нотатки
              </a>
              <button className="cc-button" onClick={() => setTaskOpen(true)}>
                <Plus size={16} /> Завдання
              </button>
            </div>
          </div>
          {company.state === "stale" && (
            <p className="cc-stale" role="status">
              Дані профілю застаріли · отримано {date(company.fetched_at)}
            </p>
          )}
          <div className="cc-profile-summary cc-release-summary">
            <div>
              <small>Акаунт</small>
              <strong>
                {company.owner_active === true
                  ? "Активний"
                  : company.owner_active === false
                    ? "Вимкнений"
                    : "Немає даних"}
              </strong>
              {company.account_kind === "test" && (
                <Badge>Підтверджений тестовий</Badge>
              )}
              {company.account_kind === "demo" && (
                <Badge>Демонстраційний</Badge>
              )}
            </div>
            <div>
              <small>Тариф</small>
              <strong>{planName(company)}</strong>
              <PeriodBadge company={company} />
            </div>
            <div>
              <small>Авто у квоті</small>
              <strong>
                {company.usage?.vehicles ?? "—"} · вільно{" "}
                {availableSlots(company)}
              </strong>
            </div>
            <div>
              <small>Активні працівники</small>
              <strong>{company.usage?.employees ?? "—"}</strong>
            </div>
            <div>
              <small>Кінець підписки</small>
              <strong>
                {date(
                  company.access_incomplete
                    ? undefined
                    : company.access?.period_end,
                )}
              </strong>
            </div>
          </div>
          <div className="cc-profile-actions" aria-label="Швидкі дії">
            {actions.map(({ title, section: target, anchor }) => (
              <a
                className={
                  "cc-button" +
                  (target === section &&
                  (anchor ?? null) === query.get("action")
                    ? " cc-action-active"
                    : "")
                }
                key={title}
                href={href(target, anchor)}
              >
                {title}
              </a>
            ))}
          </div>
          <nav
            ref={tabs}
            className="cc-profile-tabs"
            aria-label="Розділи профілю"
          >
            {sections.map((key) => (
              <a
                key={key}
                href={href(key)}
                aria-current={section === key ? "page" : undefined}
              >
                {titles[key]}
              </a>
            ))}
          </nav>
          {section === "overview" && (
            <div className="cc-profile-grid">
              <div>
                <Panel title="Використання тарифу">
                  <Quota company={company} />
                </Panel>
                <BusinessActivity company={company} />
              </div>
              <div>
                <Panel title="Відповідальний">
                  <dl className="cc-keyvalues cc-panel-body">
                    <dt>Менеджер CRM</dt>
                    <dd>
                      {managerName(company.manager_id, staff, staffOptions)}
                    </dd>
                    <dt>Реєстрація</dt>
                    <dd>{date(company.registered_at)}</dd>
                  </dl>
                  <div className="cc-panel-body cc-actions">
                    <a href={href("access")}>Доступ →</a>
                    <a href={href("products")}>Продукти →</a>
                  </div>
                </Panel>
                <CompanyTasks id={id} revision={revision + taskRevision} />
              </div>
            </div>
          )}
          {company.warehouse_admin &&
            (section === "garage" || section === "stock") && (
              <WarehouseInventory
                key={section}
                id={id}
                kind={section === "garage" ? "vehicles" : "parts"}
                staff={staff}
                test={company.account_kind === "test"}
                vehicle={stockVehicle}
                onVehicle={(vehicle) => {
                  setStockVehicle(vehicle);
                  if (vehicle) window.location.hash = href("stock");
                }}
              />
            )}
          {!company.warehouse_admin && section === "garage" && (
            <Panel title="Гараж клієнта">
              <dl className="cc-keyvalues cc-panel-body">
                <dt>Авто, які займають тарифну квоту</dt>
                <dd>{company.usage?.vehicles ?? "Немає даних"}</dd>
                <dt>Вільні слоти</dt>
                <dd>{availableSlots(company)}</dd>
              </dl>
              <Unavailable>
                Для перегляду автомобілів, додавання, редагування, архівування й
                видалення потрібен адміністративний доступ до гаража цього
                клієнта у Warehouse.
              </Unavailable>
              {company.account_kind === "test" && (
                <p className="cc-panel-foot">
                  Тестовий акаунт підтверджено. Для очищення потрібен окремий
                  дозвіл Warehouse.
                </p>
              )}
            </Panel>
          )}
          {!company.warehouse_admin && section === "stock" && (
            <Panel title="Склад клієнта">
              <dl className="cc-keyvalues cc-panel-body">
                <dt>Остання складська операція</dt>
                <dd>{date(company.business_activity_at)}</dd>
              </dl>
              <Unavailable>
                Для пошуку запчастин, зміни цін, кількості або залишків потрібен
                адміністративний доступ до складу цього клієнта у Warehouse.
              </Unavailable>
            </Panel>
          )}
          {section === "finance" && (
            <Tariff
              company={company}
              staff={staff}
              focus={query.get("action")}
              onProjection={setProjection}
            />
          )}
          {section === "people" &&
            (company.warehouse_admin ? (
              <WarehouseAccount
                id={id}
                mode="team"
                staff={staff}
                fallback={<People company={company} />}
              />
            ) : (
              <People company={company} />
            ))}
          {section === "vin" &&
            (company.warehouse_admin ? (
              <WarehouseVin id={id} />
            ) : (
              <Panel title="VIN та ліміти">
                <dl className="cc-keyvalues cc-panel-body">
                  <dt>Тарифний ліміт</dt>
                  <dd>Немає даних</dd>
                  <dt>Використано нових VIN</dt>
                  <dd>Немає даних</dd>
                  <dt>Залишок</dt>
                  <dd>Немає даних</dd>
                  <dt>Повторні запити з кешу</dt>
                  <dd>Немає даних</dd>
                  <dt>Останні запити</dt>
                  <dd>Немає даних</dd>
                </dl>
              </Panel>
            ))}
          {section === "access" && (
            <>
              {company.warehouse_admin ? (
                <WarehouseAccount id={id} mode="access" staff={staff} />
              ) : (
                <Panel title="Доступ клієнта">
                  <Unavailable>
                    Блокування й відновлення клієнтського доступу потребують
                    адміністративного підключення Warehouse.
                  </Unavailable>
                  <div className="cc-panel-body">
                    <a href={href("people")}>
                      Переглянути доступ учасників команди →
                    </a>
                  </div>
                </Panel>
              )}
              {staff.can_assign && (
                <Assignment
                  company={company}
                  staffOptions={staffOptions}
                  error={staffError}
                  onSaved={reload}
                />
              )}
            </>
          )}
          {section === "profile" &&
            (company.warehouse_admin ? (
              <WarehouseAccount id={id} mode="profile" staff={staff} />
            ) : (
              <Panel title="Профіль і контакт">
                <dl className="cc-keyvalues cc-panel-body">
                  <dt>Клієнт</dt>
                  <dd>{company.display_name}</dd>
                  <dt>Основний контакт</dt>
                  <dd>{company.owner_name || "Немає даних"}</dd>
                  <dt>Email</dt>
                  <dd>{company.owner_email || "Немає даних"}</dd>
                </dl>
                <Unavailable>
                  Для редагування контактів і назви потрібне адміністративне
                  підключення Warehouse.
                </Unavailable>
              </Panel>
            ))}
          {section === "products" && (
            <Panel title="Продукти клієнта">
              <div className="cc-panel-body">
                <p>
                  <strong>Warehouse</strong> ·{" "}
                  <a href={href("garage")}>Гараж клієнта →</a>
                </p>
                <p>
                  <strong>Billing</strong> ·{" "}
                  {company.links?.some(
                    (link: Row) =>
                      link.system === "billing" && link.status === "verified",
                  )
                    ? "Зв’язок підтверджено"
                    : "Зв’язок потребує перевірки"}
                </p>
              </div>
            </Panel>
          )}
          {section === "activity" && <BusinessActivity company={company} />}
          {section === "notes" && <Notes key={id} id={id} />}
          {section === "history" && (
            <>
              {company.warehouse_admin && staff.role !== "Support" && (
                <WarehouseAccount id={id} mode="history" staff={staff} />
              )}
              <ActivityLog
                companyId={id}
                revision={revision + localRevision + taskRevision}
              />
            </>
          )}
          {taskOpen && (
            <TaskComposer
              companyId={id}
              companyName={company.display_name}
              staff={staff}
              onClose={() => setTaskOpen(false)}
              onSaved={() => {
                setTaskNotice("Завдання збережено");
                refreshTasks();
              }}
            />
          )}
        </>
      )}
    </>
  );
}
