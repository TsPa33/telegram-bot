// Live isolated CRM, Warehouse and Billing apps. Never run these writes against staging or production.
import { chromium, expect } from "@playwright/test";
import assert from "node:assert/strict";
import { readFileSync, mkdirSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { join } from "node:path";

const directory = process.env.CONTROL_CENTER_INTEGRATION_DIR;
if (!directory || process.env.CONTROL_CENTER_BROWSER_TEST !== "1")
  throw Error("Explicit isolated integration fixture required");
const fixture = JSON.parse(readFileSync(join(directory, "fixture.json")));
const staff = JSON.parse(readFileSync(join(directory, "browser.json")));
const crm = "https://127.0.0.1:5269";
const warehouse = "https://127.0.0.1:5441";
const billing = "https://127.0.0.1:5442";
const screenshots = join(directory, "screenshots");
mkdirSync(screenshots, { recursive: true });
const browser = await chromium.launch();
const context = await browser.newContext({
  ignoreHTTPSErrors: true,
  viewport: { width: 1440, height: 900 },
});
const page = await context.newPage();
const errors = [];
page.on("pageerror", (error) => errors.push(error.message));
const route = (view) =>
  page.evaluate((hash) => {
    location.hash = hash;
  }, view);
const company = staff.companies.find((row) => row.name === fixture.name).id;
const profile = "#/company/" + company + "/";
const marks = [];
const shot = (file) =>
  page.screenshot({ fullPage: true, path: join(screenshots, file) });

async function confirm() {
  const dialog = page.getByRole("dialog");
  await dialog
    .getByLabel("Причина зміни", { exact: true })
    .fill("Ізольована наскрізна перевірка");
  await dialog
    .getByRole("button", { name: "Підтвердити", exact: true })
    .click();
  await expect(dialog).toHaveCount(0);
}

async function loginWarehouse(request, email) {
  return request.post(warehouse + "/api/v1/auth/login", {
    data: { email, password: fixture.password },
    headers: { Origin: warehouse },
  });
}

async function warehouseData(path) {
  const response = await context.request.get(warehouse + path, {
    headers: { "X-Warehouse-Client": "5" },
  });
  assert.equal(response.status(), 200, await response.text());
  return response.json();
}

async function createVehicle(model) {
  await page
    .getByRole("button", { name: "Додати автомобіль", exact: true })
    .click();
  const modal = page.getByRole("dialog");
  await expect(modal.getByRole("button", { name: "За VIN", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(modal.getByLabel("VIN", { exact: true })).toBeVisible();
  await expect(modal.getByRole("button", { name: "Із каталогу", exact: true })).toBeVisible();
  await modal.getByRole("button", { name: "Вручну", exact: true }).click();
  await modal.getByLabel("Марка", { exact: true }).fill("Toyota");
  await modal.getByLabel("Модель", { exact: true }).fill(model);
  await modal.getByLabel("Модельний рік", { exact: true }).selectOption("2020");
  const base = modal.getByRole("checkbox", { name: "Додати з базовим каталогом CarPot" });
  if (await base.isVisible()) await base.check();
  await modal.getByRole("button", { name: "Додати автомобіль", exact: true }).click();
  await expect(modal).toHaveCount(0);
  await expect(page.getByRole("row").filter({ hasText: model })).toBeVisible();
}

try {
  await page.goto(crm + "/control/");
  await page.getByLabel("Логін", { exact: true }).fill("browser-0");
  await page.getByLabel("Пароль", { exact: true }).fill(staff.password);
  await page.getByRole("button", { name: "Увійти", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Головна", exact: true }),
  ).toBeVisible();
  await route("#/clients?kind=test");
  await expect(
    page.getByRole("link", { name: fixture.name, exact: true }),
  ).toBeVisible();
  await page
    .getByRole("row")
    .filter({ hasText: fixture.name })
    .getByRole("link", { name: "Управління" })
    .click();
  await expect(
    page.getByRole("heading", { name: fixture.name, exact: true }),
  ).toBeVisible();
  await shot("01-profile.png");
  const login = await loginWarehouse(context.request, fixture.email);
  assert.equal(login.status(), 200, await login.text());

  await route(profile + "finance");
  const billingForm = page
    .locator("section")
    .filter({
      has: page.getByRole("heading", {
        name: "Управління тарифом",
        exact: true,
      }),
    });
  await billingForm
    .getByRole("combobox", { name: "Тариф або пакет" })
    .selectOption("warehouse.standard");
  await billingForm.getByRole("button", { name: "Переглянути зміни" }).click();
  await confirm();
  await expect(
    page.getByText("Тариф і квоти підтверджено у Warehouse."),
  ).toBeVisible();
  assert.equal(
    (await warehouseData("/api/v1/billing/entitlements")).vehicle_capacity,
    10,
  );
  marks.push("E");
  await billingForm
    .getByRole("combobox", { name: "Дія з тарифом" })
    .selectOption("slots");
  await billingForm
    .getByRole("combobox", { name: "Тариф або пакет" })
    .selectOption("warehouse.slots.5");
  await billingForm.getByRole("button", { name: "Переглянути зміни" }).click();
  await shot("02-tariff-preview.png");
  await confirm();
  await expect(
    page.getByText("Тариф і квоти підтверджено у Warehouse."),
  ).toBeVisible();
  assert.equal(
    (await warehouseData("/api/v1/billing/entitlements")).vehicle_capacity,
    15,
  );
  marks.push("F");

  await route(profile + "garage");
  await createVehicle("Ізольована Corolla");
  const garage = await warehouseData("/api/v1/vehicles");
  const vehicle = garage.items.find(
    (item) => item.model === "Ізольована Corolla",
  );
  assert(vehicle);
  marks.push("B");
  await shot("03-garage.png");
  await page
    .getByRole("row")
    .filter({ hasText: "Ізольована Corolla" })
    .getByRole("button", { name: "Запчастини" })
    .click();
  await page.getByRole("button", { name: "Додати запчастину" }).click();
  await page
    .getByRole("dialog")
    .getByLabel("Назва запчастини")
    .fill("Ізольований бампер");
  await page
    .getByRole("dialog")
    .getByLabel("OEM", { exact: true })
    .fill("1K0407151BC");
  await confirm();
  const part = page.getByRole("row").filter({ hasText: "Ізольований бампер" });
  await part.getByRole("button", { name: "Ціна", exact: true }).click();
  await page.getByRole("dialog").getByLabel("Ціна продажу").fill("27.15");
  await confirm();
  let inventory = await warehouseData("/api/v1/parts?q=1K0407151BC");
  assert.equal(inventory.items[0].selling_price, "27.15");
  assert.equal(inventory.items[0].currency, "USD");
  assert.equal(inventory.items[0].vehicle_id, vehicle.id);
  marks.push("C");

  await part.getByRole("button", { name: "Кількість", exact: true }).click();
  await page.getByRole("dialog").getByLabel("Фактична кількість").fill("4");
  await confirm();
  inventory = await warehouseData("/api/v1/parts?q=1K0407151BC");
  assert.equal(inventory.items[0].available_quantity, 4);
  const movements = await warehouseData(
    "/api/v1/audit?type=correction&part_id=" + inventory.items[0].id,
  );
  assert.equal(movements.items[0].after.quantity, 4);
  marks.push("D");
  await shot("04-stock.png");

  const crossTenant = await page.evaluate(
    async ({ company, foreign, key }) => {
      const response = await fetch(
        "/api/control/companies/" + company + "/warehouse/parts.price",
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Control-CSRF": sessionStorage.getItem("control.csrf"),
          },
          body: JSON.stringify({
            request_id: key,
            args: {
              id: foreign,
              version: "0".repeat(64),
              values: { selling_price: "1", currency: "USD" },
            },
            reason: "Isolated negative test",
          }),
        },
      );
      return response.status;
    },
    { company, foreign: fixture.other_part, key: randomUUID() },
  );
  assert.equal(crossTenant, 404);
  marks.push("L");

  await route(profile + "garage");
  await page
    .getByRole("row")
    .filter({ hasText: "Ізольована Corolla" })
    .getByRole("button", { name: "Видалити", exact: true })
    .click();
  await expect(
    page.getByRole("dialog").getByText("Ізольована Corolla", { exact: false }),
  ).toBeVisible();
  await shot("05-removal-preview.png");
  await confirm();
  await expect(
    page.getByRole("row").filter({ hasText: "Ізольована Corolla" }),
  ).toHaveCount(0);
  assert(
    !(await warehouseData("/api/v1/vehicles?archived=true")).items.some(
      (item) => item.id === vehicle.id,
    ),
  );
  marks.push("A");

  await createVehicle("Ізольоване очищення");
  const purge = (await warehouseData("/api/v1/vehicles")).items.find(
    (item) => item.model === "Ізольоване очищення",
  );
  await page
    .getByRole("row")
    .filter({ hasText: "Ізольоване очищення" })
    .getByRole("checkbox")
    .check();
  await page
    .getByRole("button", { name: "Очистити підтверджені тестові авто" })
    .click();
  await confirm();
  await expect(
    page.getByRole("row").filter({ hasText: "Ізольоване очищення" }),
  ).toHaveCount(0);
  assert.equal(
    (
      await context.request.get(warehouse + "/api/v1/vehicles/" + purge.id)
    ).status(),
    404,
  );
  marks.push("G");

  await route(profile + "people");
  const employee = page
    .locator("article")
    .filter({ hasText: "Тестовий працівник" });
  await employee.getByRole("button", { name: "Змінити доступ" }).click();
  await page
    .getByRole("dialog")
    .getByRole("combobox", { name: "Доступ", exact: true })
    .selectOption("false");
  await confirm();
  await expect(
    employee.getByText("Заблокований", { exact: true }),
  ).toBeVisible();
  const ordinary = await browser.newContext({ ignoreHTTPSErrors: true });
  assert.equal(
    (await loginWarehouse(ordinary.request, "employee@example.test")).status(),
    401,
  );
  await employee.getByRole("button", { name: "Змінити доступ" }).click();
  await page
    .getByRole("dialog")
    .getByRole("combobox", { name: "Доступ", exact: true })
    .selectOption("true");
  await confirm();
  await expect(employee.getByText("Активний", { exact: true })).toBeVisible();
  assert.equal(
    (await loginWarehouse(ordinary.request, "employee@example.test")).status(),
    200,
  );
  marks.push("H");

  await route(profile + "history");
  await expect(
    page.getByRole("heading", { name: "Дії у Warehouse" }),
  ).toBeVisible();
  await expect(
    page.getByText("Ізольована наскрізна перевірка", { exact: true }).first(),
  ).toBeVisible();
  await expect(
    page.getByText("Видалити з гаража", { exact: true }),
  ).toBeVisible();
  await shot("06-audit.png");
  marks.push("K");

  const next = await context.newPage();
  await next.goto(warehouse + "/");
  await next
    .getByRole("link", { name: "CarPot CRM — Управління платформою" })
    .click();
  await expect(next).toHaveURL(crm + "/control/");
  await next.getByRole("link", { name: "Warehouse", exact: true }).click();
  await expect(next).toHaveURL(warehouse + "/");
  marks.push("I");
  const outsider = await ordinary.newPage();
  await outsider.goto(warehouse + "/");
  await expect(outsider.locator("#warehouse-sidebar")).toBeVisible();
  await expect(
    outsider.getByRole("link", { name: "CarPot CRM — Управління платформою" }),
  ).toHaveCount(0);
  const unsigned = await ordinary.request.post(
    warehouse + "/internal/control/warehouse-operations",
    { data: {} },
  );
  assert.equal(unsigned.status(), 401);
  const unauthorized = await ordinary.request.get(crm + "/api/control/auth/me");
  assert.equal(unauthorized.status(), 401);
  marks.push("J");
  await ordinary.close();
  assert.equal(errors.length, 0, errors.join("\n"));
  assert.deepEqual(marks.sort(), "ABCDEFGHIJKL".split(""));
  console.log(
    JSON.stringify({
      passed: marks,
      services: [crm, warehouse, billing],
      fixture: "isolated PostgreSQL",
    }),
  );
} finally {
  await browser.close();
}
