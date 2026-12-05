import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Activity,
  Box,
  Boxes,
  Database,
  ClipboardList,
  FileClock,
  KeyRound,
  LayoutDashboard,
  LogOut,
  Menu,
  RefreshCw,
  Settings,
  ShieldCheck,
  UserRound,
  Users,
  Wallet,
  X,
} from "lucide-react";
import { ThemeProvider, MobileThemeSwitch } from "../Theme";
import { api, staffRole, type Row, type Staff } from "./api";
import { parseRoute } from "./model";
import {
  ActivityLog,
  Administrators,
  Catalogue,
  ServiceStatus,
  warehouseHref,
} from "./Platform";
import {
  Empty,
  Feedback,
  Freshness,
  PageHeader,
  useLoad,
  useRevision,
} from "./shared";
import Login from "./Login";
import Directory from "./Directory";
import Overview from "./Overview";
import CompanyProfile from "./CompanyProfile";
import WorkQueue from "./Tasks";
import SecuritySettings from "./SecuritySettings";
import DataStudio from "./DataStudio";
import "../tokens.css";
import "../themes.css";
import "./style.css";
const navigation = [
  {
    label: "Робочий простір",
    links: [
      { view: "overview", name: "Головна", Icon: LayoutDashboard },
      { view: "clients", name: "Клієнти", Icon: Users },
      { view: "queue", name: "Завдання", Icon: ClipboardList },
      { view: "billing", name: "Тарифи та платежі", Icon: Wallet },
    ],
  },
  {
    label: "Управління платформою",
    links: [
      { view: "catalogue", name: "Каталог та ціни", Icon: Boxes },
      { view: "data-studio", name: "Data Studio", Icon: Database },
      { view: "vin", name: "VIN та API", Icon: Activity },
      { view: "status", name: "Стан системи", Icon: Activity },
      { view: "administrators", name: "Адміністратори", Icon: ShieldCheck },
      { view: "audit", name: "Журнал дій", Icon: FileClock },
    ],
  },
  {
    label: "Продукти",
    links: [{ view: "warehouse", name: "Warehouse", Icon: Box }],
  },
  {
    label: "Налаштування",
    links: [
      { view: "security", name: "Профіль", Icon: UserRound },
      { view: "permissions", name: "Права доступу", Icon: KeyRound },
      { view: "settings", name: "Загальні налаштування", Icon: Settings },
    ],
  },
];
const pageTitle = Object.fromEntries(
  navigation.flatMap(({ links }) =>
    links.map(({ view, name }) => [view, name]),
  ),
);
function useRoute() {
  const [hash, setHash] = useState(() => location.hash);
  useEffect(() => {
    const changed = () => setHash(location.hash);
    window.addEventListener("hashchange", changed);
    return () => window.removeEventListener("hashchange", changed);
  }, []);
  return { route: parseRoute(hash), hash };
}
function Workspace({
  staff,
  status,
  logout,
}: {
  staff: Staff;
  status: Row;
  logout: () => void;
}) {
  const { route, hash } = useRoute(),
    [revision, refresh] = useRevision(),
    overview = useLoad<Row>("/overview", revision),
    staffList = useLoad<Staff[]>(staff.can_assign ? "/staff" : null, revision);
  const [drawer, setDrawer] = useState(false),
    [compact, setCompact] = useState(
      () => matchMedia("(max-width:1100px)").matches,
    ),
    [error, setError] = useState(""),
    [signingOut, setSigningOut] = useState(false);
  const aside = useRef<HTMLElement>(null),
    content = useRef<HTMLDivElement>(null),
    menu = useRef<HTMLButtonElement>(null),
    main = useRef<HTMLElement>(null);
  useEffect(() => {
    const media = matchMedia("(max-width:1100px)"),
      change = () => {
        setCompact(media.matches);
        setDrawer(false);
      };
    media.addEventListener("change", change);
    return () => media.removeEventListener("change", change);
  }, []);
  useEffect(() => {
    const sidebar = aside.current,
      body = content.current;
    if (!sidebar || !body) return;
    sidebar.inert = compact && !drawer;
    body.inert = compact && drawer;
    if (!compact || !drawer) return;
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const focusable = () =>
      [
        ...sidebar.querySelectorAll<HTMLElement>(
          'a[href],button:not(:disabled),input,select,[tabindex="0"]',
        ),
      ].filter((e) => e.getClientRects().length);
    focusable()[0]?.focus();
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        setDrawer(false);
      }
      if (e.key === "Tab") {
        const all = focusable(),
          first = all[0],
          last = all.at(-1);
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last?.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first?.focus();
        }
      }
    };
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("keydown", key);
      document.body.style.overflow = previous;
      body.inert = false;
      if (
        (sidebar.contains(document.activeElement) ||
          document.activeElement === document.body) &&
        menu.current?.getClientRects().length
      )
        menu.current.focus();
    };
  }, [compact, drawer]);
  useLayoutEffect(() => {
    setDrawer(false);
    if (content.current) content.current.inert = false;
    main.current
      ?.querySelector<HTMLElement>("h1")
      ?.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }, [hash]);
  const active = route.view === "company" ? "clients" : route.view;
  const title =
    route.view === "company"
      ? "Профіль клієнта"
      : pageTitle[route.view] || "Сторінка недоступна";
  const staffOptions = staffList.data || [];
  const isOwner = staff.role === "Owner";
  const warehouse = status.warehouse_url || warehouseHref(status.environment);
  async function signOut() {
    setSigningOut(true);
    setError("");
    try {
      await api("/auth/logout", "POST");
      sessionStorage.removeItem("control.csrf");
      location.hash = "#/overview";
      logout();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSigningOut(false);
    }
  }
  return (
    <div className={"cc-shell " + (compact && drawer ? "drawer-open" : "")}>
      <a
        className="cc-skip"
        href="#main"
        onClick={(e) => {
          e.preventDefault();
          main.current?.focus();
        }}
      >
        До вмісту
      </a>
      <aside
        ref={aside}
        id="cc-sidebar-region"
        className="cc-sidebar"
        role={compact && drawer ? "dialog" : undefined}
        aria-modal={compact && drawer ? true : undefined}
        aria-label="Головне меню"
      >
        <button
          className="cc-drawer-close cc-icon-button"
          aria-label="Закрити меню"
          onClick={() => setDrawer(false)}
        >
          <X size={20} />
        </button>
        <a className="cc-brand" href="#/overview">
          <span className="cc-brandmark">
            C<span>→</span>
          </span>
          <span>
            CarPot<small>GLOBAL CRM</small>
          </span>
        </a>
        <nav className="cc-nav" aria-label="Розділи CRM">
          {navigation.map(({ label, links }) => (
            <div className="cc-nav-section" key={label}>
              <p className="cc-nav-label">{label}</p>
              {links.map(({ view, name, Icon }) => {
                if (
                  (view === "audit" && !isOwner) ||
                  (view === "administrators" && !staff.can_assign)
                )
                  return null;
                if (view === "warehouse")
                  return warehouse ? (
                    <a href={warehouse} key={view}>
                      <Icon size={17} /> {name}
                    </a>
                  ) : (
                    <span
                      className="cc-nav-unavailable"
                      key={view}
                      title="Адреса Warehouse недоступна в цьому середовищі"
                    >
                      <Icon size={17} /> {name}
                    </span>
                  );
                return (
                  <a
                    key={view}
                    href={"#/" + view}
                    aria-current={active === view ? "page" : undefined}
                  >
                    <Icon size={17} /> {name}
                  </a>
                );
              })}
            </div>
          ))}
        </nav>
        <div className="cc-sidebar-bottom">
          <div className="cc-staff">
            <span className="cc-avatar">
              {staff.username.slice(0, 2).toUpperCase()}
            </span>
            <div>
              <strong>{staff.username}</strong>
              <small>{staffRole[staff.role] || staff.role}</small>
            </div>
            <button
              disabled={signingOut}
              className="cc-icon-button"
              onClick={() => void signOut()}
              aria-label="Вийти"
            >
              <LogOut size={18} />
            </button>
          </div>
        </div>
      </aside>
      {compact && drawer && (
        <button
          className="cc-scrim"
          tabIndex={-1}
          aria-label="Закрити бічну панель"
          onClick={() => setDrawer(false)}
        />
      )}
      <div className="cc-layout-main" ref={content}>
        <header className="cc-topbar">
          <button
            ref={menu}
            className="cc-menu-button cc-icon-button"
            aria-label="Відкрити меню"
            aria-expanded={drawer}
            aria-controls="cc-sidebar-region"
            onClick={() => setDrawer(true)}
          >
            <Menu size={20} />
          </button>
          <div className="cc-breadcrumbs">
            <a href="#/overview">Робочий простір</a>
            <span>/</span>
            <strong>{title}</strong>
          </div>
          <div className="cc-top-actions">
            <div className="cc-theme">
              <MobileThemeSwitch />
            </div>
            <span className="cc-environment">
              {overview.data?.preview
                ? "Demo"
                : status.environment || "Середовище невідоме"}
            </span>
            <button
              onClick={refresh}
              className="cc-refresh"
              aria-label="Оновити"
            >
              <RefreshCw size={16} />
              <span>Оновити</span>
            </button>
          </div>
        </header>
        <main ref={main} id="main" className="cc-main" tabIndex={-1}>
          <Feedback error={error} />
          {overview.data?.preview && (
            <p className="cc-preview-banner" role="status">
              Демонстраційні дані.{" "}
              {overview.data.source_configured
                ? "Warehouse Directory оновлюється автоматично."
                : "Реальне джерело ще не підключено."}
            </p>
          )}
          {route.view === "overview" &&
            overview.data?.source?.state !== "fresh" && (
              <Freshness source={overview.data?.source} />
            )}
          {route.view === "overview" && (
            <Overview
              overview={overview.data}
              loading={overview.loading}
              error={overview.error}
              retry={refresh}
              revision={revision}
            />
          )}{" "}
          {route.view === "clients" && (
            <Directory
              key={route.query.toString()}
              route={route}
              staff={staff}
              staffOptions={staffOptions}
              staffError={staffList.error}
              revision={revision}
            />
          )}{" "}
          {route.view === "company" && route.id && (
            <CompanyProfile
              key={route.id}
              id={route.id}
              section={route.section || "overview"}
              query={route.query}
              staff={staff}
              staffOptions={staffOptions}
              staffError={staffList.error}
              revision={revision}
            />
          )}{" "}
          {route.view === "queue" && (
            <WorkQueue
              revision={revision}
              company={route.query.get("company") || undefined}
            />
          )}{" "}
          {route.view === "security" && (
            <>
              <PageHeader title="Профіль" subtitle={staff.username} />
              <SecuritySettings
                logout={logout}
                passwordOnly={status.auth_mode === "password-only"}
                canRotateMfa={staff.role === "Owner"}
              />
            </>
          )}{" "}
          {route.view === "billing" && <PlatformBilling />}
          {route.view === "catalogue" && (
            <Catalogue environment={status.environment} allowed={staff.can_assign} revision={revision} />
          )}
          {route.view === "vin" && (
            <>
              <PageHeader title="VIN та API" />
              <div className="cc-table-panel">
                <Empty title="Дані VIN недоступні">
                  Баланс, витрати та помилки провайдера потребують окремого
                  підключення.
                </Empty>
              </div>
            </>
          )}
          {route.view === "status" && <ServiceStatus revision={revision} />}
          {route.view === "data-studio" && (["Owner", "Administrator"].includes(staff.role) ? <DataStudio staff={staff} revision={revision} /> : <div className="cc-table-panel"><Empty title="Розділ недоступний">Data Studio доступна власнику та адміністраторам платформи.</Empty></div>)}
          {route.view === "administrators" && (
            <Administrators
              staff={staff}
              members={staffOptions}
              error={staffList.error}
              loading={staffList.loading}
              refresh={refresh}
              passwordOnly={status.auth_mode === "password-only"}
            />
          )}
          {route.view === "audit" && (
            <>
              <PageHeader title="Журнал дій" />
              <ActivityLog revision={revision} allowed={isOwner} />
            </>
          )}
          {route.view === "permissions" && (
            <>
              <PageHeader title="Права доступу" />
              <dl className="cc-keyvalues cc-panel-body cc-table-panel">
                <dt>Ваша роль</dt>
                <dd>{staffRole[staff.role] || staff.role}</dd>
                <dt>Клієнти</dt>
                <dd>
                  {staff.can_assign ? "Усі клієнти" : "Призначені клієнти"}
                </dd>
                <dt>Оплати</dt>
                <dd>
                  {staff.can_finance
                    ? "Перегляд доступний"
                    : "Перегляд обмежено"}
                </dd>
                <dt>Права адміністрації</dt>
                <dd>
                  {isOwner
                    ? "Можна змінювати"
                    : "Зміни доступні власнику платформи"}
                </dd>
              </dl>
            </>
          )}
          {route.view === "settings" && (
            <>
              <PageHeader title="Загальні налаштування" />
              <div className="cc-panel-body cc-table-panel cc-actions">
                <strong>Оформлення</strong>
                <MobileThemeSwitch />
              </div>
            </>
          )}
          {route.view === "missing" && (
            <>
              <PageHeader title="Сторінку не знайдено" />
              <Empty title="Цей розділ недоступний">
                <a href="#/overview">Повернутися до огляду</a>
              </Empty>
            </>
          )}
        </main>
        <footer className="cc-footer">
          <span>CarPot Global CRM</span>
          <span>Warehouse · час Києва</span>
        </footer>
      </div>
    </div>
  );
}
function PlatformBilling() {
  return (
    <>
      <PageHeader title="Тарифи та платежі" />
      <div className="cc-table-panel cc-panel-body">
        <p>
          Виберіть клієнта, щоб переглянути тариф, доступні слоти та
          підтверджені оплати.
        </p>
        <a className="cc-button cc-primary" href="#/clients?manage=finance">
          Знайти клієнта
        </a>
      </div>
    </>
  );
}

function App() {
  const [staff, setStaff] = useState<Staff | null>(null),
    [status, setStatus] = useState<Row | null>(null),
    [state, setState] = useState("loading");
  useEffect(() => {
    const reset = () => {
      setStaff(null);
      setState("ready");
    };
    window.addEventListener("control:session-invalid", reset);
    return () => window.removeEventListener("control:session-invalid", reset);
  }, []);
  useEffect(() => {
    api("/status")
      .then((s) => {
        setStatus(s);
        return api("/auth/me")
          .then((s) => {
            setStaff(s);
            setState("ready");
          })
          .catch(() => setState("ready"));
      })
      .catch(() => setState("disabled"));
  }, []);
  return (
    <ThemeProvider>
      <div className="cc-app">
        {state === "loading" ? (
          <main className="cc-login">
            <p role="status">Перевіряємо доступ…</p>
          </main>
        ) : state === "disabled" ? (
          <main className="cc-login">
            <section>
              <h1>Control Center недоступний</h1>
              <p>
                Контур вимкнено або сервіс не відповідає. Дані клієнтів не
                завантажено.
              </p>
            </section>
          </main>
        ) : staff ? (
          <Workspace
            key={staff.id}
            staff={staff}
            status={status || {}}
            logout={() => setStaff(null)}
          />
        ) : (
          <Login onLogin={setStaff} />
        )}
      </div>
    </ThemeProvider>
  );
}
createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
