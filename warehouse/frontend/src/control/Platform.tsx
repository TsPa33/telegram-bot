import { useState, type FormEvent } from "react";
import { api, date, staffRole, type Row, type Staff } from "./api";
import {
  Badge,
  Empty,
  Feedback,
  Freshness,
  PageHeader,
  Panel,
  useDialog,
  useLoad,
  useRevision,
} from "./shared";

export function warehouseHref(environment: string, path = "/") {
  if (environment === "staging")
    return "https://confident-sparkle-warehouse-staging.up.railway.app" + path;
}

const operationLabels: Record<string, string> = {
  "notes.write": "Додано нотатку",
  "tasks.write": "Збережено завдання",
  "assignments.write": "Змінено доступ менеджера",
  "staff.update": "Змінено права адміністрації",
  "auth.login": "Вхід до CRM",
  "auth.logout": "Вихід із CRM",
  "auth.password": "Змінено пароль",
  "auth.rotate": "Оновлено захист акаунта",
  "sync.run": "Оновлено дані клієнтів",
};

export function ActivityLog({
  companyId,
  revision,
  allowed = true,
}: {
  companyId?: string;
  revision: number;
  allowed?: boolean;
}) {
  const [localRevision, retry] = useRevision();
  const endpoint = companyId
    ? "/companies/" + encodeURIComponent(companyId) + "/history"
    : "/audit";
  const { data, error, loading } = useLoad<Row[]>(
    allowed ? endpoint : null,
    revision + localRevision,
  );
  return (
    <Panel
      title={companyId ? "Історія змін профілю" : "Останні адміністративні дії"}
    >
      {!allowed && <Empty title="Доступ має власник платформи" />}
      <Feedback loading={loading} error={error} retry={retry} />
      {data &&
        (data.length ? (
          <div className="cc-panel-body cc-audit-list">
            {data.map((event) => (
              <article key={event.id}>
                <div>
                  <strong>
                    {operationLabels[event.permission] || "Службова подія CRM"}
                  </strong>
                  <small>
                    {[event.actor_name || "Системний запис", event.company_name]
                      .filter(Boolean)
                      .join(" · ")}
                  </small>
                  {event.reason && <p>{event.reason}</p>}
                </div>
                <div>
                  <Badge tone={event.result === "success" ? "good" : "warn"}>
                    {event.result === "success"
                      ? "Виконано"
                      : "Потребує перевірки"}
                  </Badge>
                  <small>{date(event.occurred_at)}</small>
                </div>
              </article>
            ))}
          </div>
        ) : (
          <Empty title="Адміністративних дій поки немає" />
        ))}
    </Panel>
  );
}

function StaffEditor({
  member,
  passwordOnly,
  onCancel,
  onSaved,
}: {
  member: Staff;
  passwordOnly: boolean;
  onCancel: () => void;
  onSaved: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const dialog = useDialog(true, () => {
    if (!busy) onCancel();
  });
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      await api("/staff/" + encodeURIComponent(member.id), "PATCH", {
        role: form.get("role"),
        active: form.has("active"),
        finance: form.has("finance"),
        reason: String(form.get("reason")).trim(),
        ...(passwordOnly
          ? { current_password: form.get("verification") }
          : { mfa_code: form.get("verification") }),
      });
      onSaved();
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <dialog
      ref={dialog}
      className="cc-dialog"
      aria-labelledby="cc-admin-editor-title"
    >
      <header>
        <h2 id="cc-admin-editor-title">Права користувача {member.username}</h2>
      </header>
      <form className="cc-staff-editor" onSubmit={(e) => void save(e)}>
        <label>
          Роль
          <select name="role" aria-label="Роль" defaultValue={member.role}>
            {Object.entries(staffRole).map(([role, label]) => (
              <option key={role} value={role}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label>
          <input type="checkbox" name="active" defaultChecked={member.active} />{" "}
          Доступ до CRM
        </label>
        <label>
          <input
            type="checkbox"
            name="finance"
            defaultChecked={member.finance_enabled}
          />{" "}
          Перегляд платежів
        </label>
        <label>
          Причина зміни{" "}
          <input name="reason" required minLength={3} maxLength={300} />
        </label>
        <label>
          {passwordOnly ? "Ваш пароль" : "Код підтвердження"}
          <input
            name="verification"
            required
            type={passwordOnly ? "password" : "text"}
            autoComplete={passwordOnly ? "current-password" : "one-time-code"}
            inputMode={passwordOnly ? undefined : "numeric"}
            maxLength={passwordOnly ? 128 : 6}
            pattern={passwordOnly ? undefined : "[0-9]{6}"}
          />
        </label>
        <p>
          У користувача завершаться активні сесії. Зміна ролі скидає призначених
          клієнтів.
        </p>
        <Feedback error={error} loading={busy} />
        <div className="cc-actions">
          <button className="cc-primary" type="submit" disabled={busy}>
            Підтвердити зміни
          </button>
          <button
            className="cc-button"
            type="button"
            onClick={onCancel}
            disabled={busy}
          >
            Скасувати
          </button>
        </div>
      </form>
    </dialog>
  );
}

export function Administrators({
  staff,
  members,
  error,
  loading,
  passwordOnly,
  refresh,
}: {
  staff: Staff;
  members: Staff[];
  error: string;
  loading: boolean;
  passwordOnly: boolean;
  refresh: () => void;
}) {
  const [selected, setSelected] = useState<Staff | null>(null);
  const [notice, setNotice] = useState("");
  return (
    <>
      <PageHeader title="Адміністратори" />
      <Panel title="Доступ до CarPot CRM">
        {!staff.can_assign && (
          <Empty title="Список доступний адміністрації платформи" />
        )}
        <Feedback loading={loading} error={error} retry={refresh} />
        {notice && (
          <p className="cc-panel-body" role="status">
            {notice}
          </p>
        )}
        <div className="cc-panel-body cc-audit-list">
          {members.map((member) => (
            <article key={member.id}>
              <div>
                <strong>{member.username}</strong>
                <small>
                  {staffRole[member.role]} ·{" "}
                  {member.active ? "Доступ увімкнено" : "Доступ вимкнено"}
                </small>
              </div>
              {staff.role === "Owner" && staff.id !== member.id && (
                <button
                  className="cc-button"
                  onClick={() => {
                    setSelected(member);
                    setNotice("");
                  }}
                  aria-haspopup="dialog"
                >
                  Змінити права
                </button>
              )}
            </article>
          ))}
        </div>
        {selected && (
          <StaffEditor
            key={selected.id}
            member={selected}
            passwordOnly={passwordOnly}
            onCancel={() => setSelected(null)}
            onSaved={() => {
              setSelected(null);
              setNotice("Права адміністрації оновлено.");
              refresh();
            }}
          />
        )}
      </Panel>
    </>
  );
}

export function ServiceStatus({ revision }: { revision: number }) {
  const [localRevision, retry] = useRevision();
  const status = useLoad<Row>("/readiness", revision + localRevision);
  return (
    <>
      <PageHeader title="Стан системи" />
      <Panel title="Сервіси">
        <Feedback loading={status.loading} error={status.error} retry={retry} />
        {status.data && (
          <div className="cc-panel-body">
            <p>
              <strong>CarPot CRM</strong> · доступна
            </p>
            <Freshness source={status.data.source} />
          </div>
        )}
      </Panel>
    </>
  );
}

export function Catalogue({ environment }: { environment: string }) {
  const href = warehouseHref(environment, "/administration/catalogue/import");
  return (
    <>
      <PageHeader title="Каталог та ціни" />
      <Panel title="Глобальний каталог">
        <dl className="cc-keyvalues cc-panel-body">
          {[
            "Ринкові пропозиції",
            "Пропозиції з OEM",
            "Пропозиції з цінами",
            "Останній імпорт",
          ].map((metric) => (
            <div className="cc-keyvalue-pair" key={metric}>
              <dt>{metric}</dt>
              <dd>Немає даних</dd>
            </div>
          ))}
        </dl>
        {href && (
          <div className="cc-panel-body">
            <a className="cc-button" href={href}>
              Імпорт та історія у Warehouse
            </a>
            <p>Потрібен окремий дозвіл адміністратора каталогу у Warehouse.</p>
          </div>
        )}
      </Panel>
    </>
  );
}
