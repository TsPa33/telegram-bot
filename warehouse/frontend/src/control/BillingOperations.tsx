import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, date, money, type Row } from "./api";
import { Feedback, Panel, useDialog } from "./shared";

const actions = [
  ["assign", "Призначити тариф"],
  ["change", "Змінити тариф"],
  ["extend", "Продовжити тариф"],
  ["slots", "Додати слоти"],
  ["trial", "Пробний період"],
  ["grace", "Пільговий період"],
];
const productLabel = (product: Row) =>
  product.kind === "addon"
    ? product.vehicle_capacity + " авто"
    : product.sku.endsWith(".premium")
      ? "Premium"
      : "Standard";

function send(id: string, payload: Row) {
  return api(
    "/companies/" + encodeURIComponent(id) + "/billing/administration",
    "POST",
    {
      request_id: crypto.randomUUID(),
      ...payload,
    },
  );
}

function latest(intervals: Row[]) {
  const now = Date.now();
  return intervals.find(
    (row) =>
      row.kind !== "addon" &&
      Date.parse(row.effective_from) <= now &&
      now < Date.parse(row.effective_until),
  );
}

function Confirmation({
  preview,
  error,
  busy,
  onCancel,
  onConfirm,
}: {
  preview: Row;
  error: string;
  busy: boolean;
  onCancel: () => void;
  onConfirm: (reason: string) => void;
}) {
  const dialog = useDialog(true, () => {
    if (!busy) onCancel();
  });
  const before = latest(preview.before);
  const after = latest(preview.after);
  const last = preview.after.at(-1);
  return (
    <dialog
      ref={dialog}
      className="cc-dialog"
      aria-labelledby="cc-billing-confirm-label"
    >
      <header>
        <h2 id="cc-billing-confirm-label">Підтвердити зміну тарифу</h2>
      </header>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          onConfirm(String(new FormData(e.currentTarget).get("reason")).trim());
        }}
      >
        <dl className="cc-keyvalues">
          <dt>До зміни</dt>
          <dd>{before ? productLabel(before) : "Без чинного тарифу"}</dd>
          <dt>Після зміни</dt>
          <dd>{after ? productLabel(after) : "Без чинного тарифу"}</dd>
          <dt>Остання зміна</dt>
          <dd>
            {last &&
              `${last.vehicle_capacity} авто · до ${date(last.effective_until)}`}
          </dd>
        </dl>
        <p>
          Це адміністративне призначення для тестового акаунта. Сума до сплати —
          0 грн.
        </p>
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
            onClick={onCancel}
          >
            Скасувати
          </button>
        </div>
      </form>
    </dialog>
  );
}

export default function BillingOperations({
  id,
  focus,
  onProjection,
}: {
  id: string;
  focus: string | null;
  onProjection: (data: Row) => void;
}) {
  const [catalogue, setCatalogue] = useState<Row>();
  const [operation, setOperation] = useState(
    focus === "slots" ? "slots" : focus === "plan" ? "change" : "assign",
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [preview, setPreview] = useState<Row>();
  const prior = useRef<{ reason: string; requestId: string } | null>(null);
  useEffect(() => {
    setOperation(
      focus === "slots" ? "slots" : focus === "plan" ? "change" : "assign",
    );
  }, [focus]);
  useEffect(() => {
    let live = true;
    send(id, { phase: "view" })
      .then((data) => {
        if (live) setCatalogue(data);
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [id]);
  const products =
    catalogue?.products.filter(
      (product: Row) =>
        product.kind === (operation === "slots" ? "addon" : "base"),
    ) || [];
  const needsProduct = ["assign", "change", "slots", "trial"].includes(
    operation,
  );
  async function prepare(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const submission = {
      operation,
      sku: needsProduct ? new FormData(e.currentTarget).get("sku") : null,
    };
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const value = await send(id, { phase: "preview", ...submission });
      prior.current = null;
      setPreview({ ...value, submission });
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function confirm(reason: string) {
    if (!preview) return;
    if (!prior.current || prior.current.reason !== reason)
      prior.current = { reason, requestId: crypto.randomUUID() };
    setBusy(true);
    setError("");
    try {
      const result = await send(id, {
        phase: "execute",
        ...preview.submission,
        request_id: prior.current.requestId,
        reason,
        preview_id: preview.preview_id,
        confirm: true,
      });
      if (result.result !== "success")
        throw Error("Warehouse не підтвердив нову квоту");
      onProjection(result.data);
      setNotice("Тариф і квоти підтверджено у Warehouse.");
      setPreview(undefined);
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Panel title="Управління тарифом">
      <div className="cc-panel-body">
        <Feedback
          error={preview ? undefined : error}
          loading={(!catalogue && !error) || (busy && !preview)}
        />
        {catalogue && !catalogue.can_manage && (
          <p>Для дій потрібен підтверджений тестовий акаунт Billing.</p>
        )}
        {notice && <p role="status">{notice}</p>}
        {catalogue?.can_manage && (
          <form
            className="cc-actions cc-stock-search"
            onSubmit={(e) => void prepare(e)}
          >
            <label>
              Дія{" "}
              <select
                aria-label="Дія з тарифом"
                value={operation}
                onChange={(e) => setOperation(e.target.value)}
              >
                {actions.map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            {needsProduct && (
              <label>
                Тариф або пакет{" "}
                <select
                  name="sku"
                  aria-label="Тариф або пакет"
                  key={operation}
                  required
                >
                  {products.map((product: Row) => (
                    <option key={product.sku} value={product.sku}>
                      {productLabel(product)} · {money(product)}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <button className="cc-primary" disabled={busy}>
              Переглянути зміни
            </button>
          </form>
        )}
      </div>
      {preview && (
        <Confirmation
          preview={preview}
          error={error}
          busy={busy}
          onCancel={() => {
            setPreview(undefined);
            setError("");
          }}
          onConfirm={(reason) => void confirm(reason)}
        />
      )}
    </Panel>
  );
}
