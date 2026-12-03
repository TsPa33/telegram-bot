import { expect } from "@playwright/test";
export async function workflow(page, viewport) {
  await page.setViewportSize(viewport);
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  async function nav(label) {
    const routes = {
      "Довідник запчастин": "/catalog", "Журнал операцій": "/operations",
      "Аудит": "/analytics", "Архів": "/archive", "Налаштування": "/settings",
    };
    if (routes[label]) {
      await page.goto(routes[label]);
      return;
    }
    if (viewport.width < 800)
      await page
        .getByRole("button", { name: "Відкрити меню", exact: true })
        .click();
    await page
      .locator(".sidebar")
      .getByRole("link", { name: label, exact: true })
      .click();
  }
  await page.goto("/");
  await page
    .getByRole("button", { name: "Зареєструватися", exact: true })
    .click();
  await page.getByLabel("Ваше ім’я").fill("E2E test owner");
  await page
    .getByLabel("Електронна пошта")
    .fill(`e2e-${viewport.name}-${Date.now()}@example.test`);
  await page.getByLabel("Пароль").fill("e2e-only-long-password");
  await page
    .getByRole("button", { name: "Створити обліковий запис", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Пошук запчастин", exact: true }),
  ).toBeVisible();
  if (viewport.width < 800) {
    await expect(page.getByText("Введіть назву, OEM або артикул", { exact: true })).toBeVisible();
  } else {
    await expect(page.getByRole("heading", { name: "Нічого не знайдено", exact: true })).toBeVisible();
  }
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: `test-results/${viewport.name}-dashboard.png`,
    fullPage: true,
  });
  await nav("Автомобілі");
  await page
    .getByRole("button", { name: "Додати автомобіль", exact: true })
    .click();
  const dialog = page.getByRole("dialog", { name: "Новий автомобіль-донор" });
  await dialog.getByRole("button", { name: "Вручну", exact: true }).click();
  await expect(dialog.getByRole("button", { name: "Вручну", exact: true })).toHaveAttribute("aria-pressed", "true");
  const intake = dialog.getByRole("region", { name: "Ручне додавання автомобіля" });
  await intake.getByRole("textbox", { name: "Марка", exact: true }).fill("E2E manufacturer");
  await intake.getByRole("textbox", { name: "Модель", exact: true }).fill("E2E model");
  await intake.getByRole("combobox", { name: "Модельний рік", exact: true }).selectOption("2020");
  await intake.getByLabel("Додати з базовим каталогом CarPot").check();
  await dialog.getByRole("button", { name: "Додати автомобіль", exact: true }).click();
  await expect(dialog).not.toBeVisible();
  await expect(page.getByRole("heading", { name: /E2E manufacturer E2E model.*2020/ })).toBeVisible();
  await nav("Довідник запчастин");
  await page
    .getByRole("button", { name: "Імпорт категорій", exact: true })
    .click();
  await page.getByLabel("JSON-файл категорій").setInputFiles({
    name: "e2e-only-catalog.json",
    mimeType: "application/json",
    buffer: Buffer.from(
      JSON.stringify({
        source: "e2e-only",
        nodes: [
          { key: "group", name: "E2E group", kind: "category" },
          {
            key: "part",
            parent_key: "group",
            name: "E2E checklist part",
            kind: "part",
          },
        ],
      }),
    ),
  });
  await page.getByRole("button", { name: "Перевірити файл" }).click();
  await expect(
    page.getByText("Перевірено: 2. Нових: 2. Існує: 0."),
  ).toBeVisible();
  await page.getByRole("button", { name: "Підтвердити імпорт" }).click();
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await nav("Автомобілі");
  await page
    .getByRole("button", { name: "E2E manufacturer E2E model", exact: true })
    .click();
  const vehicle = page.getByRole("region", { name: "Автомобіль і запчастини" });
  await vehicle.getByRole("button", { name: "Основне", exact: true }).click();
  await vehicle.getByText("Додаткові інструменти каталогу та чекліста", { exact: true }).click();
  await vehicle.getByRole("button", { name: "Сформувати ручний список запчастин" }).click();
  await expect(page.locator(".toast")).toContainText("Додано: 1");

  await nav("Склад");
  await page.getByLabel("Тільки в наявності", { exact: true }).uncheck();
  const item = page.getByRole("article", { name: "E2E checklist part", exact: true });
  await expect(item.getByRole("button", { name: /^Змінити кількість/ })).toContainText("0 шт.");
  const menu = item.getByRole("button", { name: /^Дії / });
  async function stockAction(name, quantity, reason) {
    await menu.click();
    await page.getByRole("menuitem", { name: "Складські операції", exact: true }).click();
    await page.getByRole("menuitem", { name, exact: true }).click();
    const form = page.getByRole("dialog");
    await form.getByLabel("Кількість", { exact: true }).fill(String(quantity));
    await form.getByLabel("Примітка (необов’язково)", { exact: true }).fill(reason);
    await form.getByRole("button", { name: "Підтвердити", exact: true }).click();
    await expect(form).not.toBeVisible();
  }
  await stockAction("Додати кількість", 3, "E2E test receipt");
  await expect(item.getByRole("button", { name: /^Змінити кількість/ })).toContainText("3 шт.");
  await nav("Журнал операцій");
  const partPicker = page.getByLabel("Запчастина для операції");
  const option = partPicker.getByRole("option", { name: /E2E checklist part/ });
  await expect(option).toHaveCount(1);
  await partPicker.selectOption(await option.getAttribute("value"));
  await expect(page.locator(".stock-summary")).toContainText("Залишок3");
  await page.getByRole("combobox", { name: /^Тип операції/ }).selectOption("reserve");
  await page.getByRole("spinbutton", { name: /^Кількість/ }).fill("1");
  await page.getByRole("textbox", { name: /^Причина операції/ }).fill("E2E test reservation");
  await page.getByRole("button", { name: "Провести операцію" }).click();
  await expect(page.locator(".toast")).toContainText("Операцію проведено");
  await expect(page.locator(".stock-summary")).toContainText("Резерв1");
  await nav("Аудит");
  await page
    .getByLabel("Тип операції", { exact: true })
    .selectOption("reserve");
  await expect(
    page.getByText("E2E test reservation", { exact: false }),
  ).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: `test-results/${viewport.name}-audit.png`,
    fullPage: true,
  });
  await nav("Архів");
  await expect(
    page.getByRole("heading", { name: "Архів порожній" }),
  ).toBeVisible();
  await nav("Налаштування");
  await expect(
    page.getByRole("heading", { name: "Безпека облікового запису", exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Вийти", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "З поверненням" }),
  ).toBeVisible();
  expect(errors).toEqual([]);
}
