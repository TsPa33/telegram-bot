import { useState } from "react";
import {
  ArrowRight,
  Boxes,
  CarFront,
  ClipboardList,
  Search,
  Wallet,
} from "lucide-react";
import { date, type Row } from "./api";
import { directoryBack, profileHref, periodCount } from "./model";
import {
  Empty,
  Feedback,
  PageHeader,
  Panel,
  useLoad,
  useRevision,
} from "./shared";
import { TaskSummary } from "./Tasks";

const shortcuts = [
  { href: "#/clients?manage=finance", label: "Тарифи та слоти", Icon: Wallet },
  { href: "#/clients?manage=garage", label: "Гаражі клієнтів", Icon: CarFront },
  { href: "#/queue", label: "Завдання", Icon: ClipboardList },
  { href: "#/catalogue", label: "Каталог та ціни", Icon: Boxes },
];

export default function Overview({
  overview,
  loading,
  error,
  retry,
  revision,
}: {
  overview: Row | null;
  loading: boolean;
  error: string;
  retry: () => void;
  revision: number;
}) {
  const [query, setQuery] = useState("");
  const [localRevision, refresh] = useRevision();
  const companies = useLoad<Row>(
    "/companies?limit=5&sort=name&kind=client",
    revision + localRevision,
  );
  const tasks = useLoad<Row[]>("/tasks", revision + localRevision);
  const metrics = [
    {
      label: "Усього клієнтів",
      value: overview?.workspaces,
      href: "#/clients",
    },
    { label: "Активні акаунти", value: overview?.active_clients },
    {
      label: "Чинні підписки",
      value: periodCount(overview, ["ACTIVE"]),
      href: "#/clients?status=ACTIVE",
    },
    {
      label: "Завершуються за 14 днів",
      value: overview?.expiring_14d,
      href: "#/clients?focus=expiring",
    },
    {
      label: "Потребують уваги",
      value: overview?.attention,
      href: "#/clients?focus=attention",
    },
  ];
  return (
    <>
      <PageHeader title="Головна" />
      <div className="cc-home-actions">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            const clean = query.trim();
            location.hash = directoryBack(
              new URLSearchParams(clean ? { q: clean } : {}),
            );
          }}
        >
          <label htmlFor="cc-global-search">Знайти клієнта</label>
          <div className="cc-search-line">
            <input
              id="cc-global-search"
              type="search"
              placeholder="Компанія, ім’я або email"
              maxLength={120}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <button className="cc-primary" type="submit">
              <Search size={17} /> Знайти
            </button>
          </div>
        </form>
        <div className="cc-shortcuts">
          {shortcuts.map(({ href, label, Icon }) => (
            <a className="cc-button" href={href} key={href}>
              <Icon size={17} />
              {label}
            </a>
          ))}
        </div>
      </div>
      <Feedback loading={loading} error={error} retry={retry} />
      <div className="cc-metrics cc-home-metrics">
        {metrics.map(({ label, value, href }) => (
          <article className="cc-metric" key={label}>
            {href ? (
              <a href={href}>
                <span>{label}</span> <ArrowRight size={13} />
              </a>
            ) : (
              <span>{label}</span>
            )}
            <strong>{value ?? "Немає даних"}</strong>
          </article>
        ))}
      </div>
      <div className="cc-two-col">
        <Panel
          title="Бізнес-активність"
          subtitle="Останні зафіксовані складські операції у вибірці з п’яти клієнтів"
        >
          <Feedback
            loading={companies.loading}
            error={companies.error}
            retry={refresh}
          />
          {companies.data &&
            (companies.data.items.length ? (
              companies.data.items.map((c: Row) => (
                <a
                  className="cc-activity-row"
                  href={profileHref(c.id, "activity")}
                  key={c.id}
                >
                  <strong>{c.display_name}</strong>
                  <time>{date(c.business_activity_at)}</time>
                </a>
              ))
            ) : (
              <Empty title="У доступній вибірці немає компаній" />
            ))}
        </Panel>
        <Panel
          title="Завдання команди"
          action={<a href="#/queue">Усі завдання →</a>}
        >
          <Feedback
            loading={tasks.loading}
            error={tasks.error}
            retry={refresh}
          />
          {tasks.data && <TaskSummary tasks={tasks.data} />}
        </Panel>
      </div>
      <Panel title="Бізнес-показники">
        <dl className="cc-keyvalues cc-panel-body">
          <dt>Нові клієнти за 30 днів</dt>
          <dd>{overview?.new_30d ?? "Немає даних"}</dd>
          <dt>Підтверджені надходження</dt>
          <dd>Немає зведених даних</dd>
        </dl>
      </Panel>
    </>
  );
}
