import {
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import { api, date, type Row, type Staff } from "./api";
import { Badge, Empty, Feedback, Panel, useDialog } from "./shared";
import {ClientVehicleIntake,ClientCatalogueChange} from "./ClientVehicleIntake";

type Payload = { args: Row; reason?: string };
type Run = (action: string, payload: Payload) => Promise<Row>;

function gateway(
  id: string,
  action: string,
  payload: Payload,
  requestId: string,
) {
  return api(
    "/companies/" + encodeURIComponent(id) + "/warehouse/" + action,
    "POST",
    {
      ...payload,
      request_id: requestId,
    },
  );
}

function useResource(id: string, action: string, args: Row, revision: number) {
  const key = JSON.stringify(args);
  const [state, setState] = useState<{
    data?: Row;
    error?: string;
    loading: boolean;
  }>({ loading: true });
  useEffect(() => {
    let current = true;
    setState({ loading: true });
    gateway(id, action, { args: JSON.parse(key) }, crypto.randomUUID())
      .then((data) => {
        if (current) setState({ data, loading: false });
      })
      .catch((error) => {
        if (current) setState({ error: error.message, loading: false });
      });
    return () => {
      current = false;
    };
  }, [id, action, key, revision]);
  return state;
}

function useCommand(id: string) {
  const previous = useRef<{ fingerprint: string; requestId: string } | null>(
    null,
  );
  const run: Run = (action, payload) => {
    const fingerprint = JSON.stringify([action, payload]);
    if (previous.current?.fingerprint !== fingerprint) {
      previous.current = { fingerprint, requestId: crypto.randomUUID() };
    }
    return gateway(id, action, payload, previous.current.requestId);
  };
  return run;
}

type Field = {
  name: string;
  label: string;
  type?: string;
  required?: boolean;
  options?: [string, string][];
  value?: string | number;
  min?: number;
  step?: string;
};

function CommandDialog({
  title,
  fields,
  children,
  onClose,
  onSave,
}: {
  title: string;
  fields: Field[];
  children?: ReactNode;
  onClose: () => void;
  onSave: (values: Row, reason: string) => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const dialog = useDialog(true, () => {
    if (!busy) onClose();
  });
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const values: Row = Object.fromEntries(new FormData(e.currentTarget));
    const reason = String(values.reason).trim();
    delete values.reason;
    for (const field of fields) {
      if (field.name === "year" || field.name === "quantity") {
        values[field.name] =
          values[field.name] === "" ? null : Number(values[field.name]);
      }
      if (
        ["vin", "donor_id", "vehicle_id", "selling_price"].includes(
          field.name,
        ) &&
        values[field.name] === ""
      ) {
        values[field.name] = null;
      }
    }
    setBusy(true);
    setError("");
    try {
      await onSave(values, reason);
    } catch (error) {
      setError((error as Error).message);
      setBusy(false);
    }
  }
  return (
    <dialog
      ref={dialog}
      className="cc-dialog"
      aria-labelledby="cc-warehouse-command-title"
    >
      <header>
        <h2 id="cc-warehouse-command-title">{title}</h2>
      </header>
      <form onSubmit={(e) => void submit(e)}>
        {children}
        {fields.map((field) => (
          <label key={field.name}>
            {field.label}
            {field.options ? (
              <select
                name={field.name}
                aria-label={field.label}
                defaultValue={field.value}
                required={field.required}
              >
                {field.options.map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            ) : (
              <input
                name={field.name}
                type={field.type || "text"}
                defaultValue={field.value ?? ""}
                required={field.required}
                min={field.min}
                step={field.step}
                maxLength={200}
              />
            )}
          </label>
        ))}
        <label>
          Причина зміни
          <input name="reason" required minLength={3} maxLength={300} />
        </label>
        <Feedback error={error} loading={busy} />
        <div className="cc-actions">
          <button className="cc-primary" disabled={busy}>
            Підтвердити
          </button>
          <button
            type="button"
            className="cc-button"
            disabled={busy}
            onClick={onClose}
          >
            Скасувати
          </button>
        </div>
      </form>
    </dialog>
  );
}

const conditions: [string, string][] = [
  ["used", "Вживана"],
  ["new", "Нова"],
  ["refurbished", "Відновлена"],
  ["damaged", "Пошкоджена"],
  ["unknown", "Невідомо"],
];

const labels: Record<string, string> = {
  "vehicles.create": "Додати автомобіль",
  "vehicles.update": "Редагувати автомобіль",
  "vehicles.archive": "Архівувати авто",
  "vehicles.remove": "Видалити з гаража",
  "vehicles.purge": "Очистити тестові об’єкти",
  "parts.archive": "Архівувати запчастини",
  "parts.create": "Додати запчастину",
  "parts.update": "Редагувати запчастину",
  "parts.price": "Змінити ціну",
  "parts.quantity": "Змінити кількість",
  "account.update": "Змінити ім’я або назву",
  "account.access": "Змінити доступ компанії",
  "team.update": "Змінити доступ працівника",
  "billing.apply": "Оновити тарифні квоти",
};

function fieldsFor(action: string, row: Row, vehicle?: string): Field[] {
  if (action === "vehicles.create" || action === "vehicles.update")
    return [
      {
        name: "manufacturer",
        label: "Марка",
        value: row.manufacturer,
        required: true,
      },
      { name: "model", label: "Модель", value: row.model, required: true },
      {
        name: "year",
        label: "Рік",
        value: row.year,
        type: "number",
        min: 1886,
      },
      { name: "vin", label: "VIN", value: row.vin },
      {
        name: "donor_id",
        label: "Номер донора",
        value: row.donor_id,
        required: action === "vehicles.update",
      },
      { name: "engine", label: "Двигун", value: row.engine },
    ];
  if (action === "parts.price")
    return [
      {
        name: "selling_price",
        label: "Ціна продажу",
        value: row.selling_price,
        type: "number",
        min: 0,
        step: "0.01",
      },
      {
        name: "currency",
        label: "Валюта",
        value: row.currency,
        options: [
          ["USD", "USD"],
          ["UAH", "UAH"],
        ],
      },
    ];
  if (action === "parts.quantity")
    return [
      {
        name: "quantity",
        label: "Фактична кількість",
        value: row.quantity,
        type: "number",
        min: 0,
        required: true,
      },
    ];
  if (action === "parts.create" || action === "parts.update")
    return [
      {
        name: "name",
        label: "Назва запчастини",
        value: row.name,
        required: true,
      },
      { name: "oem_number", label: "OEM", value: row.oem_number },
      { name: "article_number", label: "Артикул", value: row.article_number },
      {
        name: "condition",
        label: "Стан",
        value: row.condition,
        options: conditions,
      },
      ...(action === "parts.create"
        ? [{ name: "vehicle_id", label: "Автомобіль-донор", value: vehicle }]
        : []),
    ];
  return [];
}

function PreviewEffects({ preview }: { preview: Row }) {
  return (
    <div className="cc-operation-preview">
      <strong>{preview.workspace_name}</strong>
      <p>Вибрано об’єктів: {preview.items.length}</p>
      {preview.items.map((item: Row) => (
        <div key={item.id}>
          <strong>{item.label}</strong>
          {item.vin && <small>VIN {item.vin}</small>}
          {preview.operation === "remove" && (
            <p>
              Буде звільнено резерви ({item.reserved_quantity}), списано залишок
              ({item.stock_quantity}). Автомобіль зникне з гаража та архіву;
              деталі буде архівовано. Завершені продажі ({item.completed_sales})
              і журнал зберігаються.
            </p>
          )}
          {preview.operation === "purge" && (
            <p>
              Тестове авто та його тестові деталі будуть видалені. Захищені
              замовлення, резерви й фінансові записи блокують очищення.
            </p>
          )}
          {preview.operation === "archive" && (
            <p>
              Запис буде переміщено до архіву. Історія й складські залишки
              зберігаються.
            </p>
          )}
          {item.orders?.length > 0 && (
            <p>
              Активні замовлення:{" "}
              {item.orders.map((order: Row) => order.number).join(", ")}
            </p>
          )}
          {item.shipped_orders?.length > 0 && (
            <p>Є відправлені замовлення: {item.shipped_orders.join(", ")}.</p>
          )}
          {item.test_parts?.length > 0 && (
            <ul>
              {item.test_parts.map((part: Row) => (
                <li key={part.id}>
                  {part.name} · {part.quantity} шт.
                </li>
              ))}
            </ul>
          )}
        </div>
      ))}
    </div>
  );
}

export function WarehouseInventory({
  id,
  kind,
  staff,
  test,
  vehicle,
  onVehicle,
}: {
  id: string;
  kind: "vehicles" | "parts";
  staff: Staff;
  test: boolean;
  vehicle?: Row;
  onVehicle: (vehicle?: Row) => void;
}) {
  const [revision, setRevision] = useState(0);
  const [query, setQuery] = useState({ q: "", offset: 0, archived: false });
  const [selected, setSelected] = useState<string[]>([]);
  const [editor, setEditor] = useState<{
    action: string;
    row: Row;
    preview?: Row;
    ids?: string[];
  } | null>(null);
  const [intake,setIntake]=useState(false);
  const [change,setChange]=useState<{vehicle:Row;kind:"modification"|"refresh"}|null>(null);
  const [notice, setNotice] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const args = {
    ...query,
    ...(kind === "parts" && vehicle ? { vehicle_id: vehicle.id } : {}),
  };
  const list = useResource(id, kind + ".list", args, revision);
  const run = useCommand(id);
  const vehicles = kind === "vehicles";
  const canWrite = staff.role !== "Support";
  async function preview(operation: string, ids: string[]) {
    setError("");
    setPending(true);
    try {
      const result = await run(kind + ".preview", { args: { operation, ids } });
      setEditor({
        action: kind + "." + operation,
        row: {},
        preview: result,
        ids,
      });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPending(false);
    }
  }
  function refresh() {
    setSelected([]);
    setRevision((value) => value + 1);
  }
  async function save(values: Row, reason: string) {
    if (!editor) return;
    const action = editor.action;
    let args: Row = values;
    if (editor.preview)
      args = {
        ids: editor.ids,
        operation: editor.preview.operation,
        preview_id: editor.preview.preview_id,
        confirm: true,
      };
    else if (editor.row.id)
      args = { id: editor.row.id, version: editor.row.version, values };
    else if (action === "vehicles.create")
      args = {
        ...values,
        vin_intake_mode: "manual",
        accept_base_catalogue: true,
      };
    const result = await run(action, { args, reason });
    if (result.result !== "success")
      throw Error("Warehouse не підтвердив зміну");
    setEditor(null);
    setNotice("Операцію підтверджено в Warehouse.");
    refresh();
  }
  return (
    <Panel title={vehicles ? "Гараж клієнта" : "Склад клієнта"}>
      <div className="cc-panel-body">
        <form
          className="cc-actions cc-stock-search"
          onSubmit={(e) => {
            e.preventDefault();
            const values = new FormData(e.currentTarget);
            setQuery({
              q: String(values.get("q") || ""),
              archived: values.has("archived"),
              offset: 0,
            });
            setSelected([]);
          }}
        >
          <label>
            Пошук{" "}
            <input
              name="q"
              maxLength={120}
              placeholder={
                vehicles
                  ? "Марка, модель, VIN або номер"
                  : "Назва, OEM або артикул"
              }
            />
          </label>
          <label>
            <input type="checkbox" name="archived" /> Архів
          </label>
          <button className="cc-button">Знайти</button>
          {canWrite && (
            <button
              type="button"
              className="cc-primary"
              onClick={() => vehicles ? setIntake(true) : setEditor({ action: kind + ".create", row: {} })}
            >
              {labels[kind + ".create"]}
            </button>
          )}
        </form>
        {vehicle && !vehicles && (
          <button
            className="cc-button"
            onClick={() => {
              onVehicle(undefined);
              setQuery({ ...query, offset: 0 });
            }}
          >
            {vehicle.manufacturer} {vehicle.model} ×
          </button>
        )}
        {notice && <p role="status">{notice}</p>}
        <Feedback
          error={error || list.error}
          loading={pending || list.loading}
          retry={refresh}
        />
        {canWrite && selected.length > 0 && (
          <div className="cc-actions">
            <button
              disabled={pending}
              onClick={() => void preview("archive", selected)}
            >
              Архівувати вибране
            </button>
            {vehicles && canWrite && (
              <button
                disabled={pending}
                onClick={() => void preview("remove", selected)}
              >
                Видалити вибране
              </button>
            )}
            {vehicles && test && staff.role === "Owner" && (
              <button
                disabled={pending}
                onClick={() => void preview("purge", selected)}
              >
                Очистити підтверджені тестові авто
              </button>
            )}
          </div>
        )}
        {list.data &&
          (list.data.items.length ? (
            <div className="cc-table-panel cc-operations-table">
              <table>
                <thead>
                  <tr>
                    {canWrite && <th>Вибір</th>}
                    <th>{vehicles ? "Автомобіль" : "Запчастина"}</th>
                    <th>{vehicles ? "VIN і донор" : "OEM і артикул"}</th>
                    <th>{vehicles ? "Запчастини" : "Залишок / резерв"}</th>
                    <th>{vehicles ? "Статус" : "Ціна"}</th>
                    <th>Дії</th>
                  </tr>
                </thead>
                <tbody>
                  {list.data.items.map((row: Row) => (
                    <tr key={row.id}>
                      {canWrite && (
                        <td>
                          <input
                            type="checkbox"
                            aria-label={
                              "Вибрати " +
                              (row.name || row.manufacturer + " " + row.model)
                            }
                            checked={selected.includes(row.id)}
                            onChange={(e) =>
                              setSelected((previous) =>
                                e.target.checked
                                  ? [...previous, row.id]
                                  : previous.filter((id) => id !== row.id),
                              )
                            }
                          />
                        </td>
                      )}
                      <td>
                        <strong>
                          {vehicles
                            ? [row.manufacturer, row.model, row.year]
                                .filter(Boolean)
                                .join(" ")
                            : row.name}
                        </strong>
                        <small>
                          {vehicles
                            ? [row.generation, row.engine]
                                .filter(Boolean)
                                .join(" · ")
                            : conditions.find(
                                ([value]) => value === row.condition,
                              )?.[1]}
                        </small>
                      </td>
                      <td>
                        {vehicles ? row.vin || "—" : row.oem_number || "—"}
                        <small>
                          {vehicles
                            ? row.donor_id || row.number
                            : row.article_number}
                        </small>
                      </td>
                      <td>
                        {vehicles
                          ? row.registered_parts
                          : `${row.quantity} / ${row.reserved_quantity}`}
                        {!vehicles && (
                          <small>Доступно {row.available_quantity}</small>
                        )}
                      </td>
                      <td>
                        {vehicles
                          ? row.archived
                            ? "Архів"
                            : (
                                {
                                  planned: "Заплановано",
                                  dismantling: "У розборі",
                                  completed: "Завершено",
                                } as Row
                              )[row.status] || row.status
                          : row.selling_price == null
                            ? "—"
                            : row.selling_price + " " + row.currency}
                      </td>
                      <td>
                        <div className="cc-actions">
                          {vehicles && (
                            <button onClick={() => onVehicle(row)}>
                              Запчастини
                            </button>
                          )}
                          {canWrite && !row.archived && (
                            <>
                              <button
                                onClick={() =>
                                  setEditor({ action: kind + ".update", row })
                                }
                              >
                                Редагувати
                              </button>
                              {!vehicles && (
                                <>
                                  <button
                                    onClick={() =>
                                      setEditor({ action: "parts.price", row })
                                    }
                                  >
                                    Ціна
                                  </button>
                                  <button
                                    onClick={() =>
                                      setEditor({
                                        action: "parts.quantity",
                                        row,
                                      })
                                    }
                                  >
                                    Кількість
                                  </button>
                                </>
                              )}
                              {vehicles && canWrite && <><button onClick={()=>setChange({vehicle:row,kind:"modification"})}>Змінити модифікацію</button><button onClick={()=>setChange({vehicle:row,kind:"refresh"})}>Оновити каталог</button></>}
                              {vehicles && canWrite && (
                                <button
                                  disabled={pending}
                                  onClick={() =>
                                    void preview("remove", [row.id])
                                  }
                                >
                                  Видалити
                                </button>
                              )}
                            </>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty
              title={
                vehicles ? "Автомобілів не знайдено" : "Запчастин не знайдено"
              }
            />
          ))}
        {list.data && (
          <div className="cc-pagination">
            <span>Знайдено {list.data.total}</span>
            <div>
              {query.offset > 0 && (
                <button
                  onClick={() => {
                    setSelected([]);
                    setQuery({
                      ...query,
                      offset: Math.max(0, query.offset - 30),
                    });
                  }}
                >
                  Назад
                </button>
              )}
              {list.data.next_offset !== null && (
                <button
                  onClick={() => {
                    setSelected([]);
                    setQuery({ ...query, offset: list.data!.next_offset });
                  }}
                >
                  Далі
                </button>
              )}
            </div>
          </div>
        )}
      </div>
      {intake&&<ClientVehicleIntake id={id} onClose={()=>setIntake(false)} onCreated={()=>{setIntake(false);setNotice("Автомобіль доступний у гаражі.");refresh();}}/>}
      {change&&<ClientCatalogueChange id={id} vehicle={change.vehicle} kind={change.kind} onClose={()=>setChange(null)} onSaved={()=>{setChange(null);refresh();setNotice("Каталог оновлено.");}}/>}
      {editor && (
        <CommandDialog
          title={labels[editor.action]}
          fields={fieldsFor(editor.action, editor.row, vehicle?.id)}
          onClose={() => setEditor(null)}
          onSave={save}
        >
          {editor.preview && <PreviewEffects preview={editor.preview} />}
          {editor.action === "vehicles.create" && (
            <p>
              Автомобіль буде додано за введеними характеристиками з базовим
              каталогом.
            </p>
          )}
          {editor.row.name && <p>{editor.row.name}</p>}
        </CommandDialog>
      )}
    </Panel>
  );
}

export function WarehouseAccount({
  id,
  mode,
  staff,
  fallback,
}: {
  id: string;
  mode: "profile" | "access" | "team" | "history";
  staff: Staff;
  fallback?: ReactNode;
}) {
  const [revision, refresh] = useState(0);
  const [editor, setEditor] = useState<Row | null>(null);
  const [notice, setNotice] = useState("");
  const resource = useResource(
    id,
    mode === "team"
      ? "team.list"
      : mode === "history"
        ? "history.list"
        : "account.read",
    {},
    revision,
  );
  const run = useCommand(id);
  const data = resource.data;
  const action =
    mode === "profile"
      ? "account.update"
      : mode === "team"
        ? "team.update"
        : "account.access";
  const fields: Field[] =
    mode === "profile"
      ? [
          {
            name: "name",
            value: editor?.name,
            label: "Ім’я або назва",
            required: true,
          },
        ]
      : [
          ...(mode === "team"
            ? [
                {
                  name: "role",
                  value: editor?.role,
                  label: "Роль",
                  options: [
                    ["ADMIN", "Адміністратор"],
                    ["MANAGER", "Працівник"],
                  ] as [string, string][],
                },
              ]
            : []),
          {
            name: "active",
            value: String(editor?.active),
            label: "Доступ",
            options: [
              ["true", "Активний"],
              ["false", "Заблокований"],
            ],
          },
        ];
  return (
    <Panel
      title={
        {
          profile: "Профіль і контакт",
          access: "Доступ клієнта",
          team: "Команда клієнта",
          history: "Дії у Warehouse",
        }[mode]
      }
    >
      <Feedback {...resource} retry={() => refresh((value) => value + 1)} />
      {resource.error && fallback}
      {notice && (
        <p className="cc-panel-body" role="status">
          {notice}
        </p>
      )}
      {data && (
        <div className="cc-panel-body">
          {(mode === "profile" || mode === "access") && (
            <>
              <p>
                <strong>{data.name}</strong> ·{" "}
                {data.active ? "Активний" : "Доступ заблоковано"}
              </p>
              <p>
                Запчастини {data.parts} · залишок {data.stock} · резерв{" "}
                {data.reserved} · активні замовлення {data.open_orders}
              </p>
              {(mode === "profile"
                ? staff.role !== "Support"
                : staff.can_assign) && (
                <button onClick={() => setEditor(data)}>
                  {labels[action]}
                </button>
              )}
            </>
          )}
          {mode === "team" &&
            (data.items.length ? (
              <div className="cc-audit-list">
                {data.items.map((member: Row) => (
                  <article key={member.id}>
                    <div>
                      <strong>{member.name}</strong>
                      <small>
                        {member.role === "ADMIN"
                          ? "Адміністратор"
                          : "Працівник"}{" "}
                        · {date(member.last_login_at)}
                      </small>
                    </div>
                    <Badge>{member.active ? "Активний" : "Заблокований"}</Badge>
                    {staff.can_assign && (
                      <button onClick={() => setEditor(member)}>
                        Змінити доступ
                      </button>
                    )}
                  </article>
                ))}
              </div>
            ) : (
              <Empty title="Працівників немає" />
            ))}
          {mode === "history" &&
            (data.items.length ? (
              <div className="cc-audit-list">
                {data.items.map((event: Row) => (
                  <article key={event.request_id}>
                    <div>
                      <strong>
                        {labels[event.action] || "Зміна у Warehouse"}
                      </strong>
                      <small>
                        {event.actor_name || "Адміністрація CarPot"} ·{" "}
                        {date(event.created_at)}
                      </small>
                      {event.reason && <p>{event.reason}</p>}
                    </div>
                    <Badge tone="good">Виконано</Badge>
                  </article>
                ))}
              </div>
            ) : (
              <Empty title="Дій у Warehouse ще немає" />
            ))}
        </div>
      )}
      {editor && (
        <CommandDialog
          title={labels[action]}
          fields={fields}
          onClose={() => setEditor(null)}
          onSave={async (values, reason) => {
            const args: Row = { version: editor.version };
            if (mode === "profile") args.name = values.name;
            else args.is_active = values.active === "true";
            if (mode === "team")
              Object.assign(args, { id: editor.id, role: values.role });
            const result = await run(action, { args, reason });
            if (result.result !== "success")
              throw Error("Warehouse не підтвердив зміну");
            setEditor(null);
            setNotice("Операцію підтверджено в Warehouse.");
            refresh((value) => value + 1);
          }}
        />
      )}
    </Panel>
  );
}

export function WarehouseVin({ id }: { id: string }) {
  const [revision, refresh] = useState(0);
  const request = useResource(id, "vin.read", {}, revision);
  const data = request.data;
  return (
    <Panel title="VIN та ліміти">
      <Feedback {...request} retry={() => refresh((value) => value + 1)} />
      {data && (
        <div className="cc-panel-body">
          <dl className="cc-keyvalues">
            <dt>Ліміт</dt>
            <dd>{data.limit}</dd>
            <dt>Використано нових VIN</dt>
            <dd>{data.used}</dd>
            <dt>Залишок</dt>
            <dd>{data.remaining}</dd>
            <dt>Повторні запити з кешу</dt>
            <dd>{data.cache_hits ?? "Немає даних"}</dd>
          </dl>
          {data.recent.length > 0 && (
            <ul>
              {data.recent.map((row: Row, index: number) => (
                <li key={index}>
                  {date(row.created_at)} ·{" "}
                  {(
                    {
                      rejected: "Відхилено",
                      pending: "Виконується",
                      uncertain: "Потребує перевірки",
                      succeeded: "Виконано",
                    } as Row
                  )[row.status] || "Отримано результат"}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </Panel>
  );
}
